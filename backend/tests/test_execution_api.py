import os
from uuid import uuid4

import pytest

from fastapi.testclient import TestClient

from backend.app.api.actions import (
    get_action_time,
)
from backend.app.api.executions import (
    get_calendar_provider,
    get_execution_clock,
)
from backend.app.main import app
from backend.app.providers.calendar_provider import (
    SimulatedCalendarProvider,
)

from backend.tests.test_action_authorization import (
    REFERENCE_NOW,
    authorization_context,
    revise_document,
)
from backend.tests.test_action_execution import (
    execution_context,
)
from backend.tests.test_execution_worker import (
    fixed_clock,
)
from backend.tests.test_action_update import (
    extract_revised_document,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


@pytest.fixture
def execution_api_context(
    execution_context,
    monkeypatch,
    tmp_path,
):

    document, extraction_id, proposal = (
        execution_context
    )

    provider = SimulatedCalendarProvider(
        tmp_path / "api_calendar.sqlite3"
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        get_action_time,
        lambda: REFERENCE_NOW,
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        get_execution_clock,
        lambda: fixed_clock,
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        get_calendar_provider,
        lambda: provider,
    )

    with TestClient(app) as client:

        yield (
            client,
            document,
            extraction_id,
            proposal,
            provider,
        )


def approve_and_queue(
    client,
    proposal_id,
    fingerprint,
):

    approval = client.post(
        f"/proposals/{proposal_id}/authorization",
        json={
            "expected_sha256": fingerprint,
            "decision": "approved",
        },
    )

    assert approval.status_code == 201, (
        approval.text
    )

    execution = client.post(
        f"/proposals/{proposal_id}/executions"
    )

    assert execution.status_code == 201, (
        execution.text
    )

    return execution.json()


def prepare_update(context):

    (
        client,
        document,
        _,
        proposal,
        provider,
    ) = context

    original = approve_and_queue(
        client,
        proposal.proposal_id,
        proposal.proposal_sha256,
    )

    dispatched = client.post(
        f"/executions/{original['id']}/dispatch"
    )

    assert dispatched.status_code == 200

    assert dispatched.json()["status"] == (
        "succeeded"
    )

    previous_event = provider.get_event(
        document.document_id
    )

    extraction_id = extract_revised_document(
        document
    )

    proposed = client.post(
        f"/extractions/{extraction_id}/update-proposals",
        json={},
    )

    assert proposed.status_code == 201, (
        proposed.text
    )

    update = proposed.json()

    assert update["payload"]["action_type"] == (
        "update_calendar_event"
    )

    return (
        original,
        previous_event,
        extraction_id,
        update,
    )


def test_execution_queue_and_retrieval(
    execution_api_context,
):

    client, _, _, proposal, provider = (
        execution_api_context
    )

    path = (
        f"/proposals/{proposal.proposal_id}/executions"
    )

    empty = client.get(path)

    assert empty.status_code == 200
    assert empty.json() == []

    queued = approve_and_queue(
        client,
        proposal.proposal_id,
        proposal.proposal_sha256,
    )

    assert queued["status"] == "queued"

    assert queued["action_type"] == (
        "create_calendar_event"
    )

    assert queued["attempt_count"] == 0

    assert "claim_token" not in queued

    replay = client.post(path)

    assert replay.status_code == 200
    assert replay.json()["id"] == queued["id"]

    history = client.get(path)

    assert history.status_code == 200
    assert len(history.json()) == 1

    retrieved = client.get(
        f"/executions/{queued['id']}"
    )

    assert retrieved.status_code == 200

    assert retrieved.json() == queued

    assert provider.count_events() == 0


def test_unapproved_execution_blocked(
    execution_api_context,
):

    client, _, _, proposal, provider = (
        execution_api_context
    )

    response = client.post(
        f"/proposals/{proposal.proposal_id}/executions"
    )

    assert response.status_code == 409

    assert provider.count_events() == 0


def test_creation_dispatch_and_replay(
    execution_api_context,
):

    client, _, _, proposal, provider = (
        execution_api_context
    )

    queued = approve_and_queue(
        client,
        proposal.proposal_id,
        proposal.proposal_sha256,
    )

    path = (
        f"/executions/{queued['id']}/dispatch"
    )

    first = client.post(path)
    second = client.post(path)

    assert first.status_code == 200

    assert first.json()["status"] == "succeeded"

    assert first.json()["dispatch_attempted"] is True

    assert second.status_code == 200

    assert second.json()["dispatch_attempted"] is False

    record = client.get(
        f"/executions/{queued['id']}"
    ).json()

    assert record["status"] == "succeeded"
    assert record["attempt_count"] == 1
    assert record["external_event_id"]

    assert provider.count_events() == 1

    assert provider.count_operations() == 1


def test_stale_queued_execution_canceled(
    execution_api_context,
):

    (
        client,
        document,
        _,
        proposal,
        provider,
    ) = execution_api_context

    queued = approve_and_queue(
        client,
        proposal.proposal_id,
        proposal.proposal_sha256,
    )

    revise_document(document)

    response = client.post(
        f"/executions/{queued['id']}/dispatch"
    )

    assert response.status_code == 200

    assert response.json()["status"] == (
        "canceled"
    )

    assert response.json()["dispatch_attempted"] is False

    assert provider.count_events() == 0


def test_creation_timeout_reconciled(
    execution_api_context,
):

    client, _, _, proposal, provider = (
        execution_api_context
    )

    queued = approve_and_queue(
        client,
        proposal.proposal_id,
        proposal.proposal_sha256,
    )

    provider.failure_mode = (
        "timeout_after_create"
    )

    response = client.post(
        f"/executions/{queued['id']}/dispatch"
    )

    assert response.status_code == 200

    assert response.json()["status"] == (
        "uncertain"
    )

    provider.failure_mode = "normal"

    recovered = client.post(
        f"/executions/{queued['id']}/reconcile"
    )

    assert recovered.status_code == 200

    assert recovered.json()["status"] == (
        "succeeded"
    )

    assert recovered.json()["lookup_attempted"] is True

    assert recovered.json()["dispatch_attempted"] is False

    assert provider.count_operations() == 1


def test_creation_timeout_retried(
    execution_api_context,
):

    client, _, _, proposal, provider = (
        execution_api_context
    )

    queued = approve_and_queue(
        client,
        proposal.proposal_id,
        proposal.proposal_sha256,
    )

    provider.failure_mode = (
        "timeout_before_create"
    )

    response = client.post(
        f"/executions/{queued['id']}/dispatch"
    )

    assert response.json()["status"] == (
        "uncertain"
    )

    provider.failure_mode = "normal"

    retried = client.post(
        f"/executions/{queued['id']}/retry"
    )

    assert retried.status_code == 200

    assert retried.json()["status"] == (
        "succeeded"
    )

    assert retried.json()["lookup_attempted"] is True

    assert retried.json()["dispatch_attempted"] is True

    assert provider.count_events() == 1

    record = client.get(
        f"/executions/{queued['id']}"
    ).json()

    assert record["attempt_count"] == 2


def test_update_proposal_and_idempotent_replay(
    execution_api_context,
):

    client, _, _, _, provider = (
        execution_api_context
    )

    _, _, extraction_id, update = (
        prepare_update(
            execution_api_context
        )
    )

    replay = client.post(
        f"/extractions/{extraction_id}/update-proposals",
        json={},
    )

    assert replay.status_code == 200

    assert replay.json()["id"] == update["id"]

    assert update["status"] == (
        "pending_approval"
    )

    assert provider.count_events() == 1
    assert provider.count_operations() == 1


def test_complete_authorized_update_lifecycle(
    execution_api_context,
):

    client, document, _, _, provider = (
        execution_api_context
    )

    original, old_event, _, update = (
        prepare_update(
            execution_api_context
        )
    )

    queued = approve_and_queue(
        client,
        update["id"],
        update["proposal_sha256"],
    )

    assert queued["action_type"] == (
        "update_calendar_event"
    )

    assert queued["id"] != original["id"]

    assert queued["calendar_event_key"] == (
        original["calendar_event_key"]
    )

    completed = client.post(
        f"/executions/{queued['id']}/dispatch"
    )

    assert completed.status_code == 200

    assert completed.json()["status"] == (
        "succeeded"
    )

    event = provider.get_event(
        document.document_id
    )

    assert event.external_event_id == (
        old_event.external_event_id
    )

    assert event.revision == 2

    assert str(event.operation_id) == (
        queued["id"]
    )

    assert event.details.utc_start == (
        "2026-12-24T08:30:00+00:00"
    )

    old_record = client.get(
        f"/executions/{original['id']}"
    ).json()

    assert old_record["status"] == (
        "succeeded"
    )

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


@pytest.mark.parametrize(
    "failure_mode,operation,expected_attempt",
    [
        (
            "timeout_after_update",
            "reconcile",
            False,
        ),
        (
            "timeout_after_update",
            "retry",
            False,
        ),
        (
            "timeout_before_update",
            "retry",
            True,
        ),
    ],
)
def test_update_recovery_api(
    execution_api_context,
    failure_mode,
    operation,
    expected_attempt,
):

    client, document, _, _, provider = (
        execution_api_context
    )

    _, old_event, _, update = (
        prepare_update(
            execution_api_context
        )
    )

    queued = approve_and_queue(
        client,
        update["id"],
        update["proposal_sha256"],
    )

    provider.failure_mode = failure_mode

    response = client.post(
        f"/executions/{queued['id']}/dispatch"
    )

    assert response.status_code == 200

    assert response.json()["status"] == (
        "uncertain"
    )

    provider.failure_mode = "normal"

    recovered = client.post(
        f"/executions/{queued['id']}/{operation}"
    )

    assert recovered.status_code == 200

    result = recovered.json()

    assert result["status"] == "succeeded"

    assert result["lookup_attempted"] is True

    assert result["dispatch_attempted"] is (
        expected_attempt
    )

    event = provider.get_event(
        document.document_id
    )

    assert event.external_event_id == (
        old_event.external_event_id
    )

    assert event.revision == 2

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_update_without_previous_execution(
    execution_api_context,
):

    client, _, extraction_id, _, provider = (
        execution_api_context
    )

    response = client.post(
        f"/extractions/{extraction_id}/update-proposals",
        json={},
    )

    assert response.status_code == 409

    assert provider.count_events() == 0


def test_unknown_execution_resources(
    execution_api_context,
):

    client, _, _, _, _ = (
        execution_api_context
    )

    unknown = uuid4()

    assert client.get(
        f"/executions/{unknown}"
    ).status_code == 404

    assert client.get(
        f"/proposals/{unknown}/executions"
    ).status_code == 404

    assert client.post(
        f"/proposals/{unknown}/executions"
    ).status_code == 404

    assert client.post(
        f"/extractions/{unknown}/update-proposals",
        json={},
    ).status_code == 404

    for operation in (
        "dispatch",
        "reconcile",
        "retry",
    ):

        assert client.post(
            f"/executions/{unknown}/{operation}"
        ).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"duration_minutes": 0},
        {"duration_minutes": True},
        {"duration_minutes": 481},
        {"external_event_id": "unapproved-target"},
    ],
)
def test_invalid_update_proposal_body(
    execution_api_context,
    body,
):

    client, _, extraction_id, _, provider = (
        execution_api_context
    )

    response = client.post(
        f"/extractions/{extraction_id}/update-proposals",
        json=body,
    )

    assert response.status_code == 422

    assert provider.count_events() == 0


def test_missing_calendar_configuration(
    execution_api_context,
    monkeypatch,
):

    client, _, extraction_id, _, _ = (
        execution_api_context
    )

    monkeypatch.delitem(
        app.dependency_overrides,
        get_calendar_provider,
    )

    monkeypatch.delenv(
        "NEXUSPILOT_CALENDAR_DB",
        raising=False,
    )

    response = client.post(
        f"/extractions/{extraction_id}/update-proposals",
        json={},
    )

    assert response.status_code == 503


def test_calendar_provider_persistent_configuration(
    tmp_path,
    monkeypatch,
):

    path = tmp_path / "configured_calendar.sqlite3"

    monkeypatch.setenv(
        "NEXUSPILOT_CALENDAR_DB",
        str(path),
    )

    first = get_calendar_provider()
    second = get_calendar_provider()

    assert first.database_path == path

    assert second.database_path == path

    assert path.exists()

    assert second.count_events() == 0
