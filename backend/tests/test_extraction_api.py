import json
import os
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.app.api.extractions import (
    ProviderCallError,
    ProviderConfig,
    get_extraction_provider,
)
from backend.app.database import get_session_factory
from backend.app.main import app
from backend.app.models import (
    Document,
    DocumentVersion,
    EventExtraction,
)
from backend.app.services.document_service import (
    create_document,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


SOURCE = (
    "Your technical interview is scheduled for "
    "December 22, 2026 at 2:00 PM IST."
)


def candidate_payload(**overrides):
    payload = {
        "state": "candidate",
        "title": "technical interview",
        "date_text": "December 22, 2026",
        "time_text": "2:00 PM",
        "timezone_text": "IST",
        "evidence": SOURCE,
    }

    payload.update(overrides)

    return payload


@pytest.fixture
def api_context(monkeypatch):
    factory = get_session_factory()

    with factory.begin() as session:
        document = create_document(
            session,
            "extraction_api_test.txt",
            SOURCE,
        )

    provider = Mock(
        return_value=json.dumps(candidate_payload())
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        get_extraction_provider,
        lambda: ProviderConfig(
            generate=provider,
            provider_name="gemini",
            model_name="test-model",
        ),
    )

    try:
        with TestClient(app) as client:
            yield client, document, provider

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


def extraction_path(document):
    return (
        f"/document-versions/"
        f"{document.version_id}/extractions"
    )


def test_create_extraction_endpoint(api_context):
    client, document, provider = api_context

    response = client.post(
        extraction_path(document)
    )

    assert response.status_code == 201

    result = response.json()

    assert result["document_version_id"] == str(
        document.version_id
    )

    assert result["source_sha256"] == (
        document.content_sha256
    )

    assert result["model_name"] == "test-model"

    assert result["result"]["status"] == (
        "evidence_matched"
    )

    provider.assert_called_once_with(SOURCE)

    stored = client.get(
        f"/extractions/{result['id']}"
    )

    assert stored.status_code == 200
    assert stored.json() == result


def test_retrieve_extraction_history(api_context):
    client, document, _ = api_context

    path = extraction_path(document)

    first = client.post(path)
    second = client.post(path)

    assert first.status_code == 201
    assert second.status_code == 201

    response = client.get(path)

    assert response.status_code == 200

    records = response.json()

    assert len(records) == 2

    assert {
        record["id"] for record in records
    } == {
        first.json()["id"],
        second.json()["id"],
    }


def test_unknown_extraction_rejected(api_context):
    client, _, provider = api_context

    response = client.get(
        f"/extractions/{uuid4()}"
    )

    assert response.status_code == 404
    provider.assert_not_called()


def test_unknown_version_rejected(api_context):
    client, _, provider = api_context

    response = client.post(
        f"/document-versions/{uuid4()}/extractions"
    )

    assert response.status_code == 404
    provider.assert_not_called()


def test_unknown_version_history_rejected(api_context):
    client, _, provider = api_context

    response = client.get(
        f"/document-versions/{uuid4()}/extractions"
    )

    assert response.status_code == 404
    provider.assert_not_called()


def test_invalid_evidence_not_stored(api_context):
    client, document, provider = api_context

    provider.return_value = json.dumps(
        candidate_payload(
            date_text="December 30, 2026"
        )
    )

    path = extraction_path(document)

    response = client.post(path)

    assert response.status_code == 422

    history = client.get(path)

    assert history.status_code == 200
    assert history.json() == []


def test_provider_failure_not_stored(api_context):
    client, document, provider = api_context

    provider.side_effect = ProviderCallError(
        "Simulated provider failure"
    )

    path = extraction_path(document)

    response = client.post(path)

    assert response.status_code == 502

    history = client.get(path)

    assert history.status_code == 200
    assert history.json() == []


def test_missing_provider_configuration(
    api_context,
    monkeypatch,
):
    client, document, provider = api_context

    monkeypatch.delitem(
        app.dependency_overrides,
        get_extraction_provider,
    )

    monkeypatch.delenv(
        "GEMINI_API_KEY",
        raising=False,
    )

    monkeypatch.delenv(
        "GEMINI_MODEL",
        raising=False,
    )

    path = extraction_path(document)

    response = client.post(path)

    assert response.status_code == 503

    history = client.get(path)

    assert history.status_code == 200
    assert history.json() == []

    provider.assert_not_called()
