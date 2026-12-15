import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from backend.app.database import get_session_factory
from backend.app.models import (
    ActionProposal,
    Document,
    DocumentVersion,
    EventExtraction,
)
from backend.app.services.document_service import (
    add_document_version,
    create_document,
)
from backend.app.services.extraction_persistence import (
    persist_event_extraction,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    ExtractionNotFoundError,
    StaleSourceVersionError,
    calculate_proposal_hash,
    persist_action_proposal,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


REFERENCE_NOW = datetime(
    2026, 12, 15, 12, 0,
    tzinfo=timezone.utc,
)


SOURCE = (
    "Your technical interview is scheduled for "
    "December 22, 2026 at 2:00 PM Asia/Kolkata."
)


def make_provider():

    payload = {
        "state": "candidate",
        "title": "technical interview",
        "date_text": "December 22, 2026",
        "time_text": "2:00 PM",
        "timezone_text": "Asia/Kolkata",
        "evidence": SOURCE,
    }

    return Mock(
        return_value=json.dumps(payload)
    )


@pytest.fixture
def action_context():

    factory = get_session_factory()

    with factory.begin() as session:
        document = create_document(
            session,
            "action_persistence_test.txt",
            SOURCE,
        )

    try:
        extraction_id = persist_event_extraction(
            factory=factory,
            document_version_id=document.version_id,
            provider=make_provider(),
            provider_name="gemini",
            model_name="test-model",
        )

        yield document, extraction_id

    finally:
        with factory.begin() as session:

            version_ids = select(
                DocumentVersion.id
            ).where(
                DocumentVersion.document_id
                == document.document_id
            )

            extraction_ids = select(
                EventExtraction.id
            ).where(
                EventExtraction.document_version_id.in_(
                    version_ids
                )
            )

            session.execute(
                delete(ActionProposal).where(
                    ActionProposal.extraction_id.in_(
                        extraction_ids
                    )
                )
            )

            session.execute(
                delete(EventExtraction).where(
                    EventExtraction.document_version_id.in_(
                        version_ids
                    )
                )
            )

            session.execute(
                delete(DocumentVersion).where(
                    DocumentVersion.document_id
                    == document.document_id
                )
            )

            session.execute(
                delete(Document).where(
                    Document.id == document.document_id
                )
            )


def save_proposal(
    extraction_id,
    duration_minutes=None,
):

    return persist_action_proposal(
        factory=get_session_factory(),
        extraction_id=extraction_id,
        now=REFERENCE_NOW,
        duration_minutes=duration_minutes,
    )


def get_proposals(extraction_id):

    factory = get_session_factory()

    with factory() as session:
        return session.scalars(
            select(ActionProposal).where(
                ActionProposal.extraction_id
                == extraction_id
            )
        ).all()


def test_action_proposal_persisted(action_context):

    document, extraction_id = action_context

    result = save_proposal(extraction_id)

    assert result.created is True

    records = get_proposals(extraction_id)

    assert len(records) == 1

    record = records[0]

    assert record.id == result.proposal_id

    assert record.extraction_id == extraction_id

    assert record.status == "pending_approval"

    assert record.payload["requires_approval"] is True

    assert record.payload["duration_minutes"] == 30

    assert record.payload["utc_start"] == (
        "2026-12-22T08:30:00+00:00"
    )

    factory = get_session_factory()

    with factory() as session:
        extraction = session.get(
            EventExtraction,
            extraction_id,
        )

        expected_hash = calculate_proposal_hash(
            extraction_id=extraction_id,
            document_version_id=document.version_id,
            source_sha256=document.content_sha256,
            extraction_result=extraction.result,
            payload=record.payload,
        )

    assert result.proposal_sha256 == expected_hash

    assert record.proposal_sha256 == expected_hash


def test_identical_proposal_returns_existing(
    action_context,
):

    _, extraction_id = action_context

    first = save_proposal(extraction_id)
    second = save_proposal(extraction_id)

    assert first.created is True
    assert second.created is False

    assert first.proposal_id == second.proposal_id

    assert (
        first.proposal_sha256
        == second.proposal_sha256
    )

    assert len(get_proposals(extraction_id)) == 1


def test_different_duration_creates_new_proposal(
    action_context,
):

    _, extraction_id = action_context

    first = save_proposal(extraction_id)

    second = save_proposal(
        extraction_id,
        duration_minutes=60,
    )

    assert first.proposal_id != second.proposal_id

    assert (
        first.proposal_sha256
        != second.proposal_sha256
    )

    assert len(get_proposals(extraction_id)) == 2


def test_unknown_extraction_rejected():

    with pytest.raises(ExtractionNotFoundError):
        save_proposal(uuid4())


def test_stale_source_version_rejected(
    action_context,
):

    document, extraction_id = action_context

    factory = get_session_factory()

    with factory.begin() as session:
        add_document_version(
            session,
            document.document_id,
            "Interview rescheduled to December 24, 2026.",
        )

    with pytest.raises(
        StaleSourceVersionError,
        match="outdated document version",
    ):
        save_proposal(extraction_id)

    assert get_proposals(extraction_id) == []


def test_existing_proposal_cannot_bypass_freshness(
    action_context,
):

    document, extraction_id = action_context

    first = save_proposal(extraction_id)

    factory = get_session_factory()

    with factory.begin() as session:
        add_document_version(
            session,
            document.document_id,
            "Interview date has changed.",
        )

    with pytest.raises(StaleSourceVersionError):
        save_proposal(extraction_id)

    records = get_proposals(extraction_id)

    assert len(records) == 1
    assert records[0].id == first.proposal_id


def test_source_hash_mismatch_rejected(
    action_context,
):

    document, extraction_id = action_context

    factory = get_session_factory()

    with factory.begin() as session:
        version = session.get(
            DocumentVersion,
            document.version_id,
        )

        version.content_sha256 = "0" * 64

    with pytest.raises(
        ActionIntegrityError,
        match="hash mismatch",
    ):
        save_proposal(extraction_id)

    assert get_proposals(extraction_id) == []


def test_modified_extraction_evidence_rejected(
    action_context,
):

    _, extraction_id = action_context

    factory = get_session_factory()

    with factory.begin() as session:
        extraction = session.get(
            EventExtraction,
            extraction_id,
        )

        result = dict(extraction.result)

        candidate = dict(result["candidate"])

        candidate["date_text"] = (
            "December 30, 2026"
        )

        result["candidate"] = candidate

        extraction.result = result

    with pytest.raises(
        ActionIntegrityError,
        match="evidence validation",
    ):
        save_proposal(extraction_id)

    assert get_proposals(extraction_id) == []


def test_modified_extraction_metadata_rejected(
    action_context,
):

    _, extraction_id = action_context

    factory = get_session_factory()

    with factory.begin() as session:
        extraction = session.get(
            EventExtraction,
            extraction_id,
        )

        extraction.result = {
            **extraction.result,
            "evidence_start": 999,
        }

    with pytest.raises(
        ActionIntegrityError,
        match="metadata is inconsistent",
    ):
        save_proposal(extraction_id)

    assert get_proposals(extraction_id) == []


def test_concurrent_identical_proposals(
    action_context,
):

    _, extraction_id = action_context

    barrier = Barrier(2)

    def worker():
        barrier.wait(timeout=10)

        return save_proposal(extraction_id)

    with ThreadPoolExecutor(
        max_workers=2
    ) as executor:

        first_future = executor.submit(worker)
        second_future = executor.submit(worker)

        first = first_future.result(timeout=30)
        second = second_future.result(timeout=30)

    assert first.proposal_id == second.proposal_id

    assert (
        first.proposal_sha256
        == second.proposal_sha256
    )

    assert sorted(
        [first.created, second.created]
    ) == [False, True]

    assert len(get_proposals(extraction_id)) == 1
