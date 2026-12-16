import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest

from backend.app.database import get_session_factory

from backend.app.models import (
    ActionAuthorization,
    ActionExecution,
)

from backend.app.providers.calendar_provider import (
    SimulatedCalendarProvider,
)

from backend.app.services.execution_worker import (
    UPDATE_ACTION,
    ExecutionNotFoundError,
    claim_execution,
    dispatch_update_execution,
    finalize_dispatch,
)

from backend.app.services.execution_reconciliation import (
    reconcile_execution,
)

from backend.app.services.execution_retry import (
    retry_execution,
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
    dispatch,
    fixed_clock,
    get_execution,
    worker_context,
)

from backend.tests.test_action_update import (
    update_proposal_context,
)

from backend.tests.test_update_authorization import (
    update_authorization_context,
)

from backend.tests.test_update_execution import (
    queue_update,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


@pytest.fixture
def queued_update_context(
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

    queued = queue_update(proposal)

    return (
        document,
        original_execution_id,
        provider,
        original_event,
        proposal,
        approval,
        queued.execution_id,
    )


def dispatch_update(
    execution_id,
    provider,
    clock=fixed_clock,
):

    return dispatch_update_execution(
        factory=get_session_factory(),
        execution_id=execution_id,
        provider=provider,
        clock=clock,
    )


def test_authorized_update_preserves_event_identity(
    queued_update_context,
):

    (
        document,
        original_execution_id,
        provider,
        original_event,
        _,
        _,
        execution_id,
    ) = queued_update_context

    result = dispatch_update(
        execution_id,
        provider,
    )

    event = provider.get_event(
        document.document_id
    )

    record = get_execution(execution_id)

    previous = get_execution(
        original_execution_id
    )

    assert result.status == "succeeded"
    assert result.attempted is True
    assert result.outcome_recorded is True

    assert event.external_event_id == (
        original_event.external_event_id
    )

    assert event.event_key == (
        original_event.event_key
    )

    assert event.operation_id == execution_id

    assert event.revision == 2

    assert event.details.utc_start == (
        "2026-12-24T08:30:00+00:00"
    )

    assert record.status == "succeeded"

    assert record.external_event_id == (
        original_event.external_event_id
    )

    assert record.attempt_count == 1

    assert record.claim_token is None
    assert record.lease_expires_at is None

    assert previous.status == "succeeded"

    assert previous.external_event_id == (
        record.external_event_id
    )

    assert previous.attempt_count == 1

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_repeated_update_dispatch_is_idempotent(
    queued_update_context,
):

    _, _, provider, _, _, _, execution_id = (
        queued_update_context
    )

    first = dispatch_update(
        execution_id,
        provider,
    )

    second = dispatch_update(
        execution_id,
        provider,
    )

    assert first.status == "succeeded"

    assert second.status == "succeeded"
    assert second.attempted is False

    assert get_execution(
        execution_id
    ).attempt_count == 1

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


@pytest.mark.parametrize(
    "failure_mode,expected_status,revision,error_code",
    [
        (
            "reject",
            "failed",
            1,
            "provider_rejected",
        ),
        (
            "timeout_before_update",
            "uncertain",
            1,
            "provider_timeout",
        ),
        (
            "timeout_after_update",
            "uncertain",
            2,
            "provider_timeout",
        ),
    ],
)
def test_update_failure_outcomes(
    queued_update_context,
    failure_mode,
    expected_status,
    revision,
    error_code,
):

    (
        document,
        _,
        provider,
        original_event,
        _,
        _,
        execution_id,
    ) = queued_update_context

    failing = SimulatedCalendarProvider(
        provider.database_path,
        failure_mode=failure_mode,
    )

    result = dispatch_update(
        execution_id,
        failing,
    )

    record = get_execution(execution_id)

    current = provider.get_event(
        document.document_id
    )

    assert result.status == expected_status

    assert result.attempted is True
    assert result.outcome_recorded is True

    assert record.status == expected_status

    assert record.last_error_code == error_code

    assert record.attempt_count == 1

    assert record.external_event_id is None
    assert record.claim_token is None
    assert record.lease_expires_at is None

    assert current.revision == revision

    assert current.external_event_id == (
        original_event.external_event_id
    )

    assert provider.count_events() == 1

    assert provider.count_operations() == revision

    # Never blindly repeat an uncertain update.

    repeated = dispatch_update(
        execution_id,
        provider,
    )

    assert repeated.attempted is False

    assert provider.count_operations() == revision


def test_external_edit_blocks_approved_update(
    queued_update_context,
):

    (
        document,
        _,
        provider,
        original_event,
        _,
        _,
        execution_id,
    ) = queued_update_context

    edited = provider.simulate_external_edit(
        document.document_id,
        replace(
            original_event.details,
            title="User modified interview",
        ),
    )

    result = dispatch_update(
        execution_id,
        provider,
    )

    assert result.status == "needs_review"

    assert get_execution(
        execution_id
    ).last_error_code == "provider_conflict"

    assert provider.get_event(
        document.document_id
    ) == edited

    assert provider.count_events() == 1
    assert provider.count_operations() == 1


def test_superseded_update_canceled_before_dispatch(
    queued_update_context,
):

    (
        document,
        _,
        provider,
        original_event,
        _,
        _,
        execution_id,
    ) = queued_update_context

    revise_document(
        document,
        content=(
            "Your technical interview is scheduled "
            "for December 26, 2026 at 2:00 PM "
            "Asia/Kolkata."
        ),
    )

    result = dispatch_update(
        execution_id,
        provider,
    )

    assert result.status == "canceled"
    assert result.attempted is False

    record = get_execution(execution_id)

    assert record.attempt_count == 0

    assert record.last_error_code == (
        "stale_source"
    )

    assert provider.get_event(
        document.document_id
    ) == original_event


def test_expired_update_canceled_before_dispatch(
    queued_update_context,
):

    _, _, provider, _, _, _, execution_id = (
        queued_update_context
    )

    result = dispatch_update(
        execution_id,
        provider,
        clock=lambda: (
            REFERENCE_NOW + timedelta(days=30)
        ),
    )

    assert result.status == "canceled"
    assert result.attempted is False

    assert get_execution(
        execution_id
    ).attempt_count == 0

    assert provider.count_operations() == 1


def test_modified_update_authorization_blocks_dispatch(
    queued_update_context,
):

    (
        _, _, provider, _, _, approval, execution_id,
    ) = queued_update_context

    with get_session_factory().begin() as session:

        authorization = session.get(
            ActionAuthorization,
            approval.authorization_id,
        )

        authorization.proposal_sha256 = (
            "0" * 64
        )

    result = dispatch_update(
        execution_id,
        provider,
    )

    assert result.status == "needs_review"
    assert result.attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == "integrity_error"

    assert provider.count_operations() == 1


def test_modified_update_execution_binding_blocked(
    queued_update_context,
):

    _, _, provider, _, _, _, execution_id = (
        queued_update_context
    )

    with get_session_factory().begin() as session:

        record = session.get(
            ActionExecution,
            execution_id,
        )

        record.calendar_event_key = uuid4()

    result = dispatch_update(
        execution_id,
        provider,
    )

    assert result.status == "needs_review"

    assert result.attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == (
        "execution_binding_mismatch"
    )

    assert provider.count_operations() == 1


def test_concurrent_update_workers_dispatch_once(
    queued_update_context,
):

    _, _, provider, _, _, _, execution_id = (
        queued_update_context
    )

    barrier = Barrier(2)

    def worker():

        barrier.wait(timeout=10)

        return dispatch_update(
            execution_id,
            provider,
        )

    with ThreadPoolExecutor(
        max_workers=2
    ) as pool:

        first = pool.submit(worker)
        second = pool.submit(worker)

        results = [
            first.result(timeout=30),
            second.result(timeout=30),
        ]

    assert sum(
        result.attempted
        for result in results
    ) == 1

    record = get_execution(execution_id)

    assert record.status == "succeeded"
    assert record.attempt_count == 1

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_creation_worker_leaves_queued_update_untouched(
    queued_update_context,
):

    _, _, provider, _, _, _, execution_id = (
        queued_update_context
    )

    result = dispatch(
        execution_id,
        provider,
    )

    assert result.status == "queued"
    assert result.attempted is False

    record = get_execution(execution_id)

    assert record.status == "queued"
    assert record.attempt_count == 0

    assert record.last_error_code is None

    assert provider.count_operations() == 1

    # The correct worker can still execute it.

    completed = dispatch_update(
        execution_id,
        provider,
    )

    assert completed.status == "succeeded"


def test_update_worker_leaves_creation_untouched(
    worker_context,
):

    _, _, execution_id, provider, _ = (
        worker_context
    )

    result = dispatch_update(
        execution_id,
        provider,
    )

    assert result.status == "queued"
    assert result.attempted is False

    assert get_execution(
        execution_id
    ).attempt_count == 0

    assert provider.count_events() == 0

    completed = dispatch(
        execution_id,
        provider,
    )

    assert completed.status == "succeeded"


def test_creation_recovery_leaves_uncertain_update_untouched(
    queued_update_context,
):

    _, _, provider, _, _, _, execution_id = (
        queued_update_context
    )

    failing = SimulatedCalendarProvider(
        provider.database_path,
        failure_mode="timeout_after_update",
    )

    first = dispatch_update(
        execution_id,
        failing,
    )

    assert first.status == "uncertain"

    recovered = reconcile_execution(
        factory=get_session_factory(),
        execution_id=execution_id,
        provider=provider,
        clock=fixed_clock,
    )

    retried = retry_execution(
        factory=get_session_factory(),
        execution_id=execution_id,
        provider=provider,
        clock=fixed_clock,
    )

    assert recovered.status == "uncertain"
    assert recovered.lookup_attempted is False

    assert retried.status == "uncertain"
    assert retried.lookup_attempted is False
    assert retried.dispatch_attempted is False

    record = get_execution(execution_id)

    assert record.status == "uncertain"
    assert record.attempt_count == 1

    assert record.last_error_code == (
        "provider_timeout"
    )

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_mismatched_update_response_requires_review(
    queued_update_context,
):

    _, _, provider, _, _, _, execution_id = (
        queued_update_context
    )

    class MismatchedProvider(
        SimulatedCalendarProvider
    ):

        def update_event(self, **kwargs):

            event = super().update_event(
                **kwargs
            )

            return replace(
                event,
                external_event_id=str(uuid4()),
            )

    mismatched = MismatchedProvider(
        provider.database_path
    )

    result = dispatch_update(
        execution_id,
        mismatched,
    )

    assert result.status == "needs_review"

    record = get_execution(execution_id)

    assert record.external_event_id is None

    assert record.last_error_code == (
        "provider_response_mismatch"
    )

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_crash_after_update_preserves_recovery_state(
    queued_update_context,
):

    (
        document,
        _,
        provider,
        original_event,
        _,
        _,
        execution_id,
    ) = queued_update_context

    class SimulatedProcessCrash(BaseException):
        pass

    class CrashingProvider(
        SimulatedCalendarProvider
    ):

        def update_event(self, **kwargs):

            super().update_event(**kwargs)

            raise SimulatedProcessCrash()

    crashing = CrashingProvider(
        provider.database_path
    )

    with pytest.raises(SimulatedProcessCrash):

        dispatch_update(
            execution_id,
            crashing,
        )

    record = get_execution(execution_id)

    assert record.status == "dispatching"

    assert record.claim_token is not None
    assert record.lease_expires_at is not None

    assert record.external_event_id is None

    restarted = SimulatedCalendarProvider(
        provider.database_path
    )

    event = restarted.get_event(
        document.document_id
    )

    assert event.revision == 2

    assert event.operation_id == execution_id

    assert event.external_event_id == (
        original_event.external_event_id
    )

    assert restarted.count_events() == 1
    assert restarted.count_operations() == 2


def test_expired_update_worker_cannot_finalize(
    queued_update_context,
):

    _, _, provider, _, _, _, execution_id = (
        queued_update_context
    )

    result = claim_execution(
        get_session_factory(),
        execution_id,
        action_type=UPDATE_ACTION,
        clock=fixed_clock,
    )

    claim = result.claim

    assert claim is not None

    event = provider.update_event(
        event_key=claim.calendar_event_key,
        operation_id=claim.execution_id,
        external_event_id=claim.external_event_id,
        expected_revision=claim.expected_revision,
        details=claim.details,
    )

    outcome = finalize_dispatch(
        get_session_factory(),
        claim,
        status="succeeded",
        external_event_id=event.external_event_id,
        clock=lambda: (
            claim.lease_expires_at
            + timedelta(seconds=1)
        ),
    )

    assert outcome.outcome_recorded is False

    assert get_execution(
        execution_id
    ).status == "dispatching"

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_unknown_update_execution_rejected(tmp_path):

    provider = SimulatedCalendarProvider(
        tmp_path / "unknown_update.sqlite3"
    )

    with pytest.raises(ExecutionNotFoundError):

        dispatch_update(
            uuid4(),
            provider,
        )

    assert provider.count_events() == 0

