import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from backend.app.database import get_session_factory
from backend.app.models import (
    ActionAuthorization,
    ActionExecution,
    ActionProposal,
    DocumentVersion,
)
from backend.app.services.action_authorization import (
    ProposalNotFoundError,
)
from backend.app.services.action_execution import (
    ExecutionAuthorizationError,
    ExecutionConflictError,
    enqueue_execution,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    StaleSourceVersionError,
    persist_action_proposal,
)
from backend.app.services.action_planning import (
    ActionPlanningError,
)
from backend.app.services.extraction_persistence import (
    persist_event_extraction,
)

from backend.tests.test_action_authorization import (
    REFERENCE_NOW,
    authorization_context,
    decide,
    make_provider,
    revise_document,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


@pytest.fixture
def execution_context(authorization_context):

    document, extraction_id, proposal = (
        authorization_context
    )

    try:
        yield document, extraction_id, proposal

    finally:

        # Delete execution records before the parent
        # fixture removes authorizations and proposals.
        with get_session_factory().begin() as session:

            version_ids = select(
                DocumentVersion.id
            ).where(
                DocumentVersion.document_id
                == document.document_id
            )

            session.execute(
                delete(ActionExecution).where(
                    ActionExecution.document_version_id.in_(
                        version_ids
                    )
                )
            )


def enqueue(proposal, now=REFERENCE_NOW):

    return enqueue_execution(
        factory=get_session_factory(),
        proposal_id=proposal.proposal_id,
        now=now,
    )


def get_executions(document_id):

    with get_session_factory()() as session:

        return session.scalars(
            select(ActionExecution)
            .join(
                DocumentVersion,
                ActionExecution.document_version_id
                == DocumentVersion.id,
            )
            .where(
                DocumentVersion.document_id
                == document_id
            )
        ).all()


def test_approved_proposal_queued(execution_context):

    document, _, proposal = execution_context

    approval = decide(proposal)

    result = enqueue(proposal)

    assert result.created is True
    assert result.status == "queued"

    records = get_executions(document.document_id)

    assert len(records) == 1

    record = records[0]

    assert record.id == result.execution_id
    assert record.proposal_id == proposal.proposal_id
    assert record.authorization_id == approval.authorization_id
    assert record.document_version_id == document.version_id
    assert record.proposal_sha256 == proposal.proposal_sha256
    assert record.calendar_event_key == document.document_id
    assert record.status == "queued"
    assert record.attempt_count == 0
    assert record.claim_token is None
    assert record.lease_expires_at is None
    assert record.external_event_id is None


def test_repeated_execution_is_idempotent(
    execution_context,
):

    document, _, proposal = execution_context

    decide(proposal)

    first = enqueue(proposal)
    second = enqueue(proposal)

    assert first.created is True
    assert second.created is False

    assert first.execution_id == second.execution_id

    assert len(
        get_executions(document.document_id)
    ) == 1


def test_pending_proposal_rejected(execution_context):

    document, _, proposal = execution_context

    with pytest.raises(
        ExecutionAuthorizationError,
        match="not approved",
    ):
        enqueue(proposal)

    assert get_executions(document.document_id) == []


def test_rejected_proposal_cannot_execute(
    execution_context,
):

    document, _, proposal = execution_context

    decide(proposal, decision="rejected")

    with pytest.raises(ExecutionAuthorizationError):
        enqueue(proposal)

    assert get_executions(document.document_id) == []


def test_superseded_proposal_cannot_execute(
    execution_context,
):

    document, _, proposal = execution_context

    decide(proposal)

    revise_document(document)

    with pytest.raises(StaleSourceVersionError):
        enqueue(proposal)

    assert get_executions(document.document_id) == []


def test_missing_authorization_rejected(
    execution_context,
):

    document, _, proposal = execution_context

    # Simulate an inconsistent database record.
    with get_session_factory().begin() as session:

        record = session.get(
            ActionProposal,
            proposal.proposal_id,
        )

        record.status = "approved"

    with pytest.raises(
        ExecutionAuthorizationError,
        match="record is missing",
    ):
        enqueue(proposal)

    assert get_executions(document.document_id) == []


def test_modified_authorization_hash_rejected(
    execution_context,
):

    document, _, proposal = execution_context

    approval = decide(proposal)

    with get_session_factory().begin() as session:

        record = session.get(
            ActionAuthorization,
            approval.authorization_id,
        )

        record.proposal_sha256 = "0" * 64

    with pytest.raises(
        ActionIntegrityError,
        match="Authorization fingerprint",
    ):
        enqueue(proposal)

    assert get_executions(document.document_id) == []


def test_modified_proposal_payload_rejected(
    execution_context,
):

    document, _, proposal = execution_context

    decide(proposal)

    with get_session_factory().begin() as session:

        record = session.get(
            ActionProposal,
            proposal.proposal_id,
        )

        record.payload = {
            **record.payload,
            "duration_minutes": 90,
        }

    with pytest.raises(
        ActionIntegrityError,
        match="fingerprint is inconsistent",
    ):
        enqueue(proposal)

    assert get_executions(document.document_id) == []


def test_expired_event_cannot_execute(
    execution_context,
):

    document, _, proposal = execution_context

    decide(proposal)

    expired_now = datetime(
        2026, 12, 23, 12, 0,
        tzinfo=timezone.utc,
    )

    with pytest.raises(ActionPlanningError):
        enqueue(proposal, now=expired_now)

    assert get_executions(document.document_id) == []


def test_unknown_proposal_rejected():

    with pytest.raises(ProposalNotFoundError):

        enqueue_execution(
            factory=get_session_factory(),
            proposal_id=uuid4(),
            now=REFERENCE_NOW,
        )


def test_alternative_proposal_cannot_duplicate_execution(
    execution_context,
):

    document, extraction_id, first = execution_context

    decide(first)

    original_execution = enqueue(first)

    second = persist_action_proposal(
        factory=get_session_factory(),
        extraction_id=extraction_id,
        now=REFERENCE_NOW,
        duration_minutes=60,
    )

    decide(second)

    with pytest.raises(
        ExecutionConflictError,
        match="Another proposal",
    ):
        enqueue(second)

    records = get_executions(document.document_id)

    assert len(records) == 1

    assert records[0].id == (
        original_execution.execution_id
    )


def test_previous_revision_execution_blocks_new_create(
    execution_context,
):

    document, _, original = execution_context

    decide(original)
    first_execution = enqueue(original)

    revision = revise_document(document)

    factory = get_session_factory()

    extraction_id = persist_event_extraction(
        factory=factory,
        document_version_id=revision.version_id,
        provider=make_provider(
            date_text="December 24, 2026"
        ),
        provider_name="gemini",
        model_name="test-model",
    )

    revised = persist_action_proposal(
        factory=factory,
        extraction_id=extraction_id,
        now=REFERENCE_NOW,
    )

    decide(revised)

    with pytest.raises(
        ExecutionConflictError,
        match="reconciliation or update planning",
    ):
        enqueue(revised)

    records = get_executions(document.document_id)

    assert len(records) == 1

    assert records[0].id == (
        first_execution.execution_id
    )


def test_concurrent_identical_execution_requests(
    execution_context,
):

    document, _, proposal = execution_context

    decide(proposal)

    barrier = Barrier(2)

    def worker():

        barrier.wait(timeout=10)

        return enqueue(proposal)

    with ThreadPoolExecutor(max_workers=2) as executor:

        first_future = executor.submit(worker)
        second_future = executor.submit(worker)

        first = first_future.result(timeout=30)
        second = second_future.result(timeout=30)

    assert first.execution_id == second.execution_id

    assert sorted(
        [first.created, second.created]
    ) == [False, True]

    assert len(
        get_executions(document.document_id)
    ) == 1
