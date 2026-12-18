from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models import ActionExecution
from backend.app.providers.calendar_provider import (
    CalendarConflictError,
    CalendarRejectedError,
    CalendarTimeoutError,
    SimulatedCalendarProvider,
)
from backend.app.services.action_authorization import (
    AuthorizationError,
    ProposalNotFoundError,
    validate_locked_proposal,
)
from backend.app.services.action_execution import (
    ExecutionAuthorizationError,
    require_approved_authorization,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    StaleSourceVersionError,
)
from backend.app.services.action_planning import (
    ActionPlanningError,
)
from backend.app.services.action_update import (
    details_from_payload,
)
from backend.app.services.execution_reconciliation import (
    RecoveryClaim,
    claim_reconciliation,
    finalize_reconciliation,
    observe_calendar,
    previous_event_from_payload,
)
from backend.app.services.execution_worker import (
    CREATE_ACTION,
    UPDATE_ACTION,
    LEASE_SECONDS,
    Clock,
    ExecutionNotFoundError,
    event_matches_claim,
    finalize_dispatch,
    lock_execution,
    utc_now,
)


MAX_DISPATCH_ATTEMPTS = 3


@dataclass(frozen=True)
class RetryResult:

    execution_id: UUID
    status: str
    lookup_attempted: bool
    dispatch_attempted: bool
    outcome_recorded: bool


def claim_retry_dispatch(
    factory: sessionmaker[Session],
    recovery_claim: RecoveryClaim,
    *,
    clock: Clock = utc_now,
) -> tuple[str, RecoveryClaim | None, bool]:

    with factory.begin() as session:

        proposal_id = session.scalar(
            select(ActionExecution.proposal_id)
            .where(
                ActionExecution.id
                == recovery_claim.execution_id
            )
        )

        if proposal_id is None:

            raise ExecutionNotFoundError(
                "Execution not found"
            )

        validated = None
        authorization = None
        validation_error = None

        # Historical authorization cannot permit
        # a new write. Validate current approval.

        try:

            validated = validate_locked_proposal(
                session,
                proposal_id,
                now=clock(),
            )

            authorization = require_approved_authorization(
                session,
                validated,
            )

        except StaleSourceVersionError:

            validation_error = "retry_stale_source"

        except ActionPlanningError:

            validation_error = (
                "retry_invalid_or_expired_event"
            )

        except (
            AuthorizationError,
            ExecutionAuthorizationError,
        ):

            validation_error = (
                "retry_invalid_authorization"
            )

        except (
            ActionIntegrityError,
            ProposalNotFoundError,
        ):

            validation_error = (
                "retry_integrity_error"
            )

        record = lock_execution(
            session,
            recovery_claim.execution_id,
        )

        now = clock()

        if (
            record.status != "reconciling"
            or record.claim_token
            != recovery_claim.claim_token
            or record.lease_expires_at is None
            or record.lease_expires_at <= now
        ):

            return record.status, None, False

        if validation_error is None:

            assert validated is not None
            assert authorization is not None

            payload = validated.proposal.payload

            details = details_from_payload(
                payload
            )

            previous_event = (
                previous_event_from_payload(
                    payload
                )
            )

            expected_external_id = (
                previous_event.external_event_id
                if previous_event is not None
                else None
            )

            expected_revision = (
                previous_event.revision
                if previous_event is not None
                else 0
            )

            if (
                record.proposal_id
                != validated.proposal.id
                or record.authorization_id
                != authorization.id
                or record.document_version_id
                != validated.document_version_id
                or record.proposal_sha256
                != validated.fingerprint
                or record.calendar_event_key
                != validated.document_id
                or record.calendar_event_key
                != recovery_claim.calendar_event_key
                or payload["action_type"]
                != recovery_claim.action_type
                or details != recovery_claim.details
                or previous_event
                != recovery_claim.previous_event
                or expected_external_id
                != recovery_claim.external_event_id
                or expected_revision
                != recovery_claim.expected_revision
                or record.attempt_count < 1
                or record.external_event_id is not None
            ):

                validation_error = (
                    "retry_integrity_error"
                )

            elif (
                datetime.fromisoformat(
                    details.utc_start
                ) <= now
            ):

                validation_error = (
                    "retry_invalid_or_expired_event"
                )

        if (
            validation_error is None
            and record.attempt_count
            >= MAX_DISPATCH_ATTEMPTS
        ):

            validation_error = (
                "retry_budget_exhausted"
            )

        if validation_error is not None:

            # Blocking a retry does not prove
            # that an earlier attempt failed.

            record.status = "uncertain"

            if validation_error == "retry_integrity_error":

                record.status = "needs_review"

            record.last_error_code = validation_error
            record.claim_token = None
            record.lease_expires_at = None

            session.flush()

            return record.status, None, True

        # Convert the reconciliation lease
        # directly into a dispatch lease.

        token = uuid4()

        expires_at = now + timedelta(
            seconds=LEASE_SECONDS
        )

        record.status = "dispatching"
        record.claim_token = token
        record.lease_expires_at = expires_at
        record.attempt_count += 1
        record.last_error_code = None

        session.flush()

        # Preserve all original operation bindings.
        # Only the worker claim and lease change.

        claim = replace(
            recovery_claim,
            claim_token=token,
            lease_expires_at=expires_at,
        )

        return record.status, claim, True


