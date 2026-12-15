from collections.abc import Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models import DocumentVersion, EventExtraction
from backend.app.services.document_service import calculate_content_hash
from backend.app.services.extraction_service import extract_event


PIPELINE_VERSION = "1.0.0"


class SourceVersionNotFoundError(Exception):
    pass


class SourceIntegrityError(ValueError):
    pass


def persist_event_extraction(
    factory: sessionmaker[Session],
    document_version_id: UUID,
    provider: Callable[[str], str],
    provider_name: str,
    model_name: str,
) -> UUID:

    # Phase 1: Read the exact source version.
    with factory() as session:
        version = session.get(
            DocumentVersion,
            document_version_id,
        )

        if version is None:
            raise SourceVersionNotFoundError(
                "Document version not found"
            )

        source_content = version.content
        source_hash = version.content_sha256

        if calculate_content_hash(source_content) != source_hash:
            raise SourceIntegrityError(
                "Stored document content does not match its hash"
            )

    # Phase 2: Run AI inference without an open DB session.
    extraction_result = extract_event(
        source_content,
        provider,
    )

    # Phase 3: Recheck source integrity and persist atomically.
    with factory.begin() as session:
        current_version = session.scalars(
            select(DocumentVersion)
            .where(
                DocumentVersion.id == document_version_id
            )
            .with_for_update()
        ).one_or_none()

        if current_version is None:
            raise SourceVersionNotFoundError(
                "Source version no longer exists"
            )

        if (
            current_version.content != source_content
            or current_version.content_sha256 != source_hash
            or calculate_content_hash(current_version.content)
            != source_hash
        ):
            raise SourceIntegrityError(
                "Source content changed during extraction"
            )

        record = EventExtraction(
            document_version_id=document_version_id,
            source_sha256=source_hash,
            provider=provider_name,
            model_name=model_name,
            pipeline_version=PIPELINE_VERSION,
            result=extraction_result.model_dump(mode="json"),
        )

        session.add(record)
        session.flush()

        extraction_id = record.id

    return extraction_id
