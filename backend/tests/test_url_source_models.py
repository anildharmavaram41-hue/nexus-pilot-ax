import os
from uuid import uuid4

import pytest

from sqlalchemy.exc import DBAPIError

from backend.app.database import get_session_factory
from backend.app.models import (
    DocumentVersion,
    URLSourceSnapshot,
)
from backend.app.services.document_service import (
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


@pytest.fixture
def document_version(db_session):

    result = create_document(
        db_session,
        "example.com",
        "Technical interview on December 24",
    )

    return result.version_id


def make_snapshot(
    version_id,
    **overrides,
):

    values = {
        "document_version_id": version_id,
        "requested_url": (
            "https://example.com/notice"
        ),
        "final_url": (
            "https://example.com/current-notice"
        ),
        "media_type": "text/html",
        "page_count": None,
    }

    values.update(overrides)

    return URLSourceSnapshot(
        **values
    )


@pytest.mark.parametrize(
    "media_type,page_count",
    [
        ("text/html", None),
        ("application/xhtml+xml", None),
        ("text/plain", None),
        ("application/pdf", 1),
        ("application/pdf", 100),
    ],
)
def test_valid_snapshot_storage(
    db_session,
    document_version,
    media_type,
    page_count,
):

    snapshot = make_snapshot(
        document_version,
        media_type=media_type,
        page_count=page_count,
    )

    db_session.add(snapshot)
    db_session.flush()

    db_session.expunge_all()

    stored = db_session.get(
        URLSourceSnapshot,
        document_version,
    )

    assert stored is not None

    assert stored.requested_url == (
        "https://example.com/notice"
    )

    assert stored.final_url == (
        "https://example.com/current-notice"
    )

    assert stored.media_type == media_type

    assert stored.page_count == page_count

    assert stored.recorded_at is not None

    assert (
        stored.recorded_at.utcoffset()
        is not None
    )


def test_ordinary_document_requires_no_snapshot(
    db_session,
    document_version,
):

    version = db_session.get(
        DocumentVersion,
        document_version,
    )

    snapshot = db_session.get(
        URLSourceSnapshot,
        document_version,
    )

    assert version is not None

    assert snapshot is None


def test_duplicate_snapshot_rejected(
    db_session,
    document_version,
):

    first = make_snapshot(
        document_version
    )

    db_session.add(first)
    db_session.flush()

    db_session.expunge(first)

    second = make_snapshot(
        document_version,
        final_url=(
            "https://example.com/another-notice"
        ),
    )

    db_session.add(second)

    with pytest.raises(DBAPIError) as error:

        db_session.flush()

    assert (
        error.value.orig.args[0]["C"]
        == "23505"
    )


def test_orphan_snapshot_rejected(
    db_session,
):

    snapshot = make_snapshot(
        uuid4()
    )

    db_session.add(snapshot)

    with pytest.raises(DBAPIError) as error:

        db_session.flush()

    assert (
        error.value.orig.args[0]["C"]
        == "23503"
    )


def test_referenced_version_deletion_restricted(
    db_session,
    document_version,
):

    snapshot = make_snapshot(
        document_version
    )

    db_session.add(snapshot)
    db_session.flush()

    version = db_session.get(
        DocumentVersion,
        document_version,
    )

    db_session.delete(version)

    with pytest.raises(DBAPIError) as error:

        db_session.flush()

    assert (
        error.value.orig.args[0]["C"]
        == "23001"
    )


@pytest.mark.parametrize(
    "overrides,expected_sqlstate",
    [
        (
            {"requested_url": ""},
            "23514",
        ),
        (
            {"final_url": ""},
            "23514",
        ),
        (
            {
                "requested_url":
                "http://example.com/notice"
            },
            "23514",
        ),
        (
            {
                "final_url":
                "http://example.com/notice"
            },
            "23514",
        ),
        (
            {"media_type": "image/png"},
            "23514",
        ),
        (
            {
                "media_type": "application/pdf",
                "page_count": None,
            },
            "23514",
        ),
        (
            {
                "media_type": "application/pdf",
                "page_count": 0,
            },
            "23514",
        ),
        (
            {
                "media_type": "application/pdf",
                "page_count": 101,
            },
            "23514",
        ),
        (
            {
                "media_type": "text/html",
                "page_count": 1,
            },
            "23514",
        ),
        (
            {
                "requested_url":
                "https://example.com/" + "a" * 4096
            },
            "22001",
        ),
        (
            {
                "final_url":
                "https://example.com/" + "a" * 4096
            },
            "22001",
        ),
    ],
)
def test_invalid_snapshot_metadata_rejected(
    db_session,
    document_version,
    overrides,
    expected_sqlstate,
):

    snapshot = make_snapshot(
        document_version,
        **overrides,
    )

    db_session.add(snapshot)

    with pytest.raises(DBAPIError) as error:

        db_session.flush()

    assert (
        error.value.orig.args[0]["C"]
        == expected_sqlstate
    )