def retry_execution(
    factory: sessionmaker[Session],
    execution_id: UUID,
    provider: SimulatedCalendarProvider,
    *,
    clock: Clock = utc_now,
    action_type: str = CREATE_ACTION,
) -> RetryResult:

    # Retries remain restricted to our simulator,
    # whose operation identity and revision
    # guarantees are known.

    if not isinstance(
        provider,
        SimulatedCalendarProvider,
    ):

        raise TypeError(
            "Retry requires the simulated calendar provider"
        )

    status, recovery_claim = claim_reconciliation(
        factory,
        execution_id,
        clock=clock,
        action_type=action_type,
    )

    if recovery_claim is None:

        return RetryResult(
            execution_id=execution_id,
            status=status,
            lookup_attempted=False,
            dispatch_attempted=False,
            outcome_recorded=False,
        )

    if clock() >= recovery_claim.lease_expires_at:

        return RetryResult(
            execution_id=execution_id,
            status="reconciling",
            lookup_attempted=False,
            dispatch_attempted=False,
            outcome_recorded=False,
        )

    # Inspect external state before every retry.

    status, external_id, error_code = (
        observe_calendar(
            provider,
            recovery_claim,
        )
    )

    if status != "retry_candidate":

        result = finalize_reconciliation(
            factory,
            recovery_claim,
            status=status,
            external_event_id=external_id,
            error_code=error_code,
            clock=clock,
        )

        return RetryResult(
            execution_id=execution_id,
            status=result.status,
            lookup_attempted=True,
            dispatch_attempted=False,
            outcome_recorded=result.outcome_recorded,
        )

    status, dispatch_claim, recorded = (
        claim_retry_dispatch(
            factory,
            recovery_claim,
            clock=clock,
        )
    )

    if dispatch_claim is None:

        return RetryResult(
            execution_id=execution_id,
            status=status,
            lookup_attempted=True,
            dispatch_attempted=False,
            outcome_recorded=recorded,
        )

    if clock() >= dispatch_claim.lease_expires_at:

        return RetryResult(
            execution_id=execution_id,
            status="dispatching",
            lookup_attempted=True,
            dispatch_attempted=False,
            outcome_recorded=False,
        )

    external_id = None
    error_code = None

    # The dispatch claim has committed.
    # Retry the exact authorized operation.

    try:

        if dispatch_claim.action_type == CREATE_ACTION:

            event = provider.create_event(
                event_key=(
                    dispatch_claim.calendar_event_key
                ),
                operation_id=(
                    dispatch_claim.execution_id
                ),
                details=dispatch_claim.details,
            )

        else:

            event = provider.update_event(
                event_key=(
                    dispatch_claim.calendar_event_key
                ),
                operation_id=(
                    dispatch_claim.execution_id
                ),
                external_event_id=(
                    dispatch_claim.external_event_id
                ),
                expected_revision=(
                    dispatch_claim.expected_revision
                ),
                details=dispatch_claim.details,
            )

        if event_matches_claim(
            event,
            dispatch_claim,
        ):

            status = "succeeded"

            external_id = (
                event.external_event_id
            )

        else:

            status = "needs_review"

            error_code = (
                "provider_response_mismatch"
            )

    except CalendarRejectedError:

        # Earlier uncertain attempts may
        # still complete.

        status = "uncertain"
        error_code = "retry_provider_rejected"

    except CalendarTimeoutError:

        status = "uncertain"
        error_code = "provider_timeout"

    except CalendarConflictError:

        status = "needs_review"
        error_code = "provider_conflict"

    except Exception:

        status = "uncertain"

        error_code = (
            "unexpected_provider_error"
        )

    result = finalize_dispatch(
        factory,
        dispatch_claim,
        status=status,
        external_event_id=external_id,
        error_code=error_code,
        clock=clock,
    )

    return RetryResult(
        execution_id=execution_id,
        status=result.status,
        lookup_attempted=True,
        dispatch_attempted=True,
        outcome_recorded=result.outcome_recorded,
    )


def retry_update_execution(
    factory: sessionmaker[Session],
    execution_id: UUID,
    provider: SimulatedCalendarProvider,
    *,
    clock: Clock = utc_now,
) -> RetryResult:

    return retry_execution(
        factory,
        execution_id,
        provider,
        clock=clock,
        action_type=UPDATE_ACTION,
    )
