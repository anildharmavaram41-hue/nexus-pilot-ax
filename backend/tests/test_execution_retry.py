import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest

from backend.app.database import get_session_factory
from backend.app.models import ActionAuthorization
from backend.app.providers.calendar_provider import (
    SimulatedCalendarProvider,
)
from backend.app.services.execution_retry import (
    MAX_DISPATCH_ATTEMPTS,
    retry_execution,
)
from backend.app.services.execution_worker import (
    ExecutionNotFoundError,
    claim_execution,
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
    dispatch,
    fixed_clock,
    get_execution,
    worker_context,
)
from backend.tests.test_execution_reconciliation import (
    create_uncertain_execution,
    expired_clock,
    reconcile,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


def retry(
    execution_id,
    provider,
    clock=fixed_clock,
):

    return retry_execution(
        factory=get_session_factory(),
        execution_id=execution_id,
        provider=provider,
        clock=clock,
    )


def test_missing_event_retried_successfully(
    worker_context,
):

    document, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    assert provider.count_events() == 0

    result = retry(
        execution_id,
        provider,
    )

    record = get_execution(execution_id)

    event = provider.get_event(
        document.document_id
    )

    assert result.status == "succeeded"
    assert result.lookup_attempted is True
    assert result.dispatch_attempted is True
    assert result.outcome_recorded is True

    assert record.attempt_count == 2

    assert event is not None
    assert event.operation_id == execution_id

    assert record.external_event_id == (
        event.external_event_id
    )

    assert record.claim_token is None
    assert record.lease_expires_at is None

    assert provider.count_events() == 1


def test_existing_event_recovered_without_retry(
    worker_context,
):

    _, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context
    )

    result = retry(
        execution_id,
        provider,
    )

    assert result.status == "succeeded"

    assert result.lookup_attempted is True
    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).attempt_count == 1

    assert provider.count_events() == 1


def test_lookup_timeout_prevents_retry(
    worker_context,
):

    _, _, _, provider, path = worker_context

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    unavailable = SimulatedCalendarProvider(
        path,
        lookup_timeout=True,
    )

    result = retry(
        execution_id,
        unavailable,
    )

    assert result.status == "uncertain"
    assert result.dispatch_attempted is False

    record = get_execution(execution_id)

    assert record.attempt_count == 1

    assert record.last_error_code == (
        "reconciliation_lookup_timeout"
    )

    assert provider.count_events() == 0


def test_superseded_execution_cannot_retry(
    worker_context,
):

    document, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    revise_document(document)

    result = retry(
        execution_id,
        provider,
    )

    record = get_execution(execution_id)

    assert result.status == "uncertain"

    assert result.dispatch_attempted is False

    assert record.last_error_code == (
        "retry_stale_source"
    )

    assert record.attempt_count == 1

    assert provider.count_events() == 0


def test_expired_event_cannot_retry(
    worker_context,
):

    _, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    result = retry(
        execution_id,
        provider,
        clock=lambda: (
            REFERENCE_NOW + timedelta(days=30)
        ),
    )

    assert result.status == "uncertain"

    assert result.dispatch_attempted is False

    record = get_execution(execution_id)

    assert record.last_error_code == (
        "retry_invalid_or_expired_event"
    )

    assert record.attempt_count == 1

    assert provider.count_events() == 0


def test_retry_budget_is_enforced(
    worker_context,
):

    _, _, _, provider, path = worker_context

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    failing_provider = SimulatedCalendarProvider(
        path,
        failure_mode="timeout_before_create",
    )

    for _ in range(
        MAX_DISPATCH_ATTEMPTS - 1
    ):

        result = retry(
            execution_id,
            failing_provider,
        )

        assert result.status == "uncertain"
        assert result.dispatch_attempted is True

    blocked = retry(
        execution_id,
        provider,
    )

    record = get_execution(execution_id)

    assert blocked.status == "uncertain"

    assert blocked.dispatch_attempted is False

    assert record.attempt_count == (
        MAX_DISPATCH_ATTEMPTS
    )

    assert record.last_error_code == (
        "retry_budget_exhausted"
    )

    assert provider.count_events() == 0


def test_exhausted_budget_allows_late_recovery(
    worker_context,
):

    _, _, execution_id, provider, path = (
        worker_context
    )

    first = claim_execution(
        get_session_factory(),
        execution_id,
        clock=fixed_clock,
    )

    original_claim = first.claim

    assert original_claim is not None

    failing_provider = SimulatedCalendarProvider(
        path,
        failure_mode="timeout_before_create",
    )

    for _ in range(
        MAX_DISPATCH_ATTEMPTS - 1
    ):

        result = retry(
            execution_id,
            failing_provider,
            clock=expired_clock,
        )

        assert result.dispatch_attempted is True

    blocked = retry(
        execution_id,
        provider,
        clock=expired_clock,
    )

    assert blocked.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == (
        "retry_budget_exhausted"
    )

    # The original delayed operation completes
    # after the retry budget is exhausted.

    event = provider.create_event(
        event_key=(
            original_claim.calendar_event_key
        ),
        operation_id=execution_id,
        details=original_claim.details,
    )

    recovered = reconcile(
        execution_id,
        provider,
        clock=expired_clock,
    )

    assert recovered.status == "succeeded"

    record = get_execution(execution_id)

    assert record.external_event_id == (
        event.external_event_id
    )

    assert record.attempt_count == (
        MAX_DISPATCH_ATTEMPTS
    )

    assert provider.count_events() == 1


