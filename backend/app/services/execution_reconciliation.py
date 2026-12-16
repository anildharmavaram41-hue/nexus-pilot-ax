from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models import (
    ActionAuthorization,
    ActionExecution,
    ActionProposal,
    Document,
    DocumentVersion,
    EventExtraction,
)
from backend.app.providers.calendar_provider import (
    CalendarEventDetails,
    CalendarProvider,
    CalendarTimeoutError,
)
from backend.app.schemas.extraction import ExtractionResult
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    calculate_proposal_hash,
)
from backend.app.services.action_planning import (
    ActionPlanningError,
    plan_calendar_action,
)
from backend.app.services.document_service import (
    calculate_content_hash,
)
from backend.app.services.extraction_service import (
    ExtractionError,
    verify_candidate,
)
from backend.app.services.execution_worker import (
    LEASE_SECONDS,
    Clock,
    DispatchClaim,
    ExecutionNotFoundError,
    event_matches_claim,
    lock_execution,
    utc_now,
)


@dataclass(frozen=True)
class ReconciliationResult:
    execution_id: UUID
    status: str
    lookup_attempted: bool
    outcome_recorded: bool


def validate_historical_execution(
    record: ActionExecution,
    document_id: UUID,
    version: DocumentVersion,
    extraction: EventExtraction,
    proposal: ActionProposal,
    authorization: ActionAuthorization,
) -> CalendarEventDetails:

    # Historical reconciliation must not require
    # the original document version to remain current.
    # It must still verify the original authorization.

    if (
        record.proposal_id != proposal.id
        or record.authorization_id != authorization.id
        or record.document_version_id != version.id
        or record.calendar_event_key != document_id
        or version.document_id != document_id
        or extraction.document_version_id != version.id
        or proposal.extraction_id != extraction.id
        or authorization.proposal_id != proposal.id
        or authorization.decision != "approved"
        or proposal.status not in (
            "approved",
            "superseded",
        )
        or record.attempt_count < 1
        or record.external_event_id is not None
    ):

        raise ActionIntegrityError(
            "Historical execution binding is inconsistent"
        )

    actual_hash = calculate_content_hash(
        version.content
    )

    if (
        actual_hash != version.content_sha256
        or actual_hash != extraction.source_sha256
    ):

        raise ActionIntegrityError(
            "Historical source hash mismatch"
        )

    try:

        stored_result = ExtractionResult.model_validate(
            extraction.result
        )

        verified_result = verify_candidate(
            version.content,
            stored_result.candidate,
        )

        if (
            verified_result.model_dump(mode="json")
            != extraction.result
        ):

            raise ActionIntegrityError(
                "Historical extraction metadata mismatch"
            )

        fingerprint = calculate_proposal_hash(
            extraction_id=extraction.id,
            document_version_id=version.id,
            source_sha256=actual_hash,
            extraction_result=extraction.result,
            payload=proposal.payload,
        )

        if (
            fingerprint != proposal.proposal_sha256
            or fingerprint != authorization.proposal_sha256
            or fingerprint != record.proposal_sha256
        ):

            raise ActionIntegrityError(
                "Historical fingerprint mismatch"
            )

        payload = proposal.payload

        if (
            payload.get("action_type")
            != "create_calendar_event"
        ):

            raise ActionIntegrityError(
                "Unsupported historical action"
            )

        duration_source = payload.get(
            "duration_source"
        )

        if duration_source == "policy_default":

            duration = None

        elif duration_source == "explicit_request":

            duration = payload["duration_minutes"]

            if type(duration) is not int:

                raise ActionIntegrityError(
                    "Historical duration is invalid"
                )

        else:

            raise ActionIntegrityError(
                "Historical duration source is invalid"
            )

        # Reconstruct the historical action without
        # imposing today's future-event requirement.
        # This reference time is only for reconstruction,
        # never for authorization of a new dispatch.

        event_start = datetime.fromisoformat(
            payload["utc_start"]
        )

        rebuilt = plan_calendar_action(
            verified_result,
            now=event_start - timedelta(
                microseconds=1
            ),
            duration_minutes=duration,
        )

        rebuilt_payload = asdict(rebuilt)

        for field in (
            "local_start",
            "local_end",
            "utc_start",
            "utc_end",
        ):

            rebuilt_payload[field] = (
                rebuilt_payload[field].isoformat()
            )

        if rebuilt_payload != payload:

            raise ActionIntegrityError(
                "Historical payload reconstruction failed"
            )

        return CalendarEventDetails(
            title=payload["title"],
            utc_start=payload["utc_start"],
            utc_end=payload["utc_end"],
            timezone_name=payload["timezone_name"],
        )

    except ActionIntegrityError:
        raise

    except (
        ValidationError,
        ExtractionError,
        ActionPlanningError,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
    ) as exc:

        raise ActionIntegrityError(
            "Historical action validation failed"
        ) from exc


def reconciliation_eligible(
    record: ActionExecution,
    now: datetime,
) -> bool:

    if record.status == "uncertain":
        return True

    return (
        record.status in (
            "dispatching",
            "reconciling",
        )
        and record.lease_expires_at is not None
        and record.lease_expires_at <= now
    )


def mark_integrity_problem(
    record: ActionExecution,
) -> None:

    record.status = "needs_review"
    record.last_error_code = (
        "historical_integrity_error"
    )

    record.claim_token = None
    record.lease_expires_at = None


