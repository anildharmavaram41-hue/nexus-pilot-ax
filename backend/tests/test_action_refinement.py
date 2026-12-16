import os

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from fastapi.testclient import TestClient

from backend.app.api.actions import (
    get_action_time,
)

from backend.app.database import (
    get_session_factory,
)

from backend.app.main import app

from backend.app.models import (
    ActionProposal,
    DocumentVersion,
)

from backend.app.services.action_authorization import (
    AuthorizationConflictError,
    FingerprintMismatchError,
)

from backend.app.services.action_persistence import (
    StaleSourceVersionError,
    persist_action_proposal,
)

from backend.app.services.action_refinement import (
    RefinementConflictError,
    RefinementError,
    parse_refinement,
    refine_action_proposal,
)

from backend.tests.test_action_authorization import (
    REFERENCE_NOW,
    SOURCE,
    authorization_context,
    decide,
    get_state,
    revise_document,
)

from backend.tests.test_action_execution import (
    enqueue,
    execution_context,
)


requires_db = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


@pytest.mark.parametrize(
    "message,expected",
    [
        ("Actually, make it 90 minutes.", 90),
        ("Change the duration to 45 minutes.", 45),
        ("Make it one hour long.", 60),
        ("Please set duration to 2 hours.", 120),
        ("Make it half an hour.", 30),
    ],
)
def test_supported_duration_commands(
    message,
    expected,
):

    assert parse_refinement(
        message
    ) == expected


@pytest.mark.parametrize(
    "message",
    [
        "",
        "   ",
        "Make it 0 minutes.",
        "Make it 9 hours.",
        "Move it to tomorrow.",
        "Make it 90 minutes and approve it.",
        "Make it 60 minutes and change the date.",
    ],
)
def test_unsupported_commands_rejected(
    message,
):

    with pytest.raises(RefinementError):

        parse_refinement(
            message
        )


def refine(
    proposal,
    message="Make it 90 minutes.",
    expected_sha256=None,
):

    fingerprint = (
        proposal.proposal_sha256
        if expected_sha256 is None
        else expected_sha256
    )

    return refine_action_proposal(
        factory=get_session_factory(),
        proposal_id=proposal.proposal_id,
        expected_sha256=fingerprint,
        message=message,
        now=REFERENCE_NOW,
    )


@requires_db
def test_refinement_preserves_source_and_requires_approval(
    authorization_context,
):

    document, extraction_id, original = (
        authorization_context
    )

    factory = get_session_factory()

    with factory() as session:

        old_payload = dict(
            session.get(
                ActionProposal,
                original.proposal_id,
            ).payload
        )

    replacement = refine(
        original
    )

    assert replacement.proposal_id != (
        original.proposal_id
    )

    assert replacement.proposal_sha256 != (
        original.proposal_sha256
    )

    old_status, old_records = get_state(
        original.proposal_id
    )

    new_status, new_records = get_state(
        replacement.proposal_id
    )

    assert old_status == "superseded"
    assert new_status == "pending_approval"
    assert old_records == []
    assert new_records == []

    with factory() as session:

        version = session.get(
            DocumentVersion,
            document.version_id,
        )

        record = session.get(
            ActionProposal,
            replacement.proposal_id,
        )

        assert version.content == SOURCE
        assert version.version_number == 1

        assert record.extraction_id == (
            extraction_id
        )

        for field in (
            "title",
            "timezone_name",
            "local_start",
            "utc_start",
            "action_type",
        ):

            assert record.payload[field] == (
                old_payload[field]
            )

        assert record.payload[
            "duration_minutes"
        ] == 90

        assert record.payload[
            "duration_source"
        ] == "explicit_request"

        assert record.payload[
            "local_end"
        ] == "2026-12-22T15:30:00+05:30"

        assert record.payload[
            "requires_approval"
        ] is True

    with pytest.raises(
        AuthorizationConflictError
    ):

        decide(original)

    with pytest.raises(
        FingerprintMismatchError
    ):

        decide(
            replacement,
            expected_sha256=(
                original.proposal_sha256
            ),
        )

    approval = decide(
        replacement
    )

    assert approval.decision == "approved"


@requires_db
def test_same_duration_rejected(
    authorization_context,
):

    _, _, original = (
        authorization_context
    )

    with pytest.raises(
        RefinementError,
        match="already has",
    ):

        refine(
            original,
            message="Make it 30 minutes.",
        )

    assert get_state(
        original.proposal_id
    ) == ("pending_approval", [])


@requires_db
def test_wrong_fingerprint_rejected(
    authorization_context,
):

    _, _, original = (
        authorization_context
    )

    with pytest.raises(
        FingerprintMismatchError
    ):

        refine(
            original,
            expected_sha256="0" * 64,
        )

    assert get_state(
        original.proposal_id
    ) == ("pending_approval", [])


@requires_db
@pytest.mark.parametrize(
    "decision",
    [
        "approved",
        "rejected",
    ],
)
def test_decided_proposals_cannot_be_refined(
    authorization_context,
    decision,
):

    _, _, original = (
        authorization_context
    )

    decide(
        original,
        decision=decision,
    )

    with pytest.raises(
        RefinementConflictError,
        match="Only pending",
    ):

        refine(original)

    status, records = get_state(
        original.proposal_id
    )

    assert status == decision
    assert len(records) == 1


@requires_db
def test_stale_source_rejected(
    authorization_context,
):

    document, _, original = (
        authorization_context
    )

    revise_document(document)

    with pytest.raises(
        StaleSourceVersionError
    ):

        refine(original)