def test_retry_rejection_preserves_uncertainty(
    worker_context,
):

    _, _, _, provider, path = worker_context

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    rejecting_provider = SimulatedCalendarProvider(
        path,
        failure_mode="reject",
    )

    result = retry(
        execution_id,
        rejecting_provider,
    )

    assert result.status == "uncertain"

    assert result.dispatch_attempted is True

    record = get_execution(execution_id)

    assert record.attempt_count == 2

    assert record.last_error_code == (
        "retry_provider_rejected"
    )

    assert provider.count_events() == 0


def test_concurrent_retry_workers_dispatch_once(
    worker_context,
):

    _, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    barrier = Barrier(2)

    def worker():

        barrier.wait(timeout=10)

        return retry(
            execution_id,
            provider,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:

        first = pool.submit(worker)
        second = pool.submit(worker)

        results = [
            first.result(timeout=30),
            second.result(timeout=30),
        ]

    assert sum(
        result.dispatch_attempted
        for result in results
    ) == 1

    record = get_execution(execution_id)

    assert record.status == "succeeded"
    assert record.attempt_count == 2

    assert provider.count_events() == 1


def test_late_original_request_does_not_duplicate(
    worker_context,
):

    _, _, execution_id, provider, path = (
        worker_context
    )

    result = claim_execution(
        get_session_factory(),
        execution_id,
        clock=fixed_clock,
    )

    original_claim = result.claim

    assert original_claim is not None

    class LateCompletionProvider(
        SimulatedCalendarProvider
    ):

        def get_event(self, event_key):

            existing = super().get_event(
                event_key
            )

            if existing is None:

                # Original request completes after
                # the reconciliation read.

                super().create_event(
                    event_key=event_key,
                    operation_id=execution_id,
                    details=original_claim.details,
                )

            return existing

    late_provider = LateCompletionProvider(
        path
    )

    recovered = retry(
        execution_id,
        late_provider,
        clock=expired_clock,
    )

    assert recovered.status == "succeeded"

    assert recovered.dispatch_attempted is True

    assert provider.count_events() == 1

    assert get_execution(
        execution_id
    ).attempt_count == 2


def test_revision_during_lookup_blocks_retry(
    worker_context,
):

    document, _, _, provider, path = (
        worker_context
    )

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    class RevisingProvider(
        SimulatedCalendarProvider
    ):

        def get_event(self, event_key):

            existing = super().get_event(
                event_key
            )

            revise_document(document)

            return existing

    revising_provider = RevisingProvider(
        path
    )

    result = retry(
        execution_id,
        revising_provider,
    )

    assert result.status == "uncertain"

    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == (
        "retry_stale_source"
    )

    assert provider.count_events() == 0


def test_modified_authorization_during_lookup(
    worker_context,
):

    _, _, _, provider, path = worker_context

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    authorization_id = get_execution(
        execution_id
    ).authorization_id

    class TamperingProvider(
        SimulatedCalendarProvider
    ):

        def get_event(self, event_key):

            existing = super().get_event(
                event_key
            )

            with get_session_factory().begin() as session:

                authorization = session.get(
                    ActionAuthorization,
                    authorization_id,
                )

                authorization.proposal_sha256 = (
                    "0" * 64
                )

            return existing

    result = retry(
        execution_id,
        TamperingProvider(path),
    )

    assert result.status == "needs_review"

    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == (
        "retry_integrity_error"
    )

    assert provider.count_events() == 0


def test_active_dispatch_claim_not_retried(
    worker_context,
):

    _, _, execution_id, provider, _ = (
        worker_context
    )

    claim = claim_execution(
        get_session_factory(),
        execution_id,
        clock=fixed_clock,
    )

    assert claim.claim is not None

    result = retry(
        execution_id,
        provider,
    )

    assert result.status == "dispatching"

    assert result.lookup_attempted is False
    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).attempt_count == 1

    assert provider.count_events() == 0


def test_completed_execution_not_retried(
    worker_context,
):

    _, _, execution_id, provider, _ = (
        worker_context
    )

    completed = dispatch(
        execution_id,
        provider,
    )

    assert completed.status == "succeeded"

    result = retry(
        execution_id,
        provider,
    )

    assert result.status == "succeeded"

    assert result.lookup_attempted is False
    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).attempt_count == 1

    assert provider.count_events() == 1


def test_unknown_execution_rejected(tmp_path):

    provider = SimulatedCalendarProvider(
        tmp_path / "unknown_retry.sqlite3"
    )

    with pytest.raises(ExecutionNotFoundError):

        retry(
            uuid4(),
            provider,
        )

    assert provider.count_events() == 0
