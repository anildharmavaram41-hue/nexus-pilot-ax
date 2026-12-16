import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest

from sqlalchemy import select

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
)

from backend.app.services.action_persistence import (
    ActionIntegrityError,
    StaleSourceVersionError,
)

from backend.app.services.action_planning import (
    ActionPlanningError,
)

from backend.app.services.action_update import (
    persist_update_proposal,
)

from backend.app.services.update_execution import (
    enqueue_update_execution,
)

from backend.tests.test_action_authorization import (
    REFERENCE_NOW,
    authorization_context,
    decide,
    revise_document,
)

from backend.tests.test_action_execution import (
    execution_context,
)

from backend.tests.test_execution_worker import (
    worker_context,
    get_execution,
)

from backend.tests.test_action_update import (
    update_proposal_context,
)

from backend.tests.test_update_authorization import (
    update_authorization_context,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


def queue_update(
    proposal,
    now=REFERENCE_NOW,
):

    return enqueue_update_execution(
        factory=get_session_factory(),
        proposal_id=proposal.proposal_id,
        now=now,
    )


def get_document_executions(document_id):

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
            .order_by(
                DocumentVersion.version_number
            )
        ).all()


def test_approved_update_is_queued(
    update_authorization_context,
):

    (
        document,
        original,
        original_execution_id,
        provider,
        original_event,
        proposal,
    ) = update_authorization_context

    approval = decide(proposal)

    result = queue_update(proposal)

    assert result.created is True
    assert result.status == "queued"

    assert result.execution_id != (
        original_execution_id
    )

    records = get_document_executions(
        document.document_id
    )

    assert len(records) == 2

    previous, current = records

    assert previous.id == original_execution_id
    assert previous.status == "succeeded"

    assert previous.proposal_id == (
        original.proposal_id
    )

    assert current.id == result.execution_id

    assert current.proposal_id == (
        proposal.proposal_id
    )

    assert current.authorization_id == (
        approval.authorization_id
    )

    assert current.proposal_sha256 == (
        proposal.proposal_sha256
    )

    assert current.document_version_id != (
        previous.document_version_id
    )

    assert current.calendar_event_key == (
        previous.calendar_event_key
    )

    assert current.status == "queued"
    assert current.attempt_count == 0

    assert current.external_event_id is None
    assert current.claim_token is None
    assert current.lease_expires_at is None

    # Queueing does not modify the calendar.

    assert provider.get_event(
        document.document_id
    ) == original_event

    assert provider.count_events() == 1
    assert provider.count_operations() == 1


def test_repeated_update_queue_is_idempotent(
    update_authorization_context,
):

    (
        document, _, _, provider, _, proposal,
    ) = update_authorization_context

    decide(proposal)

    first = queue_update(proposal)
    second = queue_update(proposal)

    assert first.created is True
    assert second.created is False

    assert first.execution_id == (
        second.execution_id
    )

    assert len(
        get_document_executions(
            document.document_id
        )
    ) == 2

    assert provider.count_operations() == 1


@pytest.mark.parametrize(
    "decision",
    [None, "rejected"],
)
def test_unapproved_update_cannot_queue(
    update_authorization_context,
    decision,
):

    (
        document, _, _, provider, _, proposal,
    ) = update_authorization_context

    if decision is not None:

        decide(
            proposal,
            decision=decision,
        )

    with pytest.raises(
        ExecutionAuthorizationError
    ):

        queue_update(proposal)

    assert len(
        get_document_executions(
            document.document_id
        )
    ) == 1

    assert provider.count_operations() == 1


def test_superseded_update_cannot_queue(
    update_authorization_context,
):

    (
        document, _, _, provider, _, proposal,
    ) = update_authorization_context

    decide(proposal)

    revise_document(
        document,
        content=(
            "Your technical interview is scheduled "
            "for December 26, 2026 at 2:00 PM "
            "Asia/Kolkata."
        ),
    )

    with pytest.raises(
        StaleSourceVersionError
    ):

        queue_update(proposal)

    assert len(
        get_document_executions(
            document.document_id
        )
    ) == 1

    assert provider.count_operations() == 1


def test_expired_update_cannot_queue(
    update_authorization_context,
):

    (
        document, _, _, provider, _, proposal,
    ) = update_authorization_context

    decide(proposal)

    with pytest.raises(
        ActionPlanningError
    ):

        queue_update(
            proposal,
            now=(
                REFERENCE_NOW
                + timedelta(days=30)
            ),
        )

    assert len(
        get_document_executions(
            document.document_id
        )
    ) == 1

    assert provider.count_operations() == 1


