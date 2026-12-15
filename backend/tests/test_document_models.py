import hashlib
import os
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from backend.app.database import get_session_factory
from backend.app.models import Document, DocumentVersion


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


def create_document(session):
    document = Document(
        source_name="interview_invitation.txt"
    )
    session.add(document)
    session.flush()
    return document


def create_version(document_id, number, content):
    return DocumentVersion(
        document_id=document_id,
        version_number=number,
        content=content,
        content_sha256=hashlib.sha256(
            content.encode("utf-8")
        ).hexdigest(),
    )


def test_document_version_storage(db_session):
    document = create_document(db_session)
    document_id = document.id

    version_one = create_version(
        document_id,
        1,
        "Interview: December 20, 10 AM",
    )

    version_two = create_version(
        document_id,
        2,
        "Interview: December 22, 2 PM",
    )

    db_session.add_all([version_one, version_two])
    db_session.flush()
    db_session.expunge_all()

    versions = db_session.scalars(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == document_id)
        .order_by(DocumentVersion.version_number)
    ).all()

    assert len(versions) == 2
    assert versions[0].version_number == 1
    assert versions[1].version_number == 2
    assert versions[0].content == "Interview: December 20, 10 AM"
    assert versions[1].content == "Interview: December 22, 2 PM"
    assert versions[0].content_sha256 != versions[1].content_sha256


def test_duplicate_version_number_rejected(db_session):
    document = create_document(db_session)

    db_session.add(
        create_version(document.id, 1, "Original content")
    )
    db_session.flush()

    db_session.add(
        create_version(document.id, 1, "Modified content")
    )

    with pytest.raises(DBAPIError) as exc_info:
        db_session.flush()

    assert exc_info.value.orig.args[0]["C"] == "23505"


def test_invalid_version_number_rejected(db_session):
    document = create_document(db_session)

    db_session.add(
        create_version(document.id, 0, "Invalid version")
    )

    with pytest.raises(DBAPIError) as exc_info:
        db_session.flush()

    assert exc_info.value.orig.args[0]["C"] == "23514"


def test_orphan_document_version_rejected(db_session):
    db_session.add(
        create_version(uuid4(), 1, "Orphan version")
    )

    with pytest.raises(DBAPIError) as exc_info:
        db_session.flush()

    assert exc_info.value.orig.args[0]["C"] == "23503"


def test_document_deletion_restricted(db_session):
    document = create_document(db_session)

    db_session.add(
        create_version(document.id, 1, "Original content")
    )
    db_session.flush()

    db_session.delete(document)

    with pytest.raises(DBAPIError) as exc_info:
        db_session.flush()

    assert exc_info.value.orig.args[0]["C"] == "23001"
