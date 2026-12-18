import os

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.app.api import url_documents as api

from backend.app.database import (
    get_session_factory,
)

from backend.app.main import app

from backend.app.models import (
    Document,
    DocumentVersion,
    URLSourceSnapshot,
)

from backend.app.services.url_fetch import (
    DownloadLimitError,
    FetchedURL,
    RemoteFetchError,
    UnsafeURLError,
    UnsupportedContentError,
)

from backend.tests.test_pdf_service import (
    build_pdf,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


SOURCE_URL = "https://example.com/notice"

ORIGINAL_CONTENT = (
    "Technical interview on December 22"
)

UPDATED_CONTENT = (
    "Technical interview on December 24"
)


@pytest.fixture
def api_client(monkeypatch):

    document_ids = []

    def unexpected_fetch(url):

        raise AssertionError(
            "Unexpected network retrieval"
        )

    monkeypatch.setattr(
        api,
        "fetch_url",
        unexpected_fetch,
    )

    try:

        with TestClient(app) as client:

            yield client, document_ids

    finally:

        if document_ids:

            with get_session_factory().begin() as session:

                version_ids = select(
                    DocumentVersion.id
                ).where(
                    DocumentVersion.document_id.in_(
                        document_ids
                    )
                )

                session.execute(
                    delete(URLSourceSnapshot).where(
                        URLSourceSnapshot.document_version_id.in_(
                            version_ids
                        )
                    )
                )

                session.execute(
                    delete(DocumentVersion).where(
                        DocumentVersion.document_id.in_(
                            document_ids
                        )
                    )
                )

                session.execute(
                    delete(Document).where(
                        Document.id.in_(
                            document_ids
                        )
                    )
                )


def set_remote_content(
    monkeypatch,
    *,
    content=ORIGINAL_CONTENT,
    final_url=SOURCE_URL,
    content_type="text/html",
    body=None,
):

    if body is None:

        body = (
            f"<p>{content}</p>"
        ).encode("utf-8")

    def fetch(url):

        assert url == SOURCE_URL

        return FetchedURL(
            requested_url=url,
            final_url=final_url,
            content_type=content_type,
            body=body,
        )

    monkeypatch.setattr(
        api,
        "fetch_url",
        fetch,
    )


def submit_url(
    api_client,
    monkeypatch,
):

    client, document_ids = api_client

    set_remote_content(
        monkeypatch
    )

    response = client.post(
        "/documents/url",
        json={"url": SOURCE_URL},
    )

    assert response.status_code == 201

    result = response.json()

    document_ids.append(
        UUID(result["document_id"])
    )

    return result


def get_source(client, version_id):

    response = client.get(
        f"/document-versions/{version_id}/source"
    )

    assert response.status_code == 200

    return response.json()


def get_latest(client, document_id):

    response = client.get(
        f"/documents/{document_id}/versions/latest"
    )

    assert response.status_code == 200

    return response.json()


def test_create_url_document(
    api_client,
    monkeypatch,
):

    client, _ = api_client

    original = submit_url(
        api_client,
        monkeypatch,
    )

    assert original["status"] == "created"
    assert original["version_number"] == 1

    snapshot = get_source(
        client,
        original["version_id"],
    )

    assert snapshot["requested_url"] == SOURCE_URL
    assert snapshot["final_url"] == SOURCE_URL
    assert snapshot["media_type"] == "text/html"
    assert snapshot["page_count"] is None
    assert snapshot["recorded_at"]

    latest = get_latest(
        client,
        original["document_id"],
    )

    assert latest["content"] == ORIGINAL_CONTENT


def test_remote_pdf_ingestion(
    api_client,
    monkeypatch,
):

    client, document_ids = api_client

    set_remote_content(
        monkeypatch,
        content_type="application/pdf",
        final_url=(
            "https://example.com/notice.pdf"
        ),
        body=build_pdf(
            [ORIGINAL_CONTENT]
        ),
    )

    response = client.post(
        "/documents/url",
        json={"url": SOURCE_URL},
    )

    assert response.status_code == 201

    result = response.json()

    document_ids.append(
        UUID(result["document_id"])
    )

    snapshot = get_source(
        client,
        result["version_id"],
    )

    assert snapshot["media_type"] == (
        "application/pdf"
    )

    assert snapshot["page_count"] == 1

    assert snapshot["final_url"] == (
        "https://example.com/notice.pdf"
    )

    latest = get_latest(
        client,
        result["document_id"],
    )

    assert latest["content"] == ORIGINAL_CONTENT


def test_unchanged_url_refresh(
    api_client,
    monkeypatch,
):

    client, _ = api_client

    original = submit_url(
        api_client,
        monkeypatch,
    )

    response = client.post(
        f"/documents/{original['document_id']}/refresh"
    )

    assert response.status_code == 200

    result = response.json()

    assert result["status"] == "unchanged"
    assert result["version_number"] == 1

    assert result["version_id"] == (
        original["version_id"]
    )


def test_changed_url_refresh(
    api_client,
    monkeypatch,
):

    client, _ = api_client

    original = submit_url(
        api_client,
        monkeypatch,
    )

    set_remote_content(
        monkeypatch,
        content=UPDATED_CONTENT,
    )

    response = client.post(
        f"/documents/{original['document_id']}/refresh"
    )

    assert response.status_code == 201

    result = response.json()

    assert result["status"] == "updated"
    assert result["version_number"] == 2

    assert result["document_id"] == (
        original["document_id"]
    )

    assert result["content_sha256"] != (
        original["content_sha256"]
    )

    latest = get_latest(
        client,
        original["document_id"],
    )

    assert latest["content"] == UPDATED_CONTENT

    for version_id in (
        original["version_id"],
        result["version_id"],
    ):

        snapshot = get_source(
            client,
            version_id,
        )

        assert snapshot["requested_url"] == (
            SOURCE_URL
        )


def test_redirect_change_creates_version(
    api_client,
    monkeypatch,
):

    client, _ = api_client

    original = submit_url(
        api_client,
        monkeypatch,
    )

    set_remote_content(
        monkeypatch,
        final_url=(
            "https://example.com/new-notice"
        ),
    )

    response = client.post(
        f"/documents/{original['document_id']}/refresh"
    )

    assert response.status_code == 201

    result = response.json()

    assert result["version_number"] == 2

    assert result["content_sha256"] == (
        original["content_sha256"]
    )

    old_source = get_source(
        client,
        original["version_id"],
    )

    new_source = get_source(
        client,
        result["version_id"],
    )

    assert old_source["final_url"] == SOURCE_URL

    assert new_source["final_url"] == (
        "https://example.com/new-notice"
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "https://127.0.0.1",
        "file:///etc/passwd",
    ],
)
def test_unsafe_url_rejected(
    api_client,
    url,
):

    client, _ = api_client

    response = client.post(
        "/documents/url",
        json={"url": url},
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "error_class,expected_status",
    [
        (RemoteFetchError, 502),
        (DownloadLimitError, 413),
        (UnsupportedContentError, 415),
        (UnsafeURLError, 422),
    ],
)
def test_remote_error_mapping(
    api_client,
    monkeypatch,
    error_class,
    expected_status,
):

    client, _ = api_client

    def fail(url):

        raise error_class(
            "Simulated retrieval error"
        )

    monkeypatch.setattr(
        api,
        "fetch_url",
        fail,
    )

    response = client.post(
        "/documents/url",
        json={"url": SOURCE_URL},
    )

    assert response.status_code == (
        expected_status
    )


