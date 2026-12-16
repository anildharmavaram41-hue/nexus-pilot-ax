import os

from dataclasses import replace
from uuid import uuid4

import pytest

from sqlalchemy import select

from backend.app.database import get_session_factory

from backend.app.models import (
    ActionProposal,
    Document,
    DocumentVersion,
    EventExtraction,
    URLSourceSnapshot,
)

from backend.app.services.document_service import (
    DocumentNotFoundError,
    InvalidDocumentError,
    add_document_version,
    calculate_content_hash,
    create_document,
)

from backend.app.services.url_content import (
    URLContentResult,
)

from backend.app.services import (
    url_persistence as persistence,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


SOURCE = URLContentResult(
    requested_url=(
        "https://example.com/notice"
    ),
    final_url=(
        "https://example.com/current-notice"
    ),
    media_type="text/html",
    content=(
        "Technical interview on December 22"
    ),
)


@pytest.fixture
def db_session():

    with get_session_factory()() as session:

        try:

            yield session

        finally:

            session.rollback()


def create_source(
    session,
    source=SOURCE,
):

    return persistence.create_url_document(
        session,
        source,
    )


def refresh(
    session,
    original,
    source=SOURCE,
):

    return persistence.refresh_url_document(
        session,
        original.document_id,
        source,
        expected_version_id=original.version_id,
    )


def get_versions(
    session,
    document_id,
):

    return session.scalars(
        select(DocumentVersion)
        .where(
            DocumentVersion.document_id
            == document_id
        )
        .order_by(
            DocumentVersion.version_number
        )
    ).all()


def test_create_url_document(db_session):

    result = create_source(db_session)

    document = db_session.get(
        Document,
        result.document_id,
    )

    version = db_session.get(
        DocumentVersion,
        result.version_id,
    )

    snapshot = db_session.get(
        URLSourceSnapshot,
        result.version_id,
    )

    assert result.status == "created"
    assert result.version_number == 1

    assert document.source_name == (
        "example.com"
    )

    assert version.content == SOURCE.content

    assert version.content_sha256 == (
        calculate_content_hash(
            SOURCE.content
        )
    )

    assert snapshot.requested_url == (
        SOURCE.requested_url
    )

    assert snapshot.final_url == (
        SOURCE.final_url
    )

    assert snapshot.media_type == (
        SOURCE.media_type
    )


def test_unchanged_refresh_is_idempotent(
    db_session,
):

    original = create_source(db_session)

    result = refresh(
        db_session,
        original,
    )

    assert result.status == "unchanged"

    assert result.version_id == (
        original.version_id
    )

    assert len(
        get_versions(
            db_session,
            original.document_id,
        )
    ) == 1


def test_modified_content_creates_version(
    db_session,
):

    original = create_source(db_session)

    revised_source = replace(
        SOURCE,
        content=(
            "Technical interview on December 24"
        ),
    )

    result = refresh(
        db_session,
        original,
        revised_source,
    )

    assert result.status == "updated"
    assert result.version_number == 2

    assert result.document_id == (
        original.document_id
    )

    assert result.content_sha256 != (
        original.content_sha256
    )

    versions = get_versions(
        db_session,
        original.document_id,
    )

    assert len(versions) == 2

    assert versions[0].content == (
        SOURCE.content
    )

    assert versions[1].content == (
        revised_source.content
    )

    for version in versions:

        assert db_session.get(
            URLSourceSnapshot,
            version.id,
        ) is not None


@pytest.mark.parametrize(
    "initial,revised",
    [
        (
            SOURCE,
            replace(
                SOURCE,
                final_url=(
                    "https://example.com/new-notice"
                ),
            ),
        ),
        (
            SOURCE,
            replace(
                SOURCE,
                media_type="text/plain",
            ),
        ),
        (
            replace(
                SOURCE,
                media_type="application/pdf",
                page_count=1,
            ),
            replace(
                SOURCE,
                media_type="application/pdf",
                page_count=2,
            ),
        ),
    ],
)
def test_metadata_change_creates_version(
    db_session,
    initial,
    revised,
):

    original = create_source(
        db_session,
        initial,
    )

    result = refresh(
        db_session,
        original,
        revised,
    )

    assert result.status == "updated"
    assert result.version_number == 2

    assert result.content_sha256 == (
        original.content_sha256
    )

    old_snapshot = db_session.get(
        URLSourceSnapshot,
        original.version_id,
    )

    new_snapshot = db_session.get(
        URLSourceSnapshot,
        result.version_id,
    )

    assert (
        old_snapshot.final_url,
        old_snapshot.media_type,
        old_snapshot.page_count,
    ) == (
        initial.final_url,
        initial.media_type,
        initial.page_count,
    )

    assert (
        new_snapshot.final_url,
        new_snapshot.media_type,
        new_snapshot.page_count,
    ) == (
        revised.final_url,
        revised.media_type,
        revised.page_count,
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"requested_url": "http://example.com"},
        {"final_url": "https://127.0.0.1"},
        {"requested_url": "https://Example.COM/notice"},
        {"media_type": "image/png"},
        {
            "media_type": "application/pdf",
            "page_count": True,
        },
        {
            "media_type": "text/html",
            "page_count": 1,
        },
        {"content": "   "},
    ],
)
def test_invalid_source_rejected(
    db_session,
    overrides,
):

    source = replace(
        SOURCE,
        **overrides,
    )

    with pytest.raises(
        persistence.URLPersistenceError
    ):

        create_source(
            db_session,
            source,
        )


