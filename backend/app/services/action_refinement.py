import re

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models import (
    ActionAuthorization,
    ActionExecution,
    ActionProposal,
    DocumentVersion,
    EventExtraction,
)

from backend.app.services.action_authorization import (
    FingerprintMismatchError,
    validate_locked_proposal,
)

from backend.app.services.action_persistence import (
    ActionIntegrityError,
    ActionPersistenceResult,
    calculate_proposal_hash,
)

from backend.app.services.action_update import (
    serialize_calendar_plan,
    verify_source_extraction,
)

from backend.app.services.instruction_service import (
    InstructionError,
    parse_duration,
)


MAX_REFINEMENT_CHARACTERS = 400


class RefinementError(ValueError):
    pass


class RefinementConflictError(RefinementError):
    pass


DURATION_PATTERN = re.compile(
    r"(?:actually,?\s+)?"
    r"(?:please\s+)?"
    r"(?:"
    r"make it\s+"
    r"|change (?:the )?duration to\s+"
    r"|set (?:the )?duration to\s+"
    r")"
    r"(?P<duration>"
    r"[0-9]{1,3}\s+(?:minutes?|hours?)"
    r"|one hour"
    r"|an hour"
    r"|half an hour"
    r")"
    r"(?:\s+long)?"
    r"[.!]?",
    flags=re.IGNORECASE,
)


def parse_refinement(
    message: str,
) -> int:

    if (
        not isinstance(message, str)
        or not message.strip()
        or "\x00" in message
        or len(message)
        > MAX_REFINEMENT_CHARACTERS
    ):

        raise RefinementError(
            "Invalid refinement message"
        )

    match = DURATION_PATTERN.fullmatch(
        message.strip()
    )

    if match is None:

        raise RefinementError(
            "Only explicit duration adjustments "
            "are currently supported"
        )

    try:

        return parse_duration(
            match.group("duration")
        )

    except InstructionError as exc:

        raise RefinementError(
            str(exc)
        ) from exc


def refine_action_proposal(
    factory: sessionmaker[Session],
    proposal_id: UUID,
    expected_sha256: str,
    message: str,
    *,
    now: datetime,
) -> ActionPersistenceResult:

    duration = parse_refinement(
        message
    )

    if (
        not isinstance(expected_sha256, str)
        or not re.fullmatch(
            r"[0-9a-f]{64}",
            expected_sha256,
        )
    ):

        raise FingerprintMismatchError(
            "Invalid proposal fingerprint format"
        )

    with factory.begin() as session:

        # Reuse existing document-first locking,
        # source validation and fingerprint checks.

        validated = validate_locked_proposal(
            session,
            proposal_id,
            now=now,
            expected_sha256=expected_sha256,
        )

        previous = validated.proposal

        if previous.status != "pending_approval":

            raise RefinementConflictError(
                "Only pending proposals "
                "can be refined"
            )

        if (
            previous.payload.get("action_type")
            != "create_calendar_event"
        ):

            raise RefinementError(
                "Only calendar creation proposals "
                "support duration refinement"
            )

        authorization = session.scalar(
            select(ActionAuthorization.id)
            .where(
                ActionAuthorization.proposal_id
                == previous.id
            )
        )

        if authorization is not None:

            raise ActionIntegrityError(
                "Pending proposal already "
                "has an authorization"
            )

        execution = session.scalar(
            select(ActionExecution.id)
            .join(
                DocumentVersion,
                ActionExecution.document_version_id
                == DocumentVersion.id,
            )
            .where(
                DocumentVersion.document_id
                == validated.document_id
            )
            .limit(1)
        )

        if execution is not None:

            raise RefinementConflictError(
                "Document already has an "
                "execution record"
            )

        competing = session.scalar(
            select(ActionProposal.id)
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
                DocumentVersion.document_id
                == validated.document_id,
                ActionProposal.id != previous.id,
                ActionProposal.status.in_(
                    [
                        "pending_approval",
                        "approved",
                    ]
                ),
            )
            .limit(1)
        )

        if competing is not None:

            raise RefinementConflictError(
                "Another active proposal exists "
                "for this document"
            )

        if (
            duration
            == previous.payload["duration_minutes"]
        ):

            raise RefinementError(
                "The proposal already has "
                "the requested duration"
            )

        version = session.get(
            DocumentVersion,
            validated.document_version_id,
        )

        extraction = session.get(
            EventExtraction,
            previous.extraction_id,
        )

        if (
            version is None
            or extraction is None
        ):

            raise ActionIntegrityError(
                "Proposal source is missing"
            )

        verified = verify_source_extraction(
            version,
            extraction,
        )

        # Preserve all original event information.
        # Only the explicit duration changes.

        payload = serialize_calendar_plan(
            verified,
            now=now,
            duration_minutes=duration,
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
                == extraction.id,
                ActionProposal.proposal_sha256
                == fingerprint,
            )
        )

        if existing is not None:

            # Never reactivate an old rejected,
            # approved or superseded proposal.

            raise RefinementConflictError(
                "An identical historical proposal "
                "already exists"
            )

        replacement = ActionProposal(
            extraction_id=extraction.id,
            proposal_sha256=fingerprint,
            payload=payload,
            status="pending_approval",
        )

        # Supersession and replacement creation
        # happen in the same database transaction.

        previous.status = "superseded"

        session.add(replacement)
        session.flush()

        return ActionPersistenceResult(
            proposal_id=replacement.id,
            proposal_sha256=fingerprint,
            created=True,
        )
