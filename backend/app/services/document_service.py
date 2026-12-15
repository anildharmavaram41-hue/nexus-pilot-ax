import hashlib
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models import Document, DocumentVersion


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
    status: Literal["created", "updated", "unchanged"]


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
    status: Literal["created", "updated", "unchanged"],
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
        content_sha256=calculate_content_hash(content),
    )

    session.add(version)
    session.flush()

    return build_result(version, "created")


def add_document_version(
    session: Session,
    document_id: UUID,
    content: str,
) -> IngestionResult:
    validate_content(content)

    content_hash = calculate_content_hash(content)

    locked_document_id = session.execute(
        select(Document.id)
        .where(Document.id == document_id)
        .with_for_update()
    ).scalar_one_or_none()

    if locked_document_id is None:
        raise DocumentNotFoundError(
            f"Document {document_id} was not found"
        )

    latest_version = session.scalars(
        select(DocumentVersion)
        .where(
            DocumentVersion.document_id == document_id
        )
        .order_by(
            DocumentVersion.version_number.desc()
        )
        .limit(1)
    ).first()

    if latest_version is None:
        raise RuntimeError(
            "Document has no version history"
        )

    if (
        latest_version.content_sha256 == content_hash
        and latest_version.content == content
    ):
        return build_result(
            latest_version,
            "unchanged",
        )

    new_version = DocumentVersion(
        document_id=document_id,
        version_number=latest_version.version_number + 1,
        content=content,
        content_sha256=content_hash,
    )

    session.add(new_version)
    session.flush()

    return build_result(
        new_version,
        "updated",
    )
