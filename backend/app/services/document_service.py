import hashlib

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.app.models import (
    ActionProposal,
    Document,
    DocumentVersion,
    EventExtraction,
    URLSourceSnapshot,
)


class DocumentNotFoundError(Exception):
    pass


class InvalidDocumentError(ValueError):
    pass


@dataclass(frozen=True)
class IngestionResult:

    document_id: UUID
    version_id: UUID
    version_number: int
    content_sha256: str
    status: Literal[
        "created",
        "updated",
        "unchanged",
    ]


def calculate_content_hash(content: str) -> str:

    return hashlib.sha256(
        content.encode("utf-8")
    ).hexdigest()


def validate_content(content: str) -> None:

    if not content.strip():

        raise InvalidDocumentError(
            "Document content cannot be empty"
        )

    if "\x00" in content:

        raise InvalidDocumentError(
            "Document content contains invalid characters"
        )


def build_result(
    version: DocumentVersion,
    status: Literal[
        "created",
        "updated",
        "unchanged",
    ],
) -> IngestionResult:

    return IngestionResult(
        document_id=version.document_id,
        version_id=version.id,
        version_number=version.version_number,
        content_sha256=version.content_sha256,
        status=status,
    )


def create_document(
    session: Session,
    source_name: str,
    content: str,
) -> IngestionResult:

    source_name = source_name.strip()

    if not source_name or len(source_name) > 255:

        raise InvalidDocumentError(
            "Source name must contain 1 to 255 characters"
        )

    if "\x00" in source_name:

        raise InvalidDocumentError(
            "Source name contains invalid characters"
        )

    validate_content(content)

    document = Document(
        source_name=source_name
    )

    session.add(document)
    session.flush()

    version = DocumentVersion(
        document_id=document.id,
        version_number=1,
        content=content,
        content_sha256=calculate_content_hash(
            content
        ),
    )

    session.add(version)
    session.flush()

    return build_result(
        version,
        "created",
    )


def supersede_outdated_proposals(
    session: Session,
    document_id: UUID,
    current_version_number: int,
) -> None:

    # The caller must hold the parent document lock.

    outdated_extraction_ids = (
        select(EventExtraction.id)
        .join(
            DocumentVersion,
            EventExtraction.document_version_id
            == DocumentVersion.id,
        )
        .where(
            DocumentVersion.document_id
            == document_id,
            DocumentVersion.version_number
            < current_version_number,
        )
    )

    session.execute(
        update(ActionProposal)
        .where(
            ActionProposal.extraction_id.in_(
                outdated_extraction_ids
            ),
            ActionProposal.status.in_(
                (
                    "pending_approval",
                    "approved",
                )
            ),
        )
        .values(
            status="superseded"
        )
        .execution_options(
            synchronize_session="fetch"
        )
    )


def _lock_latest_version(
    session: Session,
    document_id: UUID,
) -> DocumentVersion:

    locked_document_id = session.execute(
        select(Document.id)
        .where(
            Document.id == document_id
        )
        .with_for_update()
    ).scalar_one_or_none()

    if locked_document_id is None:

        raise DocumentNotFoundError(
            f"Document {document_id} was not found"
        )

    latest_version = session.scalars(
        select(DocumentVersion)
        .where(
            DocumentVersion.document_id
            == document_id
        )
        .order_by(
            DocumentVersion.version_number.desc()
        )
        .limit(1)
        .execution_options(
            populate_existing=True
        )
    ).first()

    if latest_version is None:

        raise RuntimeError(
            "Document has no version history"
        )

    return latest_version


def _append_locked_version(
    session: Session,
    latest_version: DocumentVersion,
    content: str,
    *,
    force_new_version: bool = False,
) -> IngestionResult:

    # Internal helper. The caller must already hold
    # the parent document lock and validate source type.

    validate_content(content)

    content_hash = calculate_content_hash(
        content
    )

    if (
        not force_new_version
        and latest_version.content_sha256
        == content_hash
        and latest_version.content == content
    ):

        return build_result(
            latest_version,
            "unchanged",
        )

    new_version = DocumentVersion(
        document_id=latest_version.document_id,
        version_number=(
            latest_version.version_number + 1
        ),
        content=content,
        content_sha256=content_hash,
    )

    session.add(new_version)
    session.flush()

    supersede_outdated_proposals(
        session=session,
        document_id=latest_version.document_id,
        current_version_number=(
            new_version.version_number
        ),
    )

    return build_result(
        new_version,
        "updated",
    )


def add_document_version(
    session: Session,
    document_id: UUID,
    content: str,
) -> IngestionResult:

    validate_content(content)

    latest_version = _lock_latest_version(
        session,
        document_id,
    )

    # URL-backed documents must use their dedicated
    # refresh workflow. Check the entire history.

    url_snapshot_id = session.scalar(
        select(
            URLSourceSnapshot.document_version_id
        )
        .join(
            DocumentVersion,
            URLSourceSnapshot.document_version_id
            == DocumentVersion.id,
        )
        .where(
            DocumentVersion.document_id
            == document_id
        )
        .limit(1)
    )

    if url_snapshot_id is not None:

        raise InvalidDocumentError(
            "URL-backed documents must be refreshed "
            "through the URL ingestion service"
        )

    return _append_locked_version(
        session,
        latest_version,
        content,
    )