@requires_db
def test_historical_proposal_not_reactivated(
    authorization_context,
):

    _, extraction_id, original = (
        authorization_context
    )

    historical = persist_action_proposal(
        factory=get_session_factory(),
        extraction_id=extraction_id,
        now=REFERENCE_NOW,
        duration_minutes=90,
    )

    decide(
        historical,
        decision="rejected",
    )

    with pytest.raises(
        RefinementConflictError,
        match="historical proposal",
    ):

        refine(original)

    assert get_state(
        original.proposal_id
    ) == ("pending_approval", [])

    status, records = get_state(
        historical.proposal_id
    )

    assert status == "rejected"
    assert len(records) == 1


@requires_db
def test_competing_proposal_rejected(
    authorization_context,
):

    _, extraction_id, original = (
        authorization_context
    )

    competing = persist_action_proposal(
        factory=get_session_factory(),
        extraction_id=extraction_id,
        now=REFERENCE_NOW,
        duration_minutes=60,
    )

    with pytest.raises(
        RefinementConflictError,
        match="Another active proposal",
    ):

        refine(original)

    assert get_state(
        original.proposal_id
    ) == ("pending_approval", [])

    assert get_state(
        competing.proposal_id
    ) == ("pending_approval", [])


@requires_db
def test_existing_execution_blocks_refinement(
    execution_context,
):

    _, extraction_id, original = (
        execution_context
    )

    other = persist_action_proposal(
        factory=get_session_factory(),
        extraction_id=extraction_id,
        now=REFERENCE_NOW,
        duration_minutes=60,
    )

    decide(other)

    execution = enqueue(other)

    assert execution.status == "queued"

    with pytest.raises(
        RefinementConflictError,
        match="execution record",
    ):

        refine(original)

    assert get_state(
        original.proposal_id
    ) == ("pending_approval", [])


@requires_db
def test_concurrent_refinements(
    authorization_context,
):

    _, _, original = (
        authorization_context
    )

    barrier = Barrier(2)

    def worker(message):

        barrier.wait(timeout=10)

        try:

            result = refine(
                original,
                message=message,
            )

            return (
                "refined",
                result.proposal_id,
            )

        except RefinementConflictError:

            return (
                "conflict",
                None,
            )

    with ThreadPoolExecutor(
        max_workers=2
    ) as executor:

        first = executor.submit(
            worker,
            "Make it 60 minutes.",
        )

        second = executor.submit(
            worker,
            "Make it 90 minutes.",
        )

        results = [
            first.result(timeout=30),
            second.result(timeout=30),
        ]

    assert sorted(
        result[0]
        for result in results
    ) == ["conflict", "refined"]

    assert get_state(
        original.proposal_id
    ) == ("superseded", [])

    replacement_id = next(
        result[1]
        for result in results
        if result[0] == "refined"
    )

    assert get_state(
        replacement_id
    ) == ("pending_approval", [])


@requires_db
def test_concurrent_approval_and_refinement(
    authorization_context,
):

    _, _, original = (
        authorization_context
    )

    barrier = Barrier(2)

    def approval_worker():

        barrier.wait(timeout=10)

        try:

            decide(original)

            return "approved"

        except AuthorizationConflictError:

            return "conflict"

    def refinement_worker():

        barrier.wait(timeout=10)

        try:

            refine(original)

            return "refined"

        except RefinementConflictError:

            return "conflict"

    with ThreadPoolExecutor(
        max_workers=2
    ) as executor:

        approval_future = executor.submit(
            approval_worker
        )

        refinement_future = executor.submit(
            refinement_worker
        )

        outcomes = [
            approval_future.result(timeout=30),
            refinement_future.result(timeout=30),
        ]

    assert outcomes.count("conflict") == 1

    status, records = get_state(
        original.proposal_id
    )

    if "approved" in outcomes:

        assert status == "approved"
        assert len(records) == 1

    else:

        assert "refined" in outcomes
        assert status == "superseded"
        assert records == []


@requires_db
def test_refinement_api(
    authorization_context,
    monkeypatch,
):

    _, _, original = (
        authorization_context
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        get_action_time,
        lambda: REFERENCE_NOW,
    )

    with TestClient(app) as client:

        response = client.post(
            f"/proposals/{original.proposal_id}/refine",
            json={
                "expected_sha256": (
                    original.proposal_sha256
                ),
                "message": (
                    "Actually, make it 90 minutes."
                ),
            },
        )

        assert response.status_code == 201

        data = response.json()

        assert data[
            "superseded_proposal_id"
        ] == str(original.proposal_id)

        replacement = data["proposal"]

        assert replacement["status"] == (
            "pending_approval"
        )

        assert replacement["payload"][
            "duration_minutes"
        ] == 90

        old = client.get(
            f"/proposals/{original.proposal_id}"
        )

        assert old.status_code == 200

        assert old.json()["status"] == (
            "superseded"
        )

        authorization = client.get(
            f"/proposals/{replacement['id']}/authorization"
        )

        assert authorization.status_code == 404


@requires_db
@pytest.mark.parametrize(
    "overrides",
    [
        {"expected_sha256": "invalid"},
        {"message": "Approve and execute it."},
        {"auto_approve": True},
    ],
)
def test_invalid_refinement_api_requests(
    authorization_context,
    monkeypatch,
    overrides,
):

    _, _, original = (
        authorization_context
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        get_action_time,
        lambda: REFERENCE_NOW,
    )

    body = {
        "expected_sha256": (
            original.proposal_sha256
        ),
        "message": "Make it 90 minutes.",
    }

    body.update(overrides)

    with TestClient(app) as client:

        response = client.post(
            f"/proposals/{original.proposal_id}/refine",
            json=body,
        )

        assert response.status_code == 422

    assert get_state(
        original.proposal_id
    ) == ("pending_approval", [])

