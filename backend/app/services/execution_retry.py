from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from backend.app.providers.calendar_provider import (
    CalendarConflictError,
    CalendarEventDetails,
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
from backend.app.services.execution_reconciliation import (
    claim_reconciliation,
    finalize_reconciliation,
)
from backend.app.services.execution_worker import (
    LEASE_SECONDS,
    Clock,
    DispatchClaim,
    event_matches_claim,
    finalize_dispatch,
    lock_execution,
    utc_now,
)
from backend.app.models import ActionExecution
from sqlalchemy import select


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
    recovery_claim: DispatchClaim,
    *,
    clock: Clock = utc_now,
) -> tuple[str, DispatchClaim | None, bool]:

    with factory.begin() as session:

        proposal_id = session.scalar(
            select(ActionExecution.proposal_id)
            .where(
                ActionExecution.id
                == recovery_claim.execution_id
            )
        )

        if proposal_id is None:
            from backend.app.services.execution_worker import (
                ExecutionNotFoundError,
            )

            raise ExecutionNotFoundError(
                "Execution not found"
            )

        validated = None
        authorization = None
        validation_error = None

        # A retry is a new external write.
        # Historical approval alone is insufficient.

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

        # Maintain document-first lock ordering.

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

            details = CalendarEventDetails(
                title=payload["title"],
                utc_start=payload["utc_start"],
                utc_end=payload["utc_end"],
                timezone_name=payload["timezone_name"],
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
                or payload.get("action_type")
                != "create_calendar_event"
                or details != recovery_claim.details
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

            # Blocking a new dispatch does not establish
            # that an earlier external request failed.

            record.status = "uncertain"

            if validation_error == "retry_integrity_error":

                record.status = "needs_review"

            record.last_error_code = validation_error
            record.claim_token = None
            record.lease_expires_at = None

            session.flush()

            return record.status, None, True

        # Convert the recovery claim directly into a
        # new dispatch claim in the same transaction.
        # No intermediate queued state is exposed.

        claim_token = uuid4()

        lease_expires_at = now + timedelta(
            seconds=LEASE_SECONDS
        )

        record.status = "dispatching"
        record.claim_token = claim_token
        record.lease_expires_at = lease_expires_at
        record.attempt_count += 1
        record.last_error_code = None

        session.flush()

        return (
            record.status,
            DispatchClaim(
                execution_id=record.id,
                claim_token=claim_token,
                calendar_event_key=(
                    record.calendar_event_key
                ),
                details=recovery_claim.details,
                lease_expires_at=lease_expires_at,
            ),
            True,
        )


def retry_execution(
    factory: sessionmaker[Session],
    execution_id: UUID,
    provider: SimulatedCalendarProvider,
    *,
    clock: Clock = utc_now,
) -> RetryResult:

    # This retry policy depends on the simulator's
    # stable operation IDs and uniqueness guarantees.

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

    external_event_id = None
    error_code = None

    # Step 1: Inspect the external state.

    try:

        event = provider.get_event(
            recovery_claim.calendar_event_key
        )

        if event is None:

            status = "absent"

        elif event_matches_claim(
            event,
            recovery_claim,
        ):

            status = "succeeded"

            external_event_id = (
                event.external_event_id
            )

        else:

            status = "needs_review"

            error_code = (
                "external_event_conflict"
            )

    except CalendarTimeoutError:

        status = "uncertain"

        error_code = (
            "reconciliation_lookup_timeout"
        )

    except Exception:

        status = "uncertain"

        error_code = (
            "unexpected_lookup_error"
        )

    # An existing event, conflict or lookup error
    # must not lead to another dispatch.

    if status != "absent":

        result = finalize_reconciliation(
            factory,
            recovery_claim,
            status=status,
            external_event_id=external_event_id,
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

    # Step 2: A missing event permits evaluation of
    # retry eligibility, but does not prove failure.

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

    # Step 3: Retry the exact same logical operation.
    # PostgreSQL transactions are closed at this point.

    external_event_id = None
    error_code = None

    try:

        event = provider.create_event(
            event_key=(
                dispatch_claim.calendar_event_key
            ),
            operation_id=(
                dispatch_claim.execution_id
            ),
            details=dispatch_claim.details,
        )

        if event_matches_claim(
            event,
            dispatch_claim,
        ):

            status = "succeeded"

            external_event_id = (
                event.external_event_id
            )

        else:

            status = "needs_review"

            error_code = (
                "provider_response_mismatch"
            )

    except CalendarRejectedError:

        # An earlier uncertain attempt could still
        # complete, even if this retry was rejected.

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

    # Step 4: Finalize only if the new dispatch
    # claim still belongs to this worker.

    result = finalize_dispatch(
        factory,
        dispatch_claim,
        status=status,
        external_event_id=external_event_id,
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
