import os
from uuid import uuid4

import pytest
from fastapi import HTTPException

from backend.app.api.documents import (
    retrieve_document_version,
    retrieve_latest_document_version,
)
from backend.app.database import get_session_factory
from backend.app.models import DocumentVersion
from backend.app.services.document_service import (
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


def test_retrieves_exact_historical_source(db_session):
    original = create_document(
        db_session,
        "interview.txt",
        "Interview on January 25, 2027",
    )

    revised = add_document_version(
        db_session,
        original.document_id,
        "Interview on January 28, 2027",
    )

    historical = retrieve_document_version(
        original.document_id,
        original.version_id,
        db_session,
    )

    latest = retrieve_latest_document_version(
        original.document_id,
        db_session,
    )

    assert historical.id == original.version_id
    assert historical.version_number == 1

    assert historical.content == (
        "Interview on January 25, 2027"
    )

    assert historical.content_sha256 == (
        original.content_sha256
    )

    assert latest.id == revised.version_id
    assert latest.version_number == 2

    assert latest.content == (
        "Interview on January 28, 2027"
    )


def test_rejects_version_from_another_document(
    db_session,
):
    first = create_document(
        db_session,
        "first.txt",
        "First document",
    )

    second = create_document(
        db_session,
        "second.txt",
        "Second document",
    )

    with pytest.raises(HTTPException) as error:
        retrieve_document_version(
            first.document_id,
            second.version_id,
            db_session,
        )

    assert error.value.status_code == 404


def test_rejects_unknown_source_version(db_session):
    original = create_document(
        db_session,
        "notice.txt",
        "Original notice",
    )

    with pytest.raises(HTTPException) as error:
        retrieve_document_version(
            original.document_id,
            uuid4(),
            db_session,
        )

    assert error.value.status_code == 404


def test_rejects_inconsistent_source_content(
    db_session,
):
    original = create_document(
        db_session,
        "notice.txt",
        "Original notice",
    )

    version = db_session.get(
        DocumentVersion,
        original.version_id,
    )

    # Simulate inconsistent stored content inside
    # the isolated test transaction.
    version.content = "Unexpected modified content"

    with pytest.raises(HTTPException) as error:
        retrieve_document_version(
            original.document_id,
            original.version_id,
            db_session,
        )

    assert error.value.status_code == 409
