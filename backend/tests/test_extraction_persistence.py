import json
import os
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from backend.app.database import get_session_factory
from backend.app.models import (
    Document,
    DocumentVersion,
    EventExtraction,
)
from backend.app.services.document_service import (
    add_document_version,
    calculate_content_hash,
    create_document,
)
from backend.app.services.extraction_persistence import (
    PIPELINE_VERSION,
    SourceIntegrityError,
    SourceVersionNotFoundError,
    persist_event_extraction,
)
from backend.app.services.extraction_service import (
    EvidenceValidationError,
    ExtractionError,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


SOURCE = (
    "Your technical interview is scheduled for "
    "December 22, 2026 at 2:00 PM IST."
)


def make_provider(**overrides):
    payload = {
        "state": "candidate",
        "title": "technical interview",
        "date_text": "December 22, 2026",
        "time_text": "2:00 PM",
        "timezone_text": "IST",
        "evidence": SOURCE,
    }

    payload.update(overrides)

    return Mock(return_value=json.dumps(payload))


@pytest.fixture
def source_document():
    factory = get_session_factory()

    with factory.begin() as session:
        document = create_document(
            session,
            "extraction_test.txt",
            SOURCE,
        )

    try:
        yield document

    finally:
        with factory.begin() as session:
            version_ids = select(
                DocumentVersion.id
            ).where(
                DocumentVersion.document_id
                == document.document_id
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


def save_extraction(
    version_id,
    provider,
    model_name="test-model",
):
    return persist_event_extraction(
        factory=get_session_factory(),
        document_version_id=version_id,
        provider=provider,
        provider_name="gemini",
        model_name=model_name,
    )


def get_extractions(version_id):
    factory = get_session_factory()

    with factory() as session:
        return session.scalars(
            select(EventExtraction).where(
                EventExtraction.document_version_id
                == version_id
            )
        ).all()


def test_extraction_persisted(source_document):
    provider = make_provider()

    extraction_id = save_extraction(
        source_document.version_id,
        provider,
    )

    records = get_extractions(
        source_document.version_id
    )

    assert len(records) == 1

    record = records[0]

    assert record.id == extraction_id
    assert record.document_version_id == (
        source_document.version_id
    )
    assert record.source_sha256 == (
        source_document.content_sha256
    )
    assert record.provider == "gemini"
    assert record.model_name == "test-model"
    assert record.pipeline_version == PIPELINE_VERSION
    assert record.result["status"] == "evidence_matched"
    assert record.result["candidate"]["date_text"] == (
        "December 22, 2026"
    )

    provider.assert_called_once_with(SOURCE)


def test_multiple_model_extractions(source_document):
    first_id = save_extraction(
        source_document.version_id,
        make_provider(),
        model_name="model-a",
    )

    second_id = save_extraction(
        source_document.version_id,
        make_provider(),
        model_name="model-b",
    )

    records = get_extractions(
        source_document.version_id
    )

    assert first_id != second_id
    assert len(records) == 2

    assert {
        record.model_name for record in records
    } == {"model-a", "model-b"}


def test_extraction_bound_to_original_version(
    source_document,
):
    factory = get_session_factory()

    with factory.begin() as session:
        updated = add_document_version(
            session,
            source_document.document_id,
            "Interview rescheduled to December 24",
        )

    provider = make_provider()

    save_extraction(
        source_document.version_id,
        provider,
    )

    provider.assert_called_once_with(SOURCE)

    original_records = get_extractions(
        source_document.version_id
    )

    latest_records = get_extractions(
        updated.version_id
    )

    assert len(original_records) == 1
    assert latest_records == []

    assert original_records[0].result[
        "candidate"
    ]["date_text"] == "December 22, 2026"


def test_unknown_source_version_rejected():
    provider = make_provider()

    with pytest.raises(SourceVersionNotFoundError):
        save_extraction(uuid4(), provider)

    provider.assert_not_called()


def test_invalid_evidence_not_persisted(
    source_document,
):
    provider = make_provider(
        date_text="December 30, 2026"
    )

    with pytest.raises(EvidenceValidationError):
        save_extraction(
            source_document.version_id,
            provider,
        )

    assert get_extractions(
        source_document.version_id
    ) == []


def test_source_hash_mismatch_rejected(
    source_document,
):
    factory = get_session_factory()

    with factory.begin() as session:
        version = session.get(
            DocumentVersion,
            source_document.version_id,
        )

        version.content_sha256 = "0" * 64

    provider = make_provider()

    with pytest.raises(
        SourceIntegrityError,
        match="does not match its hash",
    ):
        save_extraction(
            source_document.version_id,
            provider,
        )

    provider.assert_not_called()

    assert get_extractions(
        source_document.version_id
    ) == []


def test_source_changed_during_inference(
    source_document,
):
    factory = get_session_factory()

    def modify_source(content):
        with factory.begin() as session:
            version = session.get(
                DocumentVersion,
                source_document.version_id,
            )

            version.content = "Modified source content"

            version.content_sha256 = (
                calculate_content_hash(version.content)
            )

        return make_provider()(content)

    with pytest.raises(
        SourceIntegrityError,
        match="changed during extraction",
    ):
        save_extraction(
            source_document.version_id,
            modify_source,
        )

    assert get_extractions(
        source_document.version_id
    ) == []


def test_no_event_result_persisted(source_document):
    provider = make_provider(
        state="no_event",
        title=None,
        date_text=None,
        time_text=None,
        timezone_text=None,
        evidence=None,
    )

    save_extraction(
        source_document.version_id,
        provider,
    )

    records = get_extractions(
        source_document.version_id
    )

    assert len(records) == 1
    assert records[0].result["status"] == "no_event"


def test_provider_failure_not_persisted(
    source_document,
):
    provider = Mock(
        side_effect=ExtractionError(
            "Simulated provider failure"
        )
    )

    with pytest.raises(
        ExtractionError,
        match="Simulated provider failure",
    ):
        save_extraction(
            source_document.version_id,
            provider,
        )

    assert get_extractions(
        source_document.version_id
    ) == []