def test_creation_proposal_cannot_use_update_queue(
    execution_context,
):

    document, _, proposal = execution_context

    decide(proposal)

    with pytest.raises(
        ExecutionConflictError,
        match="explicit calendar update proposal",
    ):

        queue_update(proposal)

    assert get_document_executions(
        document.document_id
    ) == []


def test_modified_update_authorization_blocks_queue(
    update_authorization_context,
):

    (
        document, _, _, provider, _, proposal,
    ) = update_authorization_context

    approval = decide(proposal)

    with get_session_factory().begin() as session:

        authorization = session.get(
            ActionAuthorization,
            approval.authorization_id,
        )

        authorization.proposal_sha256 = "0" * 64

    with pytest.raises(
        ActionIntegrityError,
        match="Authorization fingerprint",
    ):

        queue_update(proposal)

    assert len(
        get_document_executions(
            document.document_id
        )
    ) == 1

    assert provider.count_operations() == 1


def test_alternative_update_cannot_duplicate_execution(
    update_authorization_context,
):

    (
        document, _, _, provider, _, proposal,
    ) = update_authorization_context

    with get_session_factory()() as session:

        record = session.get(
            ActionProposal,
            proposal.proposal_id,
        )

        extraction_id = record.extraction_id

    alternative = persist_update_proposal(
        factory=get_session_factory(),
        extraction_id=extraction_id,
        provider=provider,
        now=REFERENCE_NOW,
        duration_minutes=60,
    )

    assert alternative.proposal_id != (
        proposal.proposal_id
    )

    decide(proposal)
    decide(alternative)

    queue_update(proposal)

    with pytest.raises(
        ExecutionConflictError,
        match="Another proposal",
    ):

        queue_update(alternative)

    assert len(
        get_document_executions(
            document.document_id
        )
    ) == 2

    assert provider.count_operations() == 1


def test_concurrent_update_queue_requests(
    update_authorization_context,
):

    (
        document, _, _, provider, _, proposal,
    ) = update_authorization_context

    decide(proposal)

    barrier = Barrier(2)

    def worker():

        barrier.wait(timeout=10)

        return queue_update(proposal)

    with ThreadPoolExecutor(
        max_workers=2
    ) as pool:

        first_future = pool.submit(worker)
        second_future = pool.submit(worker)

        first = first_future.result(timeout=30)
        second = second_future.result(timeout=30)

    assert first.execution_id == (
        second.execution_id
    )

    assert sorted(
        [first.created, second.created]
    ) == [False, True]

    assert len(
        get_document_executions(
            document.document_id
        )
    ) == 2

    assert provider.count_events() == 1
    assert provider.count_operations() == 1


def test_queue_replay_preserves_execution_state(
    update_authorization_context,
):

    (
        _, _, _, provider, _, proposal,
    ) = update_authorization_context

    decide(proposal)

    first = queue_update(proposal)

    # Simulate a completed state transition
    # without making an external calendar call.

    with get_session_factory().begin() as session:

        record = session.get(
            ActionExecution,
            first.execution_id,
        )

        record.status = "failed"
        record.attempt_count = 1
        record.last_error_code = "provider_rejected"

    replay = queue_update(proposal)

    assert replay.created is False
    assert replay.status == "failed"

    record = get_execution(
        first.execution_id
    )

    assert record.attempt_count == 1

    assert record.last_error_code == (
        "provider_rejected"
    )

    assert provider.count_operations() == 1


def test_modified_execution_binding_blocks_replay(
    update_authorization_context,
):

    (
        _, _, _, provider, _, proposal,
    ) = update_authorization_context

    decide(proposal)

    queued = queue_update(proposal)

    with get_session_factory().begin() as session:

        record = session.get(
            ActionExecution,
            queued.execution_id,
        )

        record.calendar_event_key = uuid4()

    with pytest.raises(
        ActionIntegrityError,
        match="Stored update execution binding",
    ):

        queue_update(proposal)

    assert provider.count_operations() == 1


def test_unknown_update_proposal_rejected():

    with pytest.raises(
        ProposalNotFoundError
    ):

        enqueue_update_execution(
            factory=get_session_factory(),
            proposal_id=uuid4(),
            now=REFERENCE_NOW,
        )
