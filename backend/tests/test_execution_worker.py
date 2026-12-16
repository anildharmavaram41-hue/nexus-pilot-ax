import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest

from backend.app.database import get_session_factory
from backend.app.models import ActionExecution
from backend.app.providers.calendar_provider import (
    SimulatedCalendarProvider,
)
from backend.app.services.execution_worker import (
    ExecutionNotFoundError,
    claim_execution,
    dispatch_execution,
    finalize_dispatch,
)

from backend.tests.test_action_authorization import (
    REFERENCE_NOW,
    authorization_context,
    decide,
    revise_document,
)
from backend.tests.test_action_execution import (
    enqueue,
    execution_context,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


def fixed_clock():
    return REFERENCE_NOW


@pytest.fixture
def worker_context(execution_context, tmp_path):

    document, _, proposal = execution_context

    decide(proposal)

    queued = enqueue(proposal)

    calendar_path = (
        tmp_path / "worker_calendar.sqlite3"
    )

    provider = SimulatedCalendarProvider(
        calendar_path
    )

    return (
        document,
        proposal,
        queued.execution_id,
        provider,
        calendar_path,
    )


def get_execution(execution_id):

    with get_session_factory()() as session:

        return session.get(
            ActionExecution,
            execution_id,
        )


def dispatch(execution_id, provider):

    return dispatch_execution(
        factory=get_session_factory(),
        execution_id=execution_id,
        provider=provider,
        clock=fixed_clock,
    )


def test_successful_authorized_dispatch(
    worker_context,
):

    document, _, execution_id, provider, _ = (
        worker_context
    )

    result = dispatch(execution_id, provider)

    record = get_execution(execution_id)

    event = provider.get_event(
        document.document_id
    )

    assert result.status == "succeeded"
    assert result.attempted is True
    assert result.outcome_recorded is True

    assert event is not None
    assert event.operation_id == execution_id

    assert record.status == "succeeded"
    assert record.attempt_count == 1
    assert record.external_event_id == (
        event.external_event_id
    )

    assert record.claim_token is None
    assert record.lease_expires_at is None

    assert provider.count_events() == 1


def test_repeated_dispatch_does_not_duplicate(
    worker_context,
):

    _, _, execution_id, provider, _ = (
        worker_context
    )

    first = dispatch(execution_id, provider)
    second = dispatch(execution_id, provider)

    assert first.status == "succeeded"
    assert second.status == "succeeded"
    assert second.attempted is False

    assert provider.count_events() == 1

    assert get_execution(
        execution_id
    ).attempt_count == 1


@pytest.mark.parametrize(
    "failure_mode,expected_status,event_count,error_code",
    [
        (
            "reject",
            "failed",
            0,
            "provider_rejected",
        ),
        (
            "timeout_before_create",
            "uncertain",
            0,
            "provider_timeout",
        ),
        (
            "timeout_after_create",
            "uncertain",
            1,
            "provider_timeout",
        ),
    ],
)
def test_provider_failure_outcomes(
    worker_context,
    failure_mode,
    expected_status,
    event_count,
    error_code,
):

    _, _, execution_id, _, path = (
        worker_context
    )

    provider = SimulatedCalendarProvider(
        path,
        failure_mode=failure_mode,
    )

    result = dispatch(execution_id, provider)

    record = get_execution(execution_id)

    assert result.status == expected_status
    assert result.attempted is True
    assert result.outcome_recorded is True

    assert record.status == expected_status
    assert record.last_error_code == error_code
    assert record.attempt_count == 1

    assert record.external_event_id is None
    assert record.claim_token is None
    assert record.lease_expires_at is None

    assert provider.count_events() == event_count

    # A repeated dispatch request must not
    # blindly retry a failed or uncertain execution.

    repeated = dispatch(execution_id, provider)

    assert repeated.attempted is False

    assert provider.count_events() == event_count


def test_stale_execution_canceled_before_dispatch(
    worker_context,
):

    document, _, execution_id, provider, _ = (
        worker_context
    )

    revise_document(document)

    result = dispatch(execution_id, provider)

    record = get_execution(execution_id)

    assert result.status == "canceled"
    assert result.attempted is False

    assert record.last_error_code == "stale_source"
    assert record.attempt_count == 0

    assert provider.count_events() == 0


def test_expired_event_canceled_before_dispatch(
    worker_context,
):

    _, _, execution_id, provider, _ = (
        worker_context
    )

    result = dispatch_execution(
        factory=get_session_factory(),
        execution_id=execution_id,
        provider=provider,
        clock=lambda: (
            REFERENCE_NOW + timedelta(days=20)
        ),
    )

    assert result.status == "canceled"
    assert result.attempted is False

    assert provider.count_events() == 0


def test_modified_execution_binding_blocked(
    worker_context,
):

    _, _, execution_id, provider, _ = (
        worker_context
    )

    with get_session_factory().begin() as session:

        record = session.get(
            ActionExecution,
            execution_id,
        )

        record.calendar_event_key = uuid4()

    result = dispatch(execution_id, provider)

    assert result.status == "needs_review"
    assert result.attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == (
        "execution_binding_mismatch"
    )

    assert provider.count_events() == 0


def test_concurrent_workers_dispatch_once(
    worker_context,
):

    _, _, execution_id, provider, _ = (
        worker_context
    )

    barrier = Barrier(2)

    def worker():

        barrier.wait(timeout=10)

        return dispatch(execution_id, provider)

    with ThreadPoolExecutor(max_workers=2) as pool:

        first_future = pool.submit(worker)
        second_future = pool.submit(worker)

        first = first_future.result(timeout=30)
        second = second_future.result(timeout=30)

    assert sum(
        result.attempted
        for result in (first, second)
    ) == 1

    record = get_execution(execution_id)

    assert record.status == "succeeded"
    assert record.attempt_count == 1

    assert provider.count_events() == 1


def test_external_conflict_requires_review(
    worker_context,
):

    document, _, execution_id, provider, _ = (
        worker_context
    )

    claim_result = claim_execution(
        get_session_factory(),
        execution_id,
        clock=fixed_clock,
    )

    claim = claim_result.claim

    assert claim is not None

    # An independently created event occupies
    # the logical calendar identity.

    provider.create_event(
        event_key=document.document_id,
        operation_id=uuid4(),
        details=claim.details,
    )

    # Restore first-dispatch state for this test only.

    with get_session_factory().begin() as session:

        record = session.get(
            ActionExecution,
            execution_id,
        )

        record.status = "queued"
        record.attempt_count = 0
        record.claim_token = None
        record.lease_expires_at = None

    result = dispatch(execution_id, provider)

    assert result.status == "needs_review"

    assert get_execution(
        execution_id
    ).last_error_code == "provider_conflict"

    assert provider.count_events() == 1


def test_mismatched_provider_response_requires_review(
    worker_context,
):

    _, _, execution_id, _, path = (
        worker_context
    )

    class MismatchedProvider(
        SimulatedCalendarProvider
    ):

        def create_event(self, **kwargs):

            event = super().create_event(
                **kwargs
            )

            return replace(
                event,
                operation_id=uuid4(),
            )

    provider = MismatchedProvider(path)

    result = dispatch(execution_id, provider)

    assert result.status == "needs_review"

    record = get_execution(execution_id)

    assert record.external_event_id is None

    assert record.last_error_code == (
        "provider_response_mismatch"
    )

    assert provider.count_events() == 1


def test_unexpected_provider_exception_is_uncertain(
    worker_context,
):

    _, _, execution_id, _, path = (
        worker_context
    )

    class UnexpectedFailureProvider(
        SimulatedCalendarProvider
    ):

        def create_event(self, **kwargs):

            super().create_event(**kwargs)

            raise RuntimeError(
                "Unexpected external response error"
            )

    provider = UnexpectedFailureProvider(path)

    result = dispatch(execution_id, provider)

    assert result.status == "uncertain"

    assert get_execution(
        execution_id
    ).last_error_code == (
        "unexpected_provider_error"
    )

    assert provider.count_events() == 1


def test_expired_worker_cannot_finalize(
    worker_context,
):

    _, _, execution_id, provider, _ = (
        worker_context
    )

    result = claim_execution(
        get_session_factory(),
        execution_id,
        clock=fixed_clock,
    )

    claim = result.claim

    assert claim is not None

    event = provider.create_event(
        event_key=claim.calendar_event_key,
        operation_id=claim.execution_id,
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


def test_replaced_claim_cannot_finalize(
    worker_context,
):

    _, _, execution_id, provider, _ = (
        worker_context
    )

    result = claim_execution(
        get_session_factory(),
        execution_id,
        clock=fixed_clock,
    )

    claim = result.claim

    assert claim is not None

    replacement_token = uuid4()

    # Simulate replacement by a recovery worker.

    with get_session_factory().begin() as session:

        record = session.get(
            ActionExecution,
            execution_id,
        )

        record.claim_token = replacement_token

    outcome = finalize_dispatch(
        get_session_factory(),
        claim,
        status="failed",
        error_code="obsolete_worker",
        clock=fixed_clock,
    )

    assert outcome.outcome_recorded is False

    record = get_execution(execution_id)

    assert record.claim_token == replacement_token
    assert record.status == "dispatching"
    assert record.last_error_code is None

    assert provider.count_events() == 0


def test_crash_after_external_creation(
    worker_context,
):

    document, _, execution_id, _, path = (
        worker_context
    )

    class SimulatedProcessCrash(BaseException):
        pass

    class CrashingProvider(
        SimulatedCalendarProvider
    ):

        def create_event(self, **kwargs):

            super().create_event(**kwargs)

            raise SimulatedProcessCrash()

    provider = CrashingProvider(path)

    with pytest.raises(SimulatedProcessCrash):

        dispatch(execution_id, provider)

    record = get_execution(execution_id)

    restarted_provider = (
        SimulatedCalendarProvider(path)
    )

    event = restarted_provider.get_event(
        document.document_id
    )

    assert record.status == "dispatching"
    assert record.claim_token is not None
    assert record.lease_expires_at is not None
    assert record.external_event_id is None

    assert event is not None
    assert event.operation_id == execution_id

    assert restarted_provider.count_events() == 1


def test_unknown_execution_rejected(tmp_path):

    provider = SimulatedCalendarProvider(
        tmp_path / "unknown.sqlite3"
    )

    with pytest.raises(ExecutionNotFoundError):

        dispatch(uuid4(), provider)

    assert provider.count_events() == 0