def test_original_source_identity_required(
    db_session,
):

    original = create_source(db_session)

    changed = replace(
        SOURCE,
        requested_url=(
            "https://example.org/notice"
        ),
    )

    with pytest.raises(
        persistence.URLSourceConflictError,
        match="original source URL",
    ):

        refresh(
            db_session,
            original,
            changed,
        )


def test_stale_refresh_rejected(
    db_session,
):

    original = create_source(db_session)

    updated = refresh(
        db_session,
        original,
        replace(
            SOURCE,
            content="Updated interview notice",
        ),
    )

    assert updated.version_number == 2

    with pytest.raises(
        persistence.StaleURLRefreshError
    ):

        refresh(
            db_session,
            original,
            replace(
                SOURCE,
                content="Delayed old information",
            ),
        )

    versions = get_versions(
        db_session,
        original.document_id,
    )

    assert len(versions) == 2

    assert versions[-1].content == (
        "Updated interview notice"
    )


def test_ordinary_revision_cannot_bypass_provenance(
    db_session,
):

    original = create_source(db_session)

    with pytest.raises(
        InvalidDocumentError,
        match="URL-backed documents",
    ):

        add_document_version(
            db_session,
            original.document_id,
            "Unverified replacement content",
        )


def test_ordinary_document_cannot_use_url_refresh(
    db_session,
):

    original = create_document(
        db_session,
        "notice.txt",
        SOURCE.content,
    )

    with pytest.raises(
        persistence.URLSourceConflictError,
        match="does not have URL source provenance",
    ):

        refresh(
            db_session,
            original,
        )


def test_unknown_document_rejected(
    db_session,
):

    with pytest.raises(
        DocumentNotFoundError
    ):

        persistence.refresh_url_document(
            db_session,
            uuid4(),
            SOURCE,
            expected_version_id=uuid4(),
        )


def test_inconsistent_content_hash_rejected(
    db_session,
):

    original = create_source(db_session)

    version = db_session.get(
        DocumentVersion,
        original.version_id,
    )

    version.content_sha256 = "0" * 64

    db_session.flush()

    with pytest.raises(
        persistence.URLSourceConflictError,
        match="hash is inconsistent",
    ):

        refresh(
            db_session,
            original,
        )


def create_pending_proposal(
    session,
    original,
):

    extraction = EventExtraction(
        document_version_id=original.version_id,
        source_sha256=original.content_sha256,
        provider="test-provider",
        model_name="test-model",
        pipeline_version="1.0.0",
        result={},
    )

    session.add(extraction)
    session.flush()

    proposal = ActionProposal(
        extraction_id=extraction.id,
        proposal_sha256="a" * 64,
        payload={},
        status="pending_approval",
    )

    session.add(proposal)
    session.flush()

    return proposal


def test_unchanged_refresh_preserves_proposal(
    db_session,
):

    original = create_source(db_session)

    proposal = create_pending_proposal(
        db_session,
        original,
    )

    result = refresh(
        db_session,
        original,
    )

    assert result.status == "unchanged"

    assert proposal.status == (
        "pending_approval"
    )


def test_changed_refresh_supersedes_proposal(
    db_session,
):

    original = create_source(db_session)

    proposal = create_pending_proposal(
        db_session,
        original,
    )

    result = refresh(
        db_session,
        original,
        replace(
            SOURCE,
            content="Revised interview notice",
        ),
    )

    assert result.status == "updated"

    assert proposal.status == (
        "superseded"
    )


def test_snapshot_failure_rolls_back_creation(
    db_session,
    monkeypatch,
):

    created_ids = []

    def fail(
        session,
        version_id,
        source,
    ):

        version = session.get(
            DocumentVersion,
            version_id,
        )

        created_ids.append(
            (
                version.document_id,
                version_id,
            )
        )

        raise RuntimeError(
            "Simulated snapshot failure"
        )

    monkeypatch.setattr(
        persistence,
        "store_snapshot",
        fail,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated snapshot failure",
    ):

        with db_session.begin_nested():

            create_source(db_session)

    document_id, version_id = (
        created_ids[0]
    )

    assert db_session.get(
        Document,
        document_id,
    ) is None

    assert db_session.get(
        DocumentVersion,
        version_id,
    ) is None


def test_snapshot_failure_rolls_back_refresh(
    db_session,
    monkeypatch,
):

    original = create_source(db_session)

    proposal = create_pending_proposal(
        db_session,
        original,
    )

    def fail(
        session,
        version_id,
        source,
    ):

        record = session.get(
            ActionProposal,
            proposal.id,
        )

        assert record.status == (
            "superseded"
        )

        raise RuntimeError(
            "Simulated snapshot failure"
        )

    monkeypatch.setattr(
        persistence,
        "store_snapshot",
        fail,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated snapshot failure",
    ):

        with db_session.begin_nested():

            refresh(
                db_session,
                original,
                replace(
                    SOURCE,
                    content="Revised interview notice",
                ),
            )

    db_session.refresh(proposal)

    assert proposal.status == (
        "pending_approval"
    )

    versions = get_versions(
        db_session,
        original.document_id,
    )

    assert len(versions) == 1

    assert versions[0].id == (
        original.version_id
    )

    assert db_session.get(
        URLSourceSnapshot,
        original.version_id,
    ) is not None
