import os
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.app.api.actions import get_action_time
from backend.app.main import app

from backend.tests.test_action_authorization import (
    REFERENCE_NOW,
    authorization_context,
    revise_document,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


@pytest.fixture
def api_context(
    authorization_context,
    monkeypatch,
):

    monkeypatch.setitem(
        app.dependency_overrides,
        get_action_time,
        lambda: REFERENCE_NOW,
    )

    document, extraction_id, proposal = (
        authorization_context
    )

    with TestClient(app) as client:

        yield (
            client,
            document,
            extraction_id,
            proposal,
        )


def proposal_path(proposal):

    return f"/proposals/{proposal.proposal_id}"


def authorization_path(proposal):

    return f"{proposal_path(proposal)}/authorization"


def authorization_body(
    proposal,
    decision="approved",
):

    return {
        "expected_sha256": proposal.proposal_sha256,
        "decision": decision,
    }


def test_create_and_repeat_proposal(api_context):

    client, _, extraction_id, _ = api_context

    path = f"/extractions/{extraction_id}/proposals"

    body = {
        "duration_minutes": 60,
    }

    first = client.post(path, json=body)
    second = client.post(path, json=body)

    assert first.status_code == 201
    assert second.status_code == 200

    assert first.json() == second.json()

    result = first.json()

    assert result["status"] == "pending_approval"
    assert result["payload"]["duration_minutes"] == 60
    assert result["payload"]["requires_approval"] is True


def test_retrieve_proposal_history(api_context):

    client, _, extraction_id, proposal = api_context

    response = client.get(
        f"/extractions/{extraction_id}/proposals"
    )

    assert response.status_code == 200

    records = response.json()

    assert len(records) == 1

    assert records[0]["id"] == str(
        proposal.proposal_id
    )


def test_retrieve_individual_proposal(api_context):

    client, _, _, proposal = api_context

    response = client.get(
        proposal_path(proposal)
    )

    assert response.status_code == 200

    record = response.json()

    assert record["proposal_sha256"] == (
        proposal.proposal_sha256
    )

    assert record["status"] == "pending_approval"

    assert record["payload"]["utc_start"] == (
        "2026-12-22T08:30:00+00:00"
    )


def test_unknown_resources(api_context):

    client, _, _, _ = api_context

    unknown_id = uuid4()

    extraction_path = (
        f"/extractions/{unknown_id}/proposals"
    )

    unknown_proposal = (
        f"/proposals/{unknown_id}"
    )

    assert client.post(
        extraction_path,
        json={},
    ).status_code == 404

    assert client.get(
        extraction_path
    ).status_code == 404

    assert client.get(
        unknown_proposal
    ).status_code == 404

    assert client.get(
        f"{unknown_proposal}/authorization"
    ).status_code == 404

    assert client.post(
        f"{unknown_proposal}/authorization",
        json={
            "expected_sha256": "0" * 64,
            "decision": "approved",
        },
    ).status_code == 404


def test_missing_authorization(api_context):

    client, _, _, proposal = api_context

    response = client.get(
        authorization_path(proposal)
    )

    assert response.status_code == 404

    assert response.json()["detail"] == (
        "Authorization not found"
    )


def test_approval_and_idempotent_replay(api_context):

    client, _, _, proposal = api_context

    path = authorization_path(proposal)
    body = authorization_body(proposal)

    first = client.post(path, json=body)
    second = client.post(path, json=body)

    assert first.status_code == 201
    assert second.status_code == 200

    assert first.json() == second.json()

    assert first.json()["decision"] == "approved"

    stored = client.get(path)

    assert stored.status_code == 200
    assert stored.json() == first.json()

    current = client.get(
        proposal_path(proposal)
    )

    assert current.json()["status"] == "approved"


def test_rejection_and_conflicting_decision(
    api_context,
):

    client, _, _, proposal = api_context

    path = authorization_path(proposal)

    rejected = client.post(
        path,
        json=authorization_body(
            proposal,
            decision="rejected",
        ),
    )

    assert rejected.status_code == 201

    conflict = client.post(
        path,
        json=authorization_body(
            proposal,
            decision="approved",
        ),
    )

    assert conflict.status_code == 409

    stored = client.get(path)

    assert stored.json()["decision"] == "rejected"


def test_incorrect_fingerprint_rejected(api_context):

    client, _, _, proposal = api_context

    response = client.post(
        authorization_path(proposal),
        json={
            "expected_sha256": "0" * 64,
            "decision": "approved",
        },
    )

    assert response.status_code == 409

    stored = client.get(
        proposal_path(proposal)
    )

    assert stored.json()["status"] == (
        "pending_approval"
    )

    assert client.get(
        authorization_path(proposal)
    ).status_code == 404


def test_revision_invalidates_authorization(
    api_context,
):

    client, document, extraction_id, proposal = (
        api_context
    )

    path = authorization_path(proposal)

    approved = client.post(
        path,
        json=authorization_body(proposal),
    )

    assert approved.status_code == 201

    revision = revise_document(document)

    assert revision.version_number == 2

    current = client.get(
        proposal_path(proposal)
    )

    assert current.json()["status"] == "superseded"

    replay = client.post(
        path,
        json=authorization_body(proposal),
    )

    assert replay.status_code == 409

    stale_proposal = client.post(
        f"/extractions/{extraction_id}/proposals",
        json={},
    )

    assert stale_proposal.status_code == 409

    historical = client.get(path)

    assert historical.status_code == 200
    assert historical.json() == approved.json()


@pytest.mark.parametrize(
    "body",
    [
        {"duration_minutes": 0},
        {"duration_minutes": 481},
        {"duration_minutes": True},
    ],
)
def test_invalid_duration_request(
    api_context,
    body,
):

    client, _, extraction_id, _ = api_context

    response = client.post(
        f"/extractions/{extraction_id}/proposals",
        json=body,
    )

    assert response.status_code == 422


def test_expired_event_authorization_rejected(
    api_context,
    monkeypatch,
):

    client, _, _, proposal = api_context

    monkeypatch.setitem(
        app.dependency_overrides,
        get_action_time,
        lambda: datetime(
            2026, 12, 23, 12, 0,
            tzinfo=timezone.utc,
        ),
    )

    response = client.post(
        authorization_path(proposal),
        json=authorization_body(proposal),
    )

    assert response.status_code == 422

    current = client.get(
        proposal_path(proposal)
    )

    assert current.json()["status"] == (
        "pending_approval"
    )

    assert client.get(
        authorization_path(proposal)
    ).status_code == 404
