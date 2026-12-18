from dataclasses import asdict
from datetime import datetime, timedelta
from uuid import UUID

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
    CalendarEvent,
    CalendarEventDetails,
    CalendarProvider,
)
from backend.app.schemas.extraction import ExtractionResult
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    ActionPersistenceResult,
    ExtractionNotFoundError,
    StaleSourceVersionError,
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


class UpdateProposalError(ValueError):
    pass


def verify_source_extraction(
    version: DocumentVersion,
    extraction: EventExtraction,
) -> ExtractionResult:

    actual_hash = calculate_content_hash(
        version.content
    )

    if (
        extraction.document_version_id != version.id
        or actual_hash != version.content_sha256
        or actual_hash != extraction.source_sha256
    ):

        raise ActionIntegrityError(
            "Source extraction binding is inconsistent"
        )

    try:

        stored = ExtractionResult.model_validate(
            extraction.result
        )

        verified = verify_candidate(
            version.content,
            stored.candidate,
        )

    except (ValidationError, ExtractionError) as exc:

        raise ActionIntegrityError(
            "Stored extraction failed evidence validation"
        ) from exc

    if (
        verified.model_dump(mode="json")
        != extraction.result
    ):

        raise ActionIntegrityError(
            "Stored extraction metadata is inconsistent"
        )

    return verified


def serialize_calendar_plan(
    extraction: ExtractionResult,
    *,
    now: datetime,
    duration_minutes: int | None = None,
) -> dict:

    planned = plan_calendar_action(
        extraction,
        now=now,
        duration_minutes=duration_minutes,
    )

    payload = asdict(planned)

    for field in (
        "local_start",
        "local_end",
        "utc_start",
        "utc_end",
    ):

        payload[field] = (
            payload[field].isoformat()
        )

    return payload


def details_from_payload(
    payload: dict,
) -> CalendarEventDetails:

    return CalendarEventDetails(
        title=payload["title"],
        utc_start=payload["utc_start"],
        utc_end=payload["utc_end"],
        timezone_name=payload["timezone_name"],
    )


def load_previous_calendar_event(
    session: Session,
    document_id: UUID,
    current_version: DocumentVersion,
) -> tuple[ActionExecution, CalendarEvent]:

    # Caller must already hold the parent document lock.
    #
    # Select the latest earlier execution, not merely
    # the latest successful execution. An unresolved
    # operation must not be silently ignored.

    binding = session.execute(
        select(
            ActionExecution,
            DocumentVersion,
        )
        .join(
            DocumentVersion,
            ActionExecution.document_version_id
            == DocumentVersion.id,
        )
        .where(
            DocumentVersion.document_id
            == document_id,
            DocumentVersion.version_number
            < current_version.version_number,
        )
        .order_by(
            DocumentVersion.version_number.desc()
        )
        .limit(1)
        .with_for_update(of=ActionExecution)
    ).one_or_none()

    if binding is None:

        raise UpdateProposalError(
            "No previous calendar execution exists"
        )

    execution, version = binding

    if execution.status != "succeeded":

        raise UpdateProposalError(
            "Previous execution is not confirmed successful"
        )

    proposal = session.get(
        ActionProposal,
        execution.proposal_id,
    )

    authorization = session.get(
        ActionAuthorization,
        execution.authorization_id,
    )

    if (
        proposal is None
        or authorization is None
        or authorization.proposal_id != proposal.id
        or authorization.decision != "approved"
        or proposal.status not in (
            "approved",
            "superseded",
        )
        or execution.calendar_event_key != document_id
        or execution.attempt_count < 1
        or not execution.external_event_id
    ):

        raise ActionIntegrityError(
            "Previous execution binding is inconsistent"
        )

    extraction = session.get(
        EventExtraction,
        proposal.extraction_id,
    )

    if extraction is None:

        raise ActionIntegrityError(
            "Previous extraction does not exist"
        )

    verified = verify_source_extraction(
        version,
        extraction,
    )

    fingerprint = calculate_proposal_hash(
        extraction_id=extraction.id,
        document_version_id=version.id,
        source_sha256=version.content_sha256,
        extraction_result=extraction.result,
        payload=proposal.payload,
    )

    if (
        fingerprint != proposal.proposal_sha256
        or fingerprint != authorization.proposal_sha256
        or fingerprint != execution.proposal_sha256
    ):

        raise ActionIntegrityError(
            "Previous execution fingerprint mismatch"
        )

    payload = proposal.payload

    # This phase supports the first rescheduling of
    # a successfully created event.
    #
    # Subsequent update chains will be enabled when
    # update execution and recovery are implemented.

    if payload.get("action_type") != (
        "create_calendar_event"
    ):

        raise UpdateProposalError(
            "Previous update execution is not yet supported"
        )

    try:

        duration_source = payload.get(
            "duration_source"
        )

        if duration_source == "policy_default":

            duration = None

        elif duration_source == "explicit_request":

            duration = payload["duration_minutes"]

            if type(duration) is not int:

                raise ActionIntegrityError(
                    "Previous duration is invalid"
                )

        else:

            raise ActionIntegrityError(
                "Previous duration source is invalid"
            )

        previous_start = datetime.fromisoformat(
            payload["utc_start"]
        )

        rebuilt = serialize_calendar_plan(
            verified,
            now=previous_start - timedelta(
                microseconds=1
            ),
            duration_minutes=duration,
        )

        if rebuilt != payload:

            raise ActionIntegrityError(
                "Previous proposal reconstruction failed"
            )

    except ActionIntegrityError:
        raise

    except (
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
        ActionPlanningError,
    ) as exc:

        raise ActionIntegrityError(
            "Previous proposal validation failed"
        ) from exc

    expected_event = CalendarEvent(
        external_event_id=(
            execution.external_event_id
        ),
        event_key=document_id,
        operation_id=execution.id,
        details=details_from_payload(payload),
        revision=1,
    )

    return execution, expected_event


