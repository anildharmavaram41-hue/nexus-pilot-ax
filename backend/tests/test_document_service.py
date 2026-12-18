import hashlib
import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from backend.app.database import get_session_factory
from backend.app.models import DocumentVersion
from backend.app.services.document_service import (
    DocumentNotFoundError,
    InvalidDocumentError,
    add_document_version,
    create_document,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


@pytest.fixture
def db_session():
    with get_session_factory()() as session:
        try:
            yield session
        finally:
            session.rollback()


def test_create_document(db_session):
    content = "Interview scheduled for December 20"

    result = create_document(
        db_session,
        "interview.txt",
        content,
    )

    assert result.status == "created"
    assert result.version_number == 1
    assert result.document_id is not None
    assert result.version_id is not None

    assert result.content_sha256 == hashlib.sha256(
        content.encode("utf-8")
    ).hexdigest()


def test_identical_content_returns_existing_version(
    db_session,
):
    original = create_document(
        db_session,
        "interview.txt",
        "Interview on December 20",
    )

    duplicate = add_document_version(
        db_session,
        original.document_id,
        "Interview on December 20",
    )

    assert duplicate.status == "unchanged"
    assert duplicate.version_number == 1
    assert duplicate.version_id == original.version_id

    versions = db_session.scalars(
        select(DocumentVersion).where(
            DocumentVersion.document_id
            == original.document_id
        )
    ).all()

    assert len(versions) == 1


def test_modified_content_creates_new_version(
    db_session,
):
    original = create_document(
        db_session,
        "interview.txt",
        "Interview on December 20",
    )

    updated = add_document_version(
        db_session,
        original.document_id,
        "Interview on December 22",
    )

    assert updated.status == "updated"
    assert updated.version_number == 2
    assert updated.document_id == original.document_id
    assert updated.version_id != original.version_id
    assert updated.content_sha256 != original.content_sha256

    versions = db_session.scalars(
        select(DocumentVersion)
        .where(
            DocumentVersion.document_id
            == original.document_id
        )
        .order_by(DocumentVersion.version_number)
    ).all()

    assert len(versions) == 2
    assert versions[0].content == "Interview on December 20"
    assert versions[1].content == "Interview on December 22"


def test_restored_content_creates_new_version(
    db_session,
):
    original = create_document(
        db_session,
        "interview.txt",
        "Interview on December 20",
    )

    add_document_version(
        db_session,
        original.document_id,
        "Interview on December 22",
    )

    restored = add_document_version(
        db_session,
        original.document_id,
        "Interview on December 20",
    )

    assert restored.status == "updated"
    assert restored.version_number == 3
    assert restored.version_id != original.version_id
    assert restored.content_sha256 == original.content_sha256


def test_unknown_document_rejected(db_session):
    with pytest.raises(DocumentNotFoundError):
        add_document_version(
            db_session,
            uuid4(),
            "Updated content",
        )


def test_empty_document_content_rejected(db_session):
    with pytest.raises(InvalidDocumentError):
        create_document(
            db_session,
            "empty.txt",
            "   ",
        )


def test_empty_source_name_rejected(db_session):
    with pytest.raises(InvalidDocumentError):
        create_document(
            db_session,
            "",
            "Valid document content",
        )


def test_same_filename_can_identify_distinct_documents(
    db_session,
):
    first = create_document(
        db_session,
        "interview.txt",
        "Company A interview",
    )

    second = create_document(
        db_session,
        "interview.txt",
        "Company B interview",
    )

    assert first.document_id != second.document_id
    assert first.version_number == 1
    assert second.version_number == 1
