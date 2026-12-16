from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models import (
    ActionExecution,
    ActionProposal,
)
from backend.app.providers.calendar_provider import (
    CalendarConflictError,
    CalendarEvent,
    CalendarEventDetails,
    CalendarProvider,
    CalendarRejectedError,
    CalendarTimeoutError,
    CalendarUpdateProvider,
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


LEASE_SECONDS = 60

CREATE_ACTION = "create_calendar_event"
UPDATE_ACTION = "update_calendar_event"

Clock = Callable[[], datetime]


class ExecutionNotFoundError(Exception):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class DispatchClaim:
    execution_id: UUID
    claim_token: UUID
    calendar_event_key: UUID
    details: CalendarEventDetails
    lease_expires_at: datetime

    action_type: str = CREATE_ACTION
    external_event_id: str | None = None
    expected_revision: int = 0


@dataclass(frozen=True)
class ClaimResult:
    status: str
    claim: DispatchClaim | None


@dataclass(frozen=True)
class DispatchResult:
    execution_id: UUID
    status: str
    attempted: bool
    outcome_recorded: bool


def lock_execution(
    session: Session,
    execution_id: UUID,
) -> ActionExecution:

    record = session.scalar(
        select(ActionExecution)
        .where(ActionExecution.id == execution_id)
        .with_for_update()
    )

    if record is None:
        raise ExecutionNotFoundError(
            "Execution not found"
        )

    return record


def claim_execution(
    factory: sessionmaker[Session],
    execution_id: UUID,
    *,
    clock: Clock = utc_now,
    action_type: str = CREATE_ACTION,
) -> ClaimResult:

    if action_type not in (
        CREATE_ACTION,
        UPDATE_ACTION,
    ):
        raise ValueError(
            "Unsupported dispatch action type"
        )

    with factory.begin() as session:

        binding = session.execute(
            select(
                ActionExecution.proposal_id,
                ActionExecution.status,
                ActionProposal.payload,
            )
            .join(
                ActionProposal,
                ActionExecution.proposal_id
                == ActionProposal.id,
            )
            .where(
                ActionExecution.id == execution_id
            )
        ).one_or_none()

        if binding is None:
            raise ExecutionNotFoundError(
                "Execution not found"
            )

        proposal_id, current_status, payload = binding

        if current_status != "queued":
            return ClaimResult(
                status=current_status,
                claim=None,
            )

        # The wrong worker must not alter
        # another action type's execution state.

        if payload.get("action_type") != action_type:
            return ClaimResult(
                status=current_status,
                claim=None,
            )

        validation_error = None
        validated = None
        authorization = None

        # Preserve document-first locking.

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
            validation_error = "stale_source"

        except ActionPlanningError:
            validation_error = (
                "invalid_or_expired_event"
            )

        except (
            ExecutionAuthorizationError,
            AuthorizationError,
        ):
            validation_error = (
                "invalid_authorization"
            )

        except (
            ProposalNotFoundError,
            ActionIntegrityError,
        ):
            validation_error = "integrity_error"

        record = lock_execution(
            session,
            execution_id,
        )

        if record.status != "queued":
            return ClaimResult(
                status=record.status,
                claim=None,
            )

        if validation_error is not None:

            if (
                validation_error == "integrity_error"
                or record.attempt_count > 0
            ):
                record.status = "needs_review"

            else:
                record.status = "canceled"

            record.last_error_code = (
                validation_error
            )

            return ClaimResult(
                status=record.status,
                claim=None,
            )

        assert validated is not None
        assert authorization is not None

        proposal = validated.proposal

        if (
            record.proposal_id != proposal.id
            or record.authorization_id
            != authorization.id
            or record.document_version_id
            != validated.document_version_id
            or record.proposal_sha256
            != validated.fingerprint
            or record.calendar_event_key
            != validated.document_id
            or proposal.payload.get("action_type")
            != action_type
            or record.external_event_id is not None
        ):

            record.status = "needs_review"

            record.last_error_code = (
                "execution_binding_mismatch"
            )

            return ClaimResult(
                status=record.status,
                claim=None,
            )

        if record.attempt_count != 0:

            record.status = "needs_review"

            record.last_error_code = (
                "retry_requires_reconciliation"
            )

            return ClaimResult(
                status=record.status,
                claim=None,
            )

        payload = proposal.payload

        now = clock()

        event_start = datetime.fromisoformat(
            payload["utc_start"]
        )

        if event_start <= now:

            record.status = "canceled"
            record.last_error_code = "expired_event"

            return ClaimResult(
                status=record.status,
                claim=None,
            )

        details = CalendarEventDetails(
            title=payload["title"],
            utc_start=payload["utc_start"],
            utc_end=payload["utc_end"],
            timezone_name=payload["timezone_name"],
        )

        external_event_id = None
        expected_revision = 0

        if action_type == UPDATE_ACTION:

            # These target fields have already
            # been independently reconstructed
            # by the shared authorization validator.

            target = payload["update_target"]

            external_event_id = target[
                "external_event_id"
            ]

            expected_revision = target[
                "expected_revision"
            ]

            if (
                not isinstance(external_event_id, str)
                or not external_event_id.strip()
                or len(external_event_id) > 255
                or type(expected_revision) is not int
                or expected_revision < 1
                or target["calendar_event_key"]
                != str(record.calendar_event_key)
            ):

                record.status = "needs_review"

                record.last_error_code = (
                    "invalid_update_target"
                )

                return ClaimResult(
                    status=record.status,
                    claim=None,
                )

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

        return ClaimResult(
            status="dispatching",
            claim=DispatchClaim(
                execution_id=record.id,
                claim_token=claim_token,
                calendar_event_key=(
                    record.calendar_event_key
                ),
                details=details,
                lease_expires_at=lease_expires_at,
                action_type=action_type,
                external_event_id=external_event_id,
                expected_revision=expected_revision,
            ),
        )


def event_matches_claim(
    event: CalendarEvent,
    claim: DispatchClaim,
) -> bool:

    if not isinstance(event, CalendarEvent):
        return False

    if (
        not isinstance(event.external_event_id, str)
        or not event.external_event_id.strip()
        or len(event.external_event_id) > 255
        or event.event_key != claim.calendar_event_key
        or event.operation_id != claim.execution_id
        or event.details != claim.details
        or type(event.revision) is not int
    ):
        return False

    if claim.action_type == CREATE_ACTION:

        return (
            event.revision == 1
            and claim.expected_revision == 0
            and claim.external_event_id is None
        )

    if claim.action_type == UPDATE_ACTION:

        return (
            event.external_event_id
            == claim.external_event_id
            and event.revision
            == claim.expected_revision + 1
        )

    return False


def finalize_dispatch(
    factory: sessionmaker[Session],
    claim: DispatchClaim,
    *,
    status: str,
    external_event_id: str | None = None,
    error_code: str | None = None,
    clock: Clock = utc_now,
) -> DispatchResult:

    if status not in (
        "succeeded",
        "failed",
        "uncertain",
        "needs_review",
    ):
        raise ValueError(
            "Invalid dispatch outcome"
        )

    if status == "succeeded":

        if (
            not isinstance(external_event_id, str)
            or not external_event_id.strip()
            or len(external_event_id) > 255
        ):
            raise ValueError(
                "Successful dispatch requires "
                "an external event ID"
            )

        if (
            claim.action_type == UPDATE_ACTION
            and external_event_id
            != claim.external_event_id
        ):
            raise ValueError(
                "Successful update must preserve "
                "the approved external event ID"
            )

    elif external_event_id is not None:

        raise ValueError(
            "Unconfirmed outcome cannot record "
            "a confirmed external event ID"
        )

    with factory.begin() as session:

        record = lock_execution(
            session,
            claim.execution_id,
        )

        if (
            record.status != "dispatching"
            or record.claim_token != claim.claim_token
            or record.lease_expires_at is None
            or record.lease_expires_at <= clock()
        ):

            return DispatchResult(
                execution_id=record.id,
                status=record.status,
                attempted=True,
                outcome_recorded=False,
            )

        record.status = status
        record.external_event_id = external_event_id
        record.last_error_code = error_code
        record.claim_token = None
        record.lease_expires_at = None

        session.flush()

        return DispatchResult(
            execution_id=record.id,
            status=record.status,
            attempted=True,
            outcome_recorded=True,
        )


def dispatch_calendar_action(
    factory: sessionmaker[Session],
    execution_id: UUID,
    provider: CalendarProvider,
    *,
    action_type: str,
    clock: Clock = utc_now,
) -> DispatchResult:

    if action_type == UPDATE_ACTION:

        if not callable(
            getattr(provider, "update_event", None)
        ):
            raise TypeError(
                "Calendar provider does not support updates"
            )

    result = claim_execution(
        factory,
        execution_id,
        clock=clock,
        action_type=action_type,
    )

    claim = result.claim

    if claim is None:

        return DispatchResult(
            execution_id=execution_id,
            status=result.status,
            attempted=False,
            outcome_recorded=False,
        )

    # The PostgreSQL claim transaction
    # has committed before this point.

    if clock() >= claim.lease_expires_at:

        return DispatchResult(
            execution_id=execution_id,
            status="dispatching",
            attempted=False,
            outcome_recorded=False,
        )

    status = "uncertain"
    external_event_id = None
    error_code = None

    try:

        if claim.action_type == CREATE_ACTION:

            event = provider.create_event(
                event_key=claim.calendar_event_key,
                operation_id=claim.execution_id,
                details=claim.details,
            )

        else:

            # Compare-and-set external modification.
            # The event ID and expected revision
            # come from the approved proposal.

            event = provider.update_event(
                event_key=claim.calendar_event_key,
                operation_id=claim.execution_id,
                external_event_id=(
                    claim.external_event_id
                ),
                expected_revision=(
                    claim.expected_revision
                ),
                details=claim.details,
            )

        if event_matches_claim(event, claim):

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

        status = "failed"
        error_code = "provider_rejected"

    except CalendarTimeoutError:

        status = "uncertain"
        error_code = "provider_timeout"

    except CalendarConflictError:

        status = "needs_review"
        error_code = "provider_conflict"

    except Exception:

        # Unexpected external errors do not
        # prove that the operation failed.

        status = "uncertain"

        error_code = (
            "unexpected_provider_error"
        )

    return finalize_dispatch(
        factory,
        claim,
        status=status,
        external_event_id=external_event_id,
        error_code=error_code,
        clock=clock,
    )


def dispatch_execution(
    factory: sessionmaker[Session],
    execution_id: UUID,
    provider: CalendarProvider,
    *,
    clock: Clock = utc_now,
) -> DispatchResult:

    return dispatch_calendar_action(
        factory,
        execution_id,
        provider,
        action_type=CREATE_ACTION,
        clock=clock,
    )


def dispatch_update_execution(
    factory: sessionmaker[Session],
    execution_id: UUID,
    provider: CalendarUpdateProvider,
    *,
    clock: Clock = utc_now,
) -> DispatchResult:

    return dispatch_calendar_action(
        factory,
        execution_id,
        provider,
        action_type=UPDATE_ACTION,
        clock=clock,
    )