def build_update_payload(
    desired_payload: dict,
    previous_execution: ActionExecution,
    previous_event: CalendarEvent,
) -> dict:

    if desired_payload.get("action_type") != (
        "create_calendar_event"
    ):

        raise ActionIntegrityError(
            "Invalid desired calendar action"
        )

    return {
        **desired_payload,

        "action_type": "update_calendar_event",

        "update_target": {
            "policy_version": "1.0.0",

            "previous_execution_id": str(
                previous_execution.id
            ),

            "previous_document_version_id": str(
                previous_execution.document_version_id
            ),

            "calendar_event_key": str(
                previous_event.event_key
            ),

            "external_event_id": (
                previous_event.external_event_id
            ),

            "expected_revision": (
                previous_event.revision
            ),

            "previous_details": asdict(
                previous_event.details
            ),
        },
    }


def persist_update_proposal(
    factory: sessionmaker[Session],
    extraction_id: UUID,
    provider: CalendarProvider,
    *,
    now: datetime,
    duration_minutes: int | None = None,
) -> ActionPersistenceResult:

    # First identify the logical document.
    # No database transaction remains open during
    # the external calendar lookup.

    with factory() as session:

        binding = session.execute(
            select(
                DocumentVersion.document_id,
                DocumentVersion.id,
            )
            .join(
                EventExtraction,
                EventExtraction.document_version_id
                == DocumentVersion.id,
            )
            .where(
                EventExtraction.id == extraction_id
            )
        ).one_or_none()

        if binding is None:

            raise ExtractionNotFoundError(
                "Extraction not found"
            )

        document_id, version_id = binding

    observed_event = provider.get_event(
        document_id
    )

    # Revalidate all internal state after the lookup.

    with factory.begin() as session:

        document = session.scalar(
            select(Document)
            .where(Document.id == document_id)
            .with_for_update()
        )

        if document is None:

            raise ActionIntegrityError(
                "Source document no longer exists"
            )

        latest_version_id = session.scalar(
            select(DocumentVersion.id)
            .where(
                DocumentVersion.document_id
                == document_id
            )
            .order_by(
                DocumentVersion.version_number.desc()
            )
            .limit(1)
        )

        if latest_version_id != version_id:

            raise StaleSourceVersionError(
                "Extraction belongs to an outdated "
                "document version"
            )

        version = session.scalar(
            select(DocumentVersion)
            .where(
                DocumentVersion.id == version_id
            )
            .with_for_update()
        )

        extraction = session.scalar(
            select(EventExtraction)
            .where(
                EventExtraction.id == extraction_id
            )
            .with_for_update()
        )

        if (
            version is None
            or extraction is None
            or version.document_id != document_id
        ):

            raise ActionIntegrityError(
                "Current source binding is inconsistent"
            )

        verified = verify_source_extraction(
            version,
            extraction,
        )

        existing_execution_id = session.scalar(
            select(ActionExecution.id)
            .where(
                ActionExecution.document_version_id
                == version_id
            )
        )

        if existing_execution_id is not None:

            raise UpdateProposalError(
                "An execution already exists "
                "for this document version"
            )

        previous_execution, expected_event = (
            load_previous_calendar_event(
                session,
                document_id,
                version,
            )
        )

        if observed_event is None:

            raise UpdateProposalError(
                "Existing external calendar event is missing"
            )

        if observed_event != expected_event:

            raise UpdateProposalError(
                "External calendar state differs "
                "from the previously confirmed event"
            )

        desired_payload = serialize_calendar_plan(
            verified,
            now=now,
            duration_minutes=duration_minutes,
        )

        if details_from_payload(
            desired_payload
        ) == expected_event.details:

            raise UpdateProposalError(
                "Revised event details are unchanged"
            )

        payload = build_update_payload(
            desired_payload,
            previous_execution,
            expected_event,
        )

        fingerprint = calculate_proposal_hash(
            extraction_id=extraction.id,
            document_version_id=version.id,
            source_sha256=version.content_sha256,
            extraction_result=extraction.result,
            payload=payload,
        )

        existing = session.scalar(
            select(ActionProposal)
            .where(
                ActionProposal.extraction_id
                == extraction_id,
                ActionProposal.proposal_sha256
                == fingerprint,
            )
        )

        if existing is not None:

            if existing.payload != payload:

                raise ActionIntegrityError(
                    "Existing update proposal is inconsistent"
                )

            return ActionPersistenceResult(
                proposal_id=existing.id,
                proposal_sha256=fingerprint,
                created=False,
            )

        record = ActionProposal(
            extraction_id=extraction_id,
            proposal_sha256=fingerprint,
            payload=payload,
            status="pending_approval",
        )

        session.add(record)
        session.flush()

        return ActionPersistenceResult(
            proposal_id=record.id,
            proposal_sha256=fingerprint,
            created=True,
        )
