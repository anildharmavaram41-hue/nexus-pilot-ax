import os

from unittest.mock import Mock

import pytest

from fastapi.testclient import TestClient

from sqlalchemy import delete, select

from backend.app.api import (
    instructions as api,
)

from backend.app.api.actions import (
    get_action_time,
)

from backend.app.database import (
    get_session_factory,
)

from backend.app.main import app

from backend.app.models import (
    ActionAuthorization,
    ActionExecution,
    ActionProposal,
    Document,
    DocumentVersion,
    EventExtraction,
)

from backend.app.providers.gemini_instruction_provider import (
    GeminiInstructionError,
)

from backend.tests.test_instruction_service import (
    BASE_INSTRUCTION,
    NOW,
    make_provider,
)


requires_db = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


INSTRUCTION = (
    BASE_INSTRUCTION + " for one hour"
)


@pytest.fixture
def instruction_context(
    monkeypatch,
):

    provider = make_provider(
        INSTRUCTION,
        duration_text="one hour",
    )

    created = []

    monkeypatch.setitem(
        app.dependency_overrides,
        api.get_instruction_provider,
        lambda: api.InstructionProviderConfig(
            generate=provider,
            provider_name="gemini",
            model_name="test-instruction-model",
        ),
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        api.get_instruction_time,
        lambda: NOW,
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        get_action_time,
        lambda: NOW,
    )

    original_persist = (
        api.persist_instruction_proposal
    )

    def track_persistence(*args, **kwargs):

        result = original_persist(
            *args,
            **kwargs,
        )

        created.append(result)

        return result

    monkeypatch.setattr(
        api,
        "persist_instruction_proposal",
        track_persistence,
    )

    try:

        with TestClient(app) as client:

            yield client, provider

    finally:

        if created:

            with get_session_factory().begin() as session:

                for result in created:

                    session.execute(
                        delete(ActionExecution)
                        .where(
                            ActionExecution.proposal_id
                            == result.proposal_id
                        )
                    )

                    session.execute(
                        delete(ActionAuthorization)
                        .where(
                            ActionAuthorization.proposal_id
                            == result.proposal_id
                        )
                    )

                    session.execute(
                        delete(ActionProposal)
                        .where(
                            ActionProposal.id
                            == result.proposal_id
                        )
                    )

                    session.execute(
                        delete(EventExtraction)
                        .where(
                            EventExtraction.id
                            == result.extraction_id
                        )
                    )

                    session.execute(
                        delete(DocumentVersion)
                        .where(
                            DocumentVersion.id
                            == result.version_id
                        )
                    )

                    session.execute(
                        delete(Document)
                        .where(
                            Document.id
                            == result.document_id
                        )
                    )


def submit(
    client,
    instruction=INSTRUCTION,
):

    return client.post(
        "/instructions/proposals",
        json={
            "instruction": instruction,
        },
    )


@requires_db
def test_create_instruction_proposal(
    instruction_context,
):

    client, provider = (
        instruction_context
    )

    response = submit(
        client
    )

    assert response.status_code == 201

    data = response.json()

    assert data["source_type"] == (
        "user_instruction"
    )

    assert data["document_id"]
    assert data["version_id"]
    assert data["extraction_id"]

    proposal = data["proposal"]

    assert proposal["status"] == (
        "pending_approval"
    )

    assert proposal["extraction_id"] == (
        data["extraction_id"]
    )

    assert len(
        proposal["proposal_sha256"]
    ) == 64

    payload = proposal["payload"]

    assert payload["duration_minutes"] == 60

    assert payload["duration_source"] == (
        "explicit_request"
    )

    assert payload["local_end"] == (
        "2026-12-28T12:00:00+05:30"
    )

    assert payload["requires_approval"] is True

    provider.assert_called_once_with(
        INSTRUCTION
    )

    read_response = client.get(
        f"/proposals/{proposal['id']}"
    )

    assert read_response.status_code == 200

    assert read_response.json() == proposal


@requires_db
def test_instruction_requires_separate_approval(
    instruction_context,
):

    client, _ = instruction_context

    response = submit(client)

    assert response.status_code == 201

    proposal = response.json()[
        "proposal"
    ]

    proposal_id = proposal["id"]

    authorization = client.get(
        f"/proposals/{proposal_id}/authorization"
    )

    assert authorization.status_code == 404

    approved = client.post(
        f"/proposals/{proposal_id}/authorization",
        json={
            "expected_sha256": (
                proposal["proposal_sha256"]
            ),
            "decision": "approved",
        },
    )

    assert approved.status_code == 201

    assert approved.json()[
        "decision"
    ] == "approved"


@requires_db
def test_wrong_fingerprint_rejected(
    instruction_context,
):

    client, _ = instruction_context

    response = submit(client)

    assert response.status_code == 201

    proposal = response.json()[
        "proposal"
    ]

    proposal_id = proposal["id"]

    authorization = client.post(
        f"/proposals/{proposal_id}/authorization",
        json={
            "expected_sha256": "0" * 64,
            "decision": "approved",
        },
    )

    assert authorization.status_code == 409

    updated = client.get(
        f"/proposals/{proposal_id}"
    )

    assert updated.json()["status"] == (
        "pending_approval"
    )


@requires_db
def test_no_automatic_execution(
    instruction_context,
):

    client, _ = instruction_context

    response = submit(client)

    assert response.status_code == 201

    proposal_id = (
        response.json()["proposal"]["id"]
    )

    from uuid import UUID

    with get_session_factory()() as session:

        execution = session.scalar(
            select(ActionExecution)
            .where(
                ActionExecution.proposal_id
                == UUID(proposal_id)
            )
        )

        assert execution is None


@pytest.mark.parametrize(
    "body",
    [
        {"instruction": ""},
        {"instruction": "   "},
        {"instruction": "x" * 4001},
        {"instruction": 123},
        {
            "instruction": INSTRUCTION,
            "auto_approve": True,
        },
    ],
)
def test_invalid_requests_rejected(
    instruction_context,
    body,
):

    client, provider = (
        instruction_context
    )

    response = client.post(
        "/instructions/proposals",
        json=body,
    )

    assert response.status_code == 422

    provider.assert_not_called()


def test_missing_event_information(
    instruction_context,
    monkeypatch,
):

    client, provider = (
        instruction_context
    )

    provider.return_value = make_provider(
        INSTRUCTION,
        date_text=None,
    ).return_value

    factory = Mock()

    monkeypatch.setattr(
        api,
        "get_session_factory",
        lambda: factory,
    )

    response = submit(client)

    assert response.status_code == 422

    factory.begin.assert_not_called()


def test_provider_failure_is_sanitized(
    instruction_context,
    monkeypatch,
):

    client, provider = (
        instruction_context
    )

    provider.side_effect = (
        GeminiInstructionError(
            "Internal provider error details"
        )
    )

    factory = Mock()

    monkeypatch.setattr(
        api,
        "get_session_factory",
        lambda: factory,
    )

    response = submit(client)

    assert response.status_code == 502

    assert response.json()["detail"] == (
        "AI instruction request failed"
    )

    factory.begin.assert_not_called()


def test_unconfigured_provider(
    monkeypatch,
):

    monkeypatch.delenv(
        "GEMINI_API_KEY",
        raising=False,
    )

    with TestClient(app) as client:

        response = submit(client)

    assert response.status_code == 503