def test_unreadable_content_rejected(
    api_client,
    monkeypatch,
):

    client, _ = api_client

    set_remote_content(
        monkeypatch,
        body=(
            b"<script>ignored</script>"
        ),
    )

    response = client.post(
        "/documents/url",
        json={"url": SOURCE_URL},
    )

    assert response.status_code == 422


def test_unknown_source_snapshot(
    api_client,
):

    client, _ = api_client

    response = client.get(
        f"/document-versions/{uuid4()}/source"
    )

    assert response.status_code == 404


def test_refresh_unknown_document(
    api_client,
):

    client, _ = api_client

    response = client.post(
        f"/documents/{uuid4()}/refresh"
    )

    assert response.status_code == 404


def test_ordinary_document_refresh_rejected(
    api_client,
):

    client, document_ids = api_client

    response = client.post(
        "/documents",
        json={
            "source_name": "notice.txt",
            "content": ORIGINAL_CONTENT,
        },
    )

    assert response.status_code == 201

    original = response.json()

    document_ids.append(
        UUID(original["document_id"])
    )

    response = client.post(
        f"/documents/{original['document_id']}/refresh"
    )

    assert response.status_code == 409


def test_text_revision_cannot_bypass_url_source(
    api_client,
    monkeypatch,
):

    client, _ = api_client

    original = submit_url(
        api_client,
        monkeypatch,
    )

    response = client.post(
        f"/documents/{original['document_id']}/versions",
        json={
            "content": UPDATED_CONTENT,
        },
    )

    assert response.status_code == 422

    latest = get_latest(
        client,
        original["document_id"],
    )

    assert latest["id"] == (
        original["version_id"]
    )