def claim_reconciliation(
    factory: sessionmaker[Session],
    execution_id: UUID,
    *,
    clock: Clock = utc_now,
) -> tuple[str, DispatchClaim | None]:

    with factory.begin() as session:

        binding = session.execute(
            select(
                ActionProposal.id,
                EventExtraction.id,
                DocumentVersion.id,
                DocumentVersion.document_id,
            )
            .select_from(ActionExecution)
            .join(
                ActionProposal,
                ActionExecution.proposal_id
                == ActionProposal.id,
            )
            .join(
                EventExtraction,
                ActionProposal.extraction_id
                == EventExtraction.id,
            )
            .join(
                DocumentVersion,
                EventExtraction.document_version_id
                == DocumentVersion.id,
            )
            .where(
                ActionExecution.id == execution_id
            )
        ).one_or_none()

        if binding is None:

            raise ExecutionNotFoundError(
                "Execution not found"
            )

        (
            proposal_id,
            extraction_id,
            version_id,
            document_id,
        ) = binding

        # Preserve the application's existing
        # document-first database lock order.

        document = session.scalar(
            select(Document)
            .where(Document.id == document_id)
            .with_for_update()
        )

        version = session.scalar(
            select(DocumentVersion)
            .where(DocumentVersion.id == version_id)
            .with_for_update()
        )

        extraction = session.scalar(
            select(EventExtraction)
            .where(
                EventExtraction.id == extraction_id
            )
            .with_for_update()
        )

        proposal = session.scalar(
            select(ActionProposal)
            .where(ActionProposal.id == proposal_id)
            .with_for_update()
        )

        authorization = session.scalar(
            select(ActionAuthorization)
            .where(
                ActionAuthorization.proposal_id
                == proposal_id
            )
            .with_for_update()
        )

        record = lock_execution(
            session,
            execution_id,
        )

        # Creation recovery must not consume
        # an update execution's recovery state.
        if (
            proposal is not None
            and proposal.payload.get("action_type")
            == "update_calendar_event"
        ):
            return record.status, None

        now = clock()

        if not reconciliation_eligible(
            record,
            now,
        ):

            return record.status, None

        if any(
            item is None
            for item in (
                document,
                version,
                extraction,
                proposal,
                authorization,
            )
        ):

            mark_integrity_problem(record)

            return record.status, None

        try:

            details = validate_historical_execution(
                record=record,
                document_id=document_id,
                version=version,
                extraction=extraction,
                proposal=proposal,
                authorization=authorization,
            )

        except ActionIntegrityError:

            mark_integrity_problem(record)

            return record.status, None

        claim_token = uuid4()

        lease_expires_at = clock() + timedelta(
            seconds=LEASE_SECONDS
        )

        record.status = "reconciling"
        record.claim_token = claim_token
        record.lease_expires_at = lease_expires_at

        session.flush()

        return (
            "reconciling",
            DispatchClaim(
                execution_id=record.id,
                claim_token=claim_token,
                calendar_event_key=(
                    record.calendar_event_key
                ),
                details=details,
                lease_expires_at=lease_expires_at,
            ),
        )


def finalize_reconciliation(
    factory: sessionmaker[Session],
    claim: DispatchClaim,
    *,
    status: str,
    external_event_id: str | None = None,
    error_code: str | None = None,
    clock: Clock = utc_now,
) -> ReconciliationResult:

    if status not in (
        "succeeded",
        "uncertain",
        "needs_review",
    ):

        raise ValueError(
            "Invalid reconciliation outcome"
        )

    if status == "succeeded":

        if (
            not isinstance(external_event_id, str)
            or not external_event_id.strip()
            or len(external_event_id) > 255
        ):

            raise ValueError(
                "Verified success requires an event ID"
            )

    elif external_event_id is not None:

        raise ValueError(
            "Unverified outcome cannot record "
            "a confirmed event ID"
        )

    with factory.begin() as session:

        record = lock_execution(
            session,
            claim.execution_id,
        )

        if (
            record.status != "reconciling"
            or record.claim_token != claim.claim_token
            or record.lease_expires_at is None
            or record.lease_expires_at <= clock()
        ):

            return ReconciliationResult(
                execution_id=record.id,
                status=record.status,
                lookup_attempted=True,
                outcome_recorded=False,
            )

        record.status = status
        record.external_event_id = external_event_id
        record.last_error_code = error_code
        record.claim_token = None
        record.lease_expires_at = None

        session.flush()

        return ReconciliationResult(
            execution_id=record.id,
            status=record.status,
            lookup_attempted=True,
            outcome_recorded=True,
        )


def reconcile_execution(
    factory: sessionmaker[Session],
    execution_id: UUID,
    provider: CalendarProvider,
    *,
    clock: Clock = utc_now,
) -> ReconciliationResult:

    status, claim = claim_reconciliation(
        factory,
        execution_id,
        clock=clock,
    )

    if claim is None:

        return ReconciliationResult(
            execution_id=execution_id,
            status=status,
            lookup_attempted=False,
            outcome_recorded=False,
        )

    if clock() >= claim.lease_expires_at:

        return ReconciliationResult(
            execution_id=execution_id,
            status="reconciling",
            lookup_attempted=False,
            outcome_recorded=False,
        )

    external_event_id = None

    # External lookup occurs outside PostgreSQL
    # transactions. This service performs no writes
    # to the external calendar.

    try:

        event = provider.get_event(
            claim.calendar_event_key
        )

        if event is None:

            status = "uncertain"

            error_code = (
                "external_event_not_found"
            )

        elif event_matches_claim(event, claim):

            status = "succeeded"
            external_event_id = (
                event.external_event_id
            )

            error_code = None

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

    return finalize_reconciliation(
        factory,
        claim,
        status=status,
        external_event_id=external_event_id,
        error_code=error_code,
        clock=clock,
    )
