import os
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from backend.app.database import get_session_factory
from backend.app.main import app
from backend.app.models import Document, DocumentVersion
from backend.app.services import pdf_service
from backend.tests.test_pdf_service import build_pdf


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


def submit_pdf(api_client):
    client, document_ids = api_client

    pdf_bytes = build_pdf([
        "Interview on December 20",
    ])

    response = client.post(
        "/documents/pdf",
        files={
            "file": (
                "interview.pdf",
                pdf_bytes,
                "application/pdf",
            )
        },
    )

    assert response.status_code == 201

    result = response.json()

    document_ids.append(
        UUID(result["document_id"])
    )

    return result


def test_upload_pdf_document(api_client):
    client, _ = api_client

    result = submit_pdf(api_client)

    assert result["status"] == "created"
    assert result["version_number"] == 1

    document_id = result["document_id"]

    response = client.get(
        f"/documents/{document_id}/versions/latest"
    )

    assert response.status_code == 200

    assert response.json()["content"] == (
        "Interview on December 20"
    )


def test_upload_modified_pdf_version(api_client):
    client, _ = api_client

    original = submit_pdf(api_client)

    pdf_bytes = build_pdf([
        "Interview on December 22",
    ])

    response = client.post(
        f"/documents/{original['document_id']}/versions/pdf",
        files={
            "file": (
                "updated_interview.pdf",
                pdf_bytes,
                "application/pdf",
            )
        },
    )

    assert response.status_code == 201

    result = response.json()

    assert result["status"] == "updated"
    assert result["version_number"] == 2

    assert result["content_sha256"] != (
        original["content_sha256"]
    )


def test_duplicate_pdf_revision(api_client):
    client, _ = api_client

    original = submit_pdf(api_client)

    pdf_bytes = build_pdf([
        "Interview on December 20",
    ])

    response = client.post(
        f"/documents/{original['document_id']}/versions/pdf",
        files={
            "file": (
                "same_interview.pdf",
                pdf_bytes,
                "application/pdf",
            )
        },
    )

    assert response.status_code == 200

    result = response.json()

    assert result["status"] == "unchanged"
    assert result["version_number"] == 1
    assert result["version_id"] == original["version_id"]


def test_invalid_pdf_upload(api_client):
    client, _ = api_client

    response = client.post(
        "/documents/pdf",
        files={
            "file": (
                "invalid.pdf",
                b"This is not a PDF",
                "application/pdf",
            )
        },
    )

    assert response.status_code == 422

    assert "Invalid PDF file signature" in (
        response.json()["detail"]
    )


def test_blank_pdf_upload(api_client):
    client, _ = api_client

    response = client.post(
        "/documents/pdf",
        files={
            "file": (
                "blank.pdf",
                build_pdf([""]),
                "application/pdf",
            )
        },
    )

    assert response.status_code == 422

    assert "No extractable text" in (
        response.json()["detail"]
    )


def test_oversized_pdf_upload(
    api_client,
    monkeypatch,
):
    client, _ = api_client

    monkeypatch.setattr(
        pdf_service,
        "MAX_PDF_BYTES",
        10,
    )

    response = client.post(
        "/documents/pdf",
        files={
            "file": (
                "interview.pdf",
                build_pdf(["Interview invitation"]),
                "application/pdf",
            )
        },
    )

    assert response.status_code == 413


def test_pdf_revision_unknown_document(api_client):
    client, _ = api_client

    document_id = uuid4()

    response = client.post(
        f"/documents/{document_id}/versions/pdf",
        files={
            "file": (
                "interview.pdf",
                build_pdf(["Interview invitation"]),
                "application/pdf",
            )
        },
    )

    assert response.status_code == 404


def test_missing_pdf_upload(api_client):
    client, _ = api_client

    response = client.post(
        "/documents/pdf",
    )

    assert response.status_code == 422