def test_pdf_revision_cannot_bypass_url_source(
    api_client,
    monkeypatch,
):

    client, _ = api_client

    original = submit_url(
        api_client,
        monkeypatch,
    )

    response = client.post(
        f"/documents/{original['document_id']}/versions/pdf",
        files={
            "file": (
                "notice.pdf",
                build_pdf([UPDATED_CONTENT]),
                "application/pdf",
            ),
        },
    )

    assert response.status_code == 422

    latest = get_latest(
        client,
        original["document_id"],
    )

    assert latest["id"] == (
        original["version_id"]
    )


def test_concurrent_refresh_rejects_stale_response(
    api_client,
    monkeypatch,
):

    client, _ = api_client

    original = submit_url(
        api_client,
        monkeypatch,
    )

    document_id = original["document_id"]

    barrier = Barrier(2)

    def synchronized_fetch(url):

        # Both requests capture the same version
        # before either retrieval can finish.

        barrier.wait(timeout=10)

        return FetchedURL(
            requested_url=url,
            final_url=url,
            content_type="text/html",
            body=(
                f"<p>{UPDATED_CONTENT}</p>"
            ).encode("utf-8"),
        )

    monkeypatch.setattr(
        api,
        "fetch_url",
        synchronized_fetch,
    )

    def worker():

        with TestClient(app) as worker_client:

            response = worker_client.post(
                f"/documents/{document_id}/refresh"
            )

            return response.status_code

    with ThreadPoolExecutor(
        max_workers=2
    ) as executor:

        first = executor.submit(worker)
        second = executor.submit(worker)

        outcomes = [
            first.result(timeout=30),
            second.result(timeout=30),
        ]

    assert sorted(outcomes) == [201, 409]

    response = client.get(
        f"/documents/{document_id}/versions"
    )

    assert response.status_code == 200

    assert len(response.json()) == 2

    latest = get_latest(
        client,
        document_id,
    )

    assert latest["content"] == UPDATED_CONTENT

    snapshot = get_source(
        client,
        latest["id"],
    )

    assert snapshot["requested_url"] == SOURCE_URL


def test_failed_refresh_preserves_source(
    api_client,
    monkeypatch,
):

    client, _ = api_client

    original = submit_url(
        api_client,
        monkeypatch,
    )

    def fail(url):

        raise RemoteFetchError(
            "Simulated website failure"
        )

    monkeypatch.setattr(
        api,
        "fetch_url",
        fail,
    )

    response = client.post(
        f"/documents/{original['document_id']}/refresh"
    )

    assert response.status_code == 502

    latest = get_latest(
        client,
        original["document_id"],
    )

    assert latest["id"] == (
        original["version_id"]
    )

    assert latest["content"] == ORIGINAL_CONTENT

    snapshot = get_source(
        client,
        original["version_id"],
    )

    assert snapshot["requested_url"] == SOURCE_URL


def test_unexpected_request_fields_rejected(
    api_client,
):

    client, _ = api_client

    response = client.post(
        "/documents/url",
        json={
            "url": SOURCE_URL,
            "content": "Unverified content",
        },
    )

    assert response.status_code == 422
