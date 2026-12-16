from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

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
    CalendarEvent,
    CalendarEventDetails,
    CalendarProvider,
    CalendarTimeoutError,
)
from backend.app.services.action_authorization import (
    reconstruct_proposal_payload,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    calculate_proposal_hash,
)
from backend.app.services.action_update import (
    details_from_payload,
    verify_source_extraction,
)
from backend.app.services.execution_worker import (
    CREATE_ACTION,
    UPDATE_ACTION,
    LEASE_SECONDS,
    Clock,
    DispatchClaim,
    ExecutionNotFoundError,
    event_matches_claim,
    lock_execution,
    utc_now,
)


@dataclass(frozen=True)
class RecoveryClaim(DispatchClaim):

    previous_event: CalendarEvent | None = None


@dataclass(frozen=True)
class ReconciliationResult:

    execution_id: UUID
    status: str
    lookup_attempted: bool
    outcome_recorded: bool


def previous_event_from_payload(
    payload: dict,
) -> CalendarEvent | None:

    if payload["action_type"] == CREATE_ACTION:
        return None

    target = payload["update_target"]

    return CalendarEvent(
        external_event_id=target[
            "external_event_id"
        ],
        event_key=UUID(
            target["calendar_event_key"]
        ),
        operation_id=UUID(
            target["previous_execution_id"]
        ),
        details=CalendarEventDetails(
            **target["previous_details"]
        ),
        revision=target["expected_revision"],
    )


def validate_historical_execution(
    session: Session,
    record: ActionExecution,
    document_id: UUID,
    version: DocumentVersion,
    extraction: EventExtraction,
    proposal: ActionProposal,
    authorization: ActionAuthorization,
) -> dict:

    # Historical recovery does not require
    # the original source to remain current.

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

    try:

        verified = verify_source_extraction(
            version,
            extraction,
        )

        payload = proposal.payload

        fingerprint = calculate_proposal_hash(
            extraction_id=extraction.id,
            document_version_id=version.id,
            source_sha256=version.content_sha256,
            extraction_result=extraction.result,
            payload=payload,
        )

        if (
            fingerprint != proposal.proposal_sha256
            or fingerprint
            != authorization.proposal_sha256
            or fingerprint != record.proposal_sha256
        ):

            raise ActionIntegrityError(
                "Historical fingerprint mismatch"
            )

        event_start = datetime.fromisoformat(
            payload["utc_start"]
        )

        # Historical reconstruction only.
        # This reference time cannot authorize
        # another external write.

        rebuilt = reconstruct_proposal_payload(
            session,
            proposal=proposal,
            document_id=document_id,
            version=version,
            verified_result=verified,
            now=event_start - timedelta(
                microseconds=1
            ),
        )

        rebuilt_fingerprint = calculate_proposal_hash(
            extraction_id=extraction.id,
            document_version_id=version.id,
            source_sha256=version.content_sha256,
            extraction_result=extraction.result,
            payload=rebuilt,
        )

        if (
            rebuilt != payload
            or rebuilt_fingerprint != fingerprint
        ):

            raise ActionIntegrityError(
                "Historical payload reconstruction failed"
            )

        return rebuilt

    except ActionIntegrityError:
        raise

    except (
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
    action_type: str = CREATE_ACTION,
) -> tuple[str, RecoveryClaim | None]:

    if action_type not in (
        CREATE_ACTION,
        UPDATE_ACTION,
    ):

        raise ValueError(
            "Unsupported recovery action type"
        )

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

        # Preserve document-first locking.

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

        if not reconciliation_eligible(
            record,
            clock(),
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

        actual_action = proposal.payload.get(
            "action_type"
        )

        if actual_action not in (
            CREATE_ACTION,
            UPDATE_ACTION,
        ):

            mark_integrity_problem(record)

            return record.status, None

        # The wrong recovery pathway must
        # leave the execution untouched.

        if actual_action != action_type:

            return record.status, None

        try:

            payload = validate_historical_execution(
                session=session,
                record=record,
                document_id=document_id,
                version=version,
                extraction=extraction,
                proposal=proposal,
                authorization=authorization,
            )

            details = details_from_payload(
                payload
            )

            previous_event = (
                previous_event_from_payload(
                    payload
                )
            )

        except (
            ActionIntegrityError,
            KeyError,
            TypeError,
            ValueError,
        ):

            mark_integrity_problem(record)

            return record.status, None

        token = uuid4()

        expires_at = clock() + timedelta(
            seconds=LEASE_SECONDS
        )

        record.status = "reconciling"
        record.claim_token = token
        record.lease_expires_at = expires_at

        session.flush()

        return (
            "reconciling",
            RecoveryClaim(
                execution_id=record.id,
                claim_token=token,
                calendar_event_key=(
                    record.calendar_event_key
                ),
                details=details,
                lease_expires_at=expires_at,
                action_type=action_type,
                external_event_id=(
                    previous_event.external_event_id
                    if previous_event is not None
                    else None
                ),
                expected_revision=(
                    previous_event.revision
                    if previous_event is not None
                    else 0
                ),
                previous_event=previous_event,
            ),
        )


def observe_calendar(
    provider: CalendarProvider,
    claim: RecoveryClaim,
) -> tuple[str, str | None, str | None]:

    # Return:
    # status, confirmed external ID, error code.
    #
    # This function performs no external writes.

    try:

        event = provider.get_event(
            claim.calendar_event_key
        )

        if (
            event is not None
            and event_matches_claim(event, claim)
        ):

            return (
                "succeeded",
                event.external_event_id,
                None,
            )

        if claim.action_type == CREATE_ACTION:

            if event is None:

                return (
                    "retry_candidate",
                    None,
                    "external_event_not_found",
                )

        elif claim.action_type == UPDATE_ACTION:

            if event is None:

                return (
                    "needs_review",
                    None,
                    "external_event_missing",
                )

            # An update can be retried only
            # when the original event still
            # matches every approved target field.

            if (
                isinstance(event, CalendarEvent)
                and type(event.revision) is int
                and event == claim.previous_event
            ):

                return (
                    "retry_candidate",
                    None,
                    "update_not_confirmed",
                )

        return (
            "needs_review",
            None,
            "external_event_conflict",
        )

    except CalendarTimeoutError:

        return (
            "uncertain",
            None,
            "reconciliation_lookup_timeout",
        )

    except Exception:

        return (
            "uncertain",
            None,
            "unexpected_lookup_error",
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

        if (
            claim.action_type == UPDATE_ACTION
            and external_event_id
            != claim.external_event_id
        ):

            raise ValueError(
                "Recovered update must preserve "
                "the approved external event ID"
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
    action_type: str = CREATE_ACTION,
) -> ReconciliationResult:

    status, claim = claim_reconciliation(
        factory,
        execution_id,
        clock=clock,
        action_type=action_type,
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

    # PostgreSQL transactions are closed
    # before inspecting external state.

    status, external_id, error_code = (
        observe_calendar(
            provider,
            claim,
        )
    )

    # Read-only reconciliation cannot authorize
    # or perform a subsequent dispatch.

    if status == "retry_candidate":
        status = "uncertain"

    return finalize_reconciliation(
        factory,
        claim,
        status=status,
        external_event_id=external_id,
        error_code=error_code,
        clock=clock,
    )


def reconcile_update_execution(
    factory: sessionmaker[Session],
    execution_id: UUID,
    provider: CalendarProvider,
    *,
    clock: Clock = utc_now,
) -> ReconciliationResult:

    return reconcile_execution(
        factory,
        execution_id,
        provider,
        clock=clock,
        action_type=UPDATE_ACTION,
    )
