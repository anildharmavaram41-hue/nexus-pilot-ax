import os
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from backend.app.database import get_session_factory
from backend.app.main import app
from backend.app.models import Document, DocumentVersion


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


@pytest.fixture
def api_client():
    document_ids = []

    try:
        with TestClient(app) as client:
            yield client, document_ids

    finally:
        if document_ids:
            factory = get_session_factory()

            with factory.begin() as session:
                session.execute(
                    delete(DocumentVersion).where(
                        DocumentVersion.document_id.in_(
                            document_ids
                        )
                    )
                )

                session.execute(
                    delete(Document).where(
                        Document.id.in_(document_ids)
                    )
                )


def submit_document(api_client):
    client, document_ids = api_client

    response = client.post(
        "/documents",
        json={
            "source_name": "interview.txt",
            "content": "Interview on December 20",
        },
    )

    assert response.status_code == 201

    result = response.json()

    document_ids.append(
        UUID(result["document_id"])
    )

    return result


def test_create_document_endpoint(api_client):
    result = submit_document(api_client)

    assert result["status"] == "created"
    assert result["version_number"] == 1
    assert len(result["content_sha256"]) == 64

    UUID(result["version_id"])


def test_identical_revision_endpoint(api_client):
    client, _ = api_client
    original = submit_document(api_client)

    response = client.post(
        f"/documents/{original['document_id']}/versions",
        json={
            "content": "Interview on December 20",
        },
    )

    assert response.status_code == 200

    result = response.json()

    assert result["status"] == "unchanged"
    assert result["version_number"] == 1
    assert result["version_id"] == original["version_id"]


def test_modified_revision_endpoint(api_client):
    client, _ = api_client
    original = submit_document(api_client)

    response = client.post(
        f"/documents/{original['document_id']}/versions",
        json={
            "content": "Interview on December 22",
        },
    )

    assert response.status_code == 201

    result = response.json()

    assert result["status"] == "updated"
    assert result["version_number"] == 2
    assert result["version_id"] != original["version_id"]


def test_retrieve_document_endpoint(api_client):
    client, _ = api_client
    original = submit_document(api_client)

    response = client.get(
        f"/documents/{original['document_id']}"
    )

    assert response.status_code == 200

    result = response.json()

    assert result["id"] == original["document_id"]
    assert result["source_name"] == "interview.txt"
    assert result["created_at"] is not None


def test_retrieve_version_history_endpoint(api_client):
    client, _ = api_client
    original = submit_document(api_client)

    document_id = original["document_id"]

    update = client.post(
        f"/documents/{document_id}/versions",
        json={
            "content": "Interview on December 22",
        },
    )

    assert update.status_code == 201

    response = client.get(
        f"/documents/{document_id}/versions"
    )

    assert response.status_code == 200

    versions = response.json()

    assert len(versions) == 2

    assert [
        version["version_number"]
        for version in versions
    ] == [1, 2]

    assert versions[0]["id"] == original["version_id"]
    assert versions[1]["id"] == update.json()["version_id"]

    assert "content" not in versions[0]


def test_retrieve_latest_version_endpoint(api_client):
    client, _ = api_client
    original = submit_document(api_client)

    document_id = original["document_id"]

    update = client.post(
        f"/documents/{document_id}/versions",
        json={
            "content": "Interview on December 24",
        },
    )

    assert update.status_code == 201

    response = client.get(
        f"/documents/{document_id}/versions/latest"
    )

    assert response.status_code == 200

    result = response.json()

    assert result["version_number"] == 2
    assert result["content"] == "Interview on December 24"


def test_unknown_document_endpoints(api_client):
    client, _ = api_client
    document_id = uuid4()

    paths = [
        f"/documents/{document_id}",
        f"/documents/{document_id}/versions",
        f"/documents/{document_id}/versions/latest",
    ]

    for path in paths:
        assert client.get(path).status_code == 404

    response = client.post(
        f"/documents/{document_id}/versions",
        json={
            "content": "Updated content",
        },
    )

    assert response.status_code == 404


def test_invalid_document_requests(api_client):
    client, _ = api_client

    invalid_payloads = [
        {
            "source_name": "empty.txt",
            "content": "",
        },
        {
            "source_name": "empty.txt",
            "content": "   ",
        },
        {
            "source_name": "",
            "content": "Valid content",
        },
        {
            "source_name": "a" * 256,
            "content": "Valid content",
        },
    ]

    for payload in invalid_payloads:
        response = client.post(
            "/documents",
            json=payload,
        )

        assert response.status_code == 422

    response = client.get(
        "/documents/invalid-uuid"
    )

    assert response.status_code == 422
