import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy.orm.attributes import flag_modified

from backend.app.database import get_session_factory
from backend.app.models import (
    ActionAuthorization,
    ActionExecution,
    ActionProposal,
    DocumentVersion,
    EventExtraction,
)
from backend.app.services.action_authorization import (
    AuthorizationConflictError,
    FingerprintMismatchError,
)
from backend.app.services.action_execution import (
    ExecutionConflictError,
    enqueue_execution,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    StaleSourceVersionError,
    calculate_proposal_hash,
)
from backend.app.services.action_planning import (
    ActionPlanningError,
)

from backend.tests.test_action_authorization import (
    REFERENCE_NOW,
    assert_pending,
    authorization_context,
    decide,
    get_state,
    revise_document,
)
from backend.tests.test_action_execution import (
    execution_context,
)
from backend.tests.test_execution_worker import (
    worker_context,
)
from backend.tests.test_action_update import (
    propose,
    update_proposal_context,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


@pytest.fixture
def update_authorization_context(
    update_proposal_context,
):

    (
        document,
        original,
        execution_id,
        provider,
        path,
        original_event,
        extraction_id,
    ) = update_proposal_context

    proposal = propose(
        extraction_id,
        provider,
    )

    return (
        document,
        original,
        execution_id,
        provider,
        original_event,
        proposal,
    )


def modify_and_rehash_proposal(
    proposal_id,
    transform,
):

    # Deliberately simulate a modified proposal
    # with a newly calculated matching fingerprint.

    with get_session_factory().begin() as session:

        proposal = session.get(
            ActionProposal,
            proposal_id,
        )

        extraction = session.get(
            EventExtraction,
            proposal.extraction_id,
        )

        version = session.get(
            DocumentVersion,
            extraction.document_version_id,
        )

        payload = deepcopy(proposal.payload)

        transform(payload)

        fingerprint = calculate_proposal_hash(
            extraction_id=extraction.id,
            document_version_id=version.id,
            source_sha256=version.content_sha256,
            extraction_result=extraction.result,
            payload=payload,
        )

        proposal.payload = payload

        flag_modified(proposal, "payload")

        proposal.proposal_sha256 = fingerprint

        session.flush()
        session.refresh(proposal)

        persisted_fingerprint = calculate_proposal_hash(
            extraction_id=extraction.id,
            document_version_id=version.id,
            source_sha256=version.content_sha256,
            extraction_result=extraction.result,
            payload=proposal.payload,
        )

        assert persisted_fingerprint == fingerprint

        return fingerprint


def test_valid_update_approval(
    update_authorization_context,
):

    (
        document,
        original,
        _,
        provider,
        original_event,
        proposal,
    ) = update_authorization_context

    result = decide(proposal)

    assert result.created is True
    assert result.decision == "approved"

    assert result.proposal_sha256 == (
        proposal.proposal_sha256
    )

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "approved"
    assert len(records) == 1

    old_status, old_records = get_state(
        original.proposal_id
    )

    assert old_status == "superseded"
    assert len(old_records) == 1
    assert old_records[0].decision == "approved"

    # Authorization must not modify the calendar.

    assert provider.get_event(
        document.document_id
    ) == original_event

    assert provider.count_events() == 1
    assert provider.count_operations() == 1


def test_update_rejection(
    update_authorization_context,
):

    (
        _, _, _, provider, _, proposal,
    ) = update_authorization_context

    result = decide(
        proposal,
        decision="rejected",
    )

    assert result.decision == "rejected"

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "rejected"
    assert len(records) == 1

    assert provider.count_operations() == 1


def test_update_approval_is_idempotent(
    update_authorization_context,
):

    (
        _, _, _, _, _, proposal,
    ) = update_authorization_context

    first = decide(proposal)
    second = decide(proposal)

    assert first.created is True
    assert second.created is False

    assert first.authorization_id == (
        second.authorization_id
    )


def test_conflicting_update_decision_rejected(
    update_authorization_context,
):

    (
        _, _, _, _, _, proposal,
    ) = update_authorization_context

    decide(proposal)

    with pytest.raises(
        AuthorizationConflictError
    ):

        decide(
            proposal,
            decision="rejected",
        )

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "approved"
    assert len(records) == 1


def test_old_creation_fingerprint_cannot_approve_update(
    update_authorization_context,
):

    (
        _, original, _, _, _, proposal,
    ) = update_authorization_context

    with pytest.raises(
        FingerprintMismatchError
    ):

        decide(
            proposal,
            expected_sha256=(
                original.proposal_sha256
            ),
        )

    assert_pending(proposal)


@pytest.mark.parametrize(
    "target_field,new_value",
    [
        (
            "external_event_id",
            "incorrect-external-event-id",
        ),
        (
            "expected_revision",
            2,
        ),
        (
            "expected_revision",
            True,
        ),
        (
            "previous_execution_id",
            "00000000-0000-0000-0000-000000000001",
        ),
        (
            "calendar_event_key",
            "00000000-0000-0000-0000-000000000002",
        ),
    ],
)
def test_rehashed_update_target_tampering_rejected(
    update_authorization_context,
    target_field,
    new_value,
):

    (
        _, _, _, provider, _, proposal,
    ) = update_authorization_context

    def transform(payload):

        payload["update_target"][
            target_field
        ] = new_value

    modified_fingerprint = (
        modify_and_rehash_proposal(
            proposal.proposal_id,
            transform,
        )
    )

    with pytest.raises(
        ActionIntegrityError,
        match="failed reconstruction",
    ):

        decide(
            proposal,
            expected_sha256=modified_fingerprint,
        )

    assert_pending(proposal)

    assert provider.count_operations() == 1


def test_modified_previous_details_rejected(
    update_authorization_context,
):

    (
        _, _, _, _, _, proposal,
    ) = update_authorization_context

    def transform(payload):

        payload["update_target"][
            "previous_details"
        ]["title"] = "Incorrect original event"

    modified_fingerprint = (
        modify_and_rehash_proposal(
            proposal.proposal_id,
            transform,
        )
    )

    with pytest.raises(
        ActionIntegrityError,
        match="failed reconstruction",
    ):

        decide(
            proposal,
            expected_sha256=modified_fingerprint,
        )

    assert_pending(proposal)


def test_modified_original_authorization_rejected(
    update_authorization_context,
):

    (
        _, _, execution_id, _, _, proposal,
    ) = update_authorization_context

    with get_session_factory().begin() as session:

        execution = session.get(
            ActionExecution,
            execution_id,
        )

        original_authorization = session.get(
            ActionAuthorization,
            execution.authorization_id,
        )

        original_authorization.proposal_sha256 = (
            "0" * 64
        )

    with pytest.raises(
        ActionIntegrityError,
        match="Previous execution fingerprint mismatch",
    ):

        decide(proposal)

    assert_pending(proposal)


def test_update_superseded_before_approval(
    update_authorization_context,
):

    (
        document,
        _,
        _,
        provider,
        _,
        proposal,
    ) = update_authorization_context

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

        decide(proposal)

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "superseded"
    assert records == []

    assert provider.count_operations() == 1


def test_expired_update_cannot_be_approved(
    update_authorization_context,
):

    (
        _, _, _, _, _, proposal,
    ) = update_authorization_context

    with pytest.raises(
        ActionPlanningError
    ):

        decide(
            proposal,
            now=(
                REFERENCE_NOW
                + timedelta(days=30)
            ),
        )

    assert_pending(proposal)


def test_concurrent_update_approvals(
    update_authorization_context,
):

    (
        _, _, _, provider, _, proposal,
    ) = update_authorization_context

    barrier = Barrier(2)

    def worker():

        barrier.wait(timeout=10)

        return decide(proposal)

    with ThreadPoolExecutor(
        max_workers=2
    ) as pool:

        first_future = pool.submit(worker)
        second_future = pool.submit(worker)

        first = first_future.result(
            timeout=30
        )

        second = second_future.result(
            timeout=30
        )

    assert first.authorization_id == (
        second.authorization_id
    )

    assert sorted(
        [first.created, second.created]
    ) == [False, True]

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "approved"
    assert len(records) == 1

    assert provider.count_operations() == 1


def test_approved_update_cannot_use_creation_queue(
    update_authorization_context,
):

    (
        document,
        _,
        _,
        provider,
        original_event,
        proposal,
    ) = update_authorization_context

    decide(proposal)

    # The current execution queue deliberately
    # blocks documents with execution history.
    #
    # Dedicated update execution support will
    # be introduced in the following phase.

    with pytest.raises(
        ExecutionConflictError
    ):

        enqueue_execution(
            factory=get_session_factory(),
            proposal_id=proposal.proposal_id,
            now=REFERENCE_NOW,
        )

    assert provider.get_event(
        document.document_id
    ) == original_event

    assert provider.count_events() == 1
    assert provider.count_operations() == 1
