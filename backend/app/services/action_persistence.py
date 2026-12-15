import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models import (
    ActionProposal,
    Document,
    DocumentVersion,
    EventExtraction,
)
from backend.app.schemas.extraction import ExtractionResult
from backend.app.services.document_service import (
    calculate_content_hash,
)
from backend.app.services.extraction_service import (
    ExtractionError,
    verify_candidate,
)
from backend.app.services.action_planning import (
    plan_calendar_action,
)


class ExtractionNotFoundError(Exception):
    pass


class StaleSourceVersionError(ValueError):
    pass


class ActionIntegrityError(ValueError):
    pass


@dataclass(frozen=True)
class ActionPersistenceResult:
    proposal_id: UUID
    proposal_sha256: str
    created: bool


def calculate_proposal_hash(
    *,
    extraction_id: UUID,
    document_version_id: UUID,
    source_sha256: str,
    extraction_result: dict,
    payload: dict,
) -> str:

    binding = {
        "extraction_id": str(extraction_id),
        "document_version_id": str(document_version_id),
        "source_sha256": source_sha256,
        "extraction_result": extraction_result,
        "payload": payload,
    }

    canonical = json.dumps(
        binding,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )

    return hashlib.sha256(
        canonical.encode("utf-8")
    ).hexdigest()


def persist_action_proposal(
    factory: sessionmaker[Session],
    extraction_id: UUID,
    *,
    now: datetime,
    duration_minutes: int | None = None,
) -> ActionPersistenceResult:

    with factory.begin() as session:

        # Identify the document and source revision.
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

        # Coordinate with the document revision service.
        # Both services acquire the parent document lock.
        locked_document = session.scalar(
            select(Document.id)
            .where(Document.id == document_id)
            .with_for_update()
        )

        if locked_document is None:
            raise ActionIntegrityError(
                "Source document no longer exists"
            )

        # Check the latest revision after acquiring the lock.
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

        if extraction is None:
            raise ExtractionNotFoundError(
                "Extraction no longer exists"
            )

        if (
            version is None
            or version.document_id != document_id
            or extraction.document_version_id != version_id
        ):
            raise ActionIntegrityError(
                "Source version binding is inconsistent"
            )

        # Verify source and extraction integrity.
        actual_hash = calculate_content_hash(
            version.content
        )

        if (
            actual_hash != version.content_sha256
            or actual_hash != extraction.source_sha256
        ):
            raise ActionIntegrityError(
                "Source content hash mismatch"
            )

        # Revalidate the stored extraction independently.
        try:
            stored_result = (
                ExtractionResult.model_validate(
                    extraction.result
                )
            )

            verified_result = verify_candidate(
                version.content,
                stored_result.candidate,
            )

        except (ValidationError, ExtractionError) as exc:
            raise ActionIntegrityError(
                "Stored extraction failed evidence validation"
            ) from exc

        if (
            verified_result.model_dump(mode="json")
            != extraction.result
        ):
            raise ActionIntegrityError(
                "Stored extraction metadata is inconsistent"
            )

        # Create the deterministic calendar action.
        proposal = plan_calendar_action(
            verified_result,
            now=now,
            duration_minutes=duration_minutes,
        )

        payload = asdict(proposal)

        for field in (
            "local_start",
            "local_end",
            "utc_start",
            "utc_end",
        ):
            payload[field] = payload[field].isoformat()

        fingerprint = calculate_proposal_hash(
            extraction_id=extraction_id,
            document_version_id=version_id,
            source_sha256=actual_hash,
            extraction_result=extraction.result,
            payload=payload,
        )

        # Check for an identical proposal.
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
                    "Existing proposal payload is inconsistent"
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
