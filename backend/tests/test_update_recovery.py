import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier

import pytest

from backend.app.database import get_session_factory
from backend.app.providers.calendar_provider import (
    SimulatedCalendarProvider,
)
from backend.app.services.execution_reconciliation import (
    reconcile_update_execution,
)
from backend.app.services.execution_retry import (
    MAX_DISPATCH_ATTEMPTS,
    retry_update_execution,
)
from backend.app.services.execution_worker import (
    UPDATE_ACTION,
    claim_execution,
    finalize_dispatch,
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
    get_execution,
    worker_context,
)
from backend.tests.test_action_update import (
    update_proposal_context,
)
from backend.tests.test_update_authorization import (
    update_authorization_context,
)
from backend.tests.test_update_dispatch import (
    dispatch_update,
    queued_update_context,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


def recover(
    execution_id,
    provider,
    clock=fixed_clock,
):

    return reconcile_update_execution(
        factory=get_session_factory(),
        execution_id=execution_id,
        provider=provider,
        clock=clock,
    )


def retry_update(
    execution_id,
    provider,
    clock=fixed_clock,
):

    return retry_update_execution(
        factory=get_session_factory(),
        execution_id=execution_id,
        provider=provider,
        clock=clock,
    )


def expired_clock():

    return REFERENCE_NOW + timedelta(
        seconds=120
    )


def uncertain_update(
    context,
    failure_mode="timeout_after_update",
):

    _, _, provider, _, _, _, execution_id = (
        context
    )

    failing = SimulatedCalendarProvider(
        provider.database_path,
        failure_mode=failure_mode,
    )

    result = dispatch_update(
        execution_id,
        failing,
    )

    assert result.status == "uncertain"

    return execution_id


def revise_again(document):

    return revise_document(
        document,
        content=(
            "Your technical interview is scheduled "
            "for December 26, 2026 at 2:00 PM "
            "Asia/Kolkata."
        ),
    )


def test_timeout_after_update_recovered(
    queued_update_context,
):

    document, _, provider, original, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context
    )

    result = recover(
        execution_id,
        provider,
    )

    event = provider.get_event(
        document.document_id
    )

    record = get_execution(execution_id)

    assert result.status == "succeeded"
    assert result.lookup_attempted is True
    assert result.outcome_recorded is True

    assert record.attempt_count == 1

    assert record.external_event_id == (
        original.external_event_id
    )

    assert event.operation_id == execution_id
    assert event.revision == 2

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_unchanged_original_remains_uncertain(
    queued_update_context,
):

    document, _, provider, original, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context,
        "timeout_before_update",
    )

    result = recover(
        execution_id,
        provider,
    )

    assert result.status == "uncertain"

    record = get_execution(execution_id)

    assert record.last_error_code == (
        "update_not_confirmed"
    )

    assert record.attempt_count == 1

    assert provider.get_event(
        document.document_id
    ) == original

    assert provider.count_operations() == 1


def test_unchanged_event_retried_successfully(
    queued_update_context,
):

    document, _, provider, original, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context,
        "timeout_before_update",
    )

    result = retry_update(
        execution_id,
        provider,
    )

    assert result.status == "succeeded"
    assert result.dispatch_attempted is True

    event = provider.get_event(
        document.document_id
    )

    assert event.external_event_id == (
        original.external_event_id
    )

    assert event.operation_id == execution_id
    assert event.revision == 2

    assert get_execution(
        execution_id
    ).attempt_count == 2

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_completed_update_needs_no_retry(
    queued_update_context,
):

    _, _, provider, _, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context
    )

    result = retry_update(
        execution_id,
        provider,
    )

    assert result.status == "succeeded"
    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).attempt_count == 1

    assert provider.count_operations() == 2


def test_lookup_timeout_blocks_update_retry(
    queued_update_context,
):

    _, _, provider, _, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context,
        "timeout_before_update",
    )

    unavailable = SimulatedCalendarProvider(
        provider.database_path,
        lookup_timeout=True,
    )

    result = retry_update(
        execution_id,
        unavailable,
    )

    assert result.status == "uncertain"
    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == (
        "reconciliation_lookup_timeout"
    )

    assert provider.count_operations() == 1


def test_external_edit_blocks_update_retry(
    queued_update_context,
):

    document, _, provider, original, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context,
        "timeout_before_update",
    )

    edited = provider.simulate_external_edit(
        document.document_id,
        replace(
            original.details,
            title="User changed interview",
        ),
    )

    result = retry_update(
        execution_id,
        provider,
    )

    assert result.status == "needs_review"
    assert result.dispatch_attempted is False

    assert provider.get_event(
        document.document_id
    ) == edited

    assert provider.count_operations() == 1


def test_missing_event_blocks_update_retry(
    queued_update_context,
    tmp_path,
):

    _, _, provider, _, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context,
        "timeout_before_update",
    )

    empty = SimulatedCalendarProvider(
        tmp_path / "missing_event.sqlite3"
    )

    result = retry_update(
        execution_id,
        empty,
    )

    assert result.status == "needs_review"
    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == (
        "external_event_missing"
    )

    assert empty.count_events() == 0
    assert provider.count_operations() == 1


def test_superseded_update_success_can_be_recovered(
    queued_update_context,
):

    document, _, provider, _, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context
    )

    revise_again(document)

    result = recover(
        execution_id,
        provider,
    )

    assert result.status == "succeeded"

    assert get_execution(
        execution_id
    ).attempt_count == 1

    assert provider.count_operations() == 2


def test_superseded_update_cannot_retry(
    queued_update_context,
):

    document, _, provider, original, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context,
        "timeout_before_update",
    )

    revise_again(document)

    result = retry_update(
        execution_id,
        provider,
    )

    assert result.status == "uncertain"
    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == (
        "retry_stale_source"
    )

    assert provider.get_event(
        document.document_id
    ) == original


def test_expired_update_cannot_retry(
    queued_update_context,
):

    _, _, provider, _, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context,
        "timeout_before_update",
    )

    result = retry_update(
        execution_id,
        provider,
        clock=lambda: (
            REFERENCE_NOW + timedelta(days=30)
        ),
    )

    assert result.status == "uncertain"
    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == (
        "retry_invalid_or_expired_event"
    )

    assert provider.count_operations() == 1


def test_update_retry_budget_and_late_recovery(
    queued_update_context,
):

    _, _, provider, original, _, _, execution_id = (
        queued_update_context
    )

    first = claim_execution(
        get_session_factory(),
        execution_id,
        action_type=UPDATE_ACTION,
        clock=fixed_clock,
    )

    original_claim = first.claim

    assert original_claim is not None

    failing = SimulatedCalendarProvider(
        provider.database_path,
        failure_mode="timeout_before_update",
    )

    for _ in range(
        MAX_DISPATCH_ATTEMPTS - 1
    ):

        result = retry_update(
            execution_id,
            failing,
            clock=expired_clock,
        )

        assert result.dispatch_attempted is True
        assert result.status == "uncertain"

    blocked = retry_update(
        execution_id,
        provider,
        clock=expired_clock,
    )

    assert blocked.dispatch_attempted is False

    record = get_execution(execution_id)

    assert record.attempt_count == (
        MAX_DISPATCH_ATTEMPTS
    )

    assert record.last_error_code == (
        "retry_budget_exhausted"
    )

    assert provider.count_operations() == 1

    # Simulate delayed completion of the
    # original operation after budget exhaustion.

    event = provider.update_event(
        event_key=original_claim.calendar_event_key,
        operation_id=original_claim.execution_id,
        external_event_id=(
            original_claim.external_event_id
        ),
        expected_revision=(
            original_claim.expected_revision
        ),
        details=original_claim.details,
    )

    recovered = recover(
        execution_id,
        provider,
        clock=expired_clock,
    )

    assert recovered.status == "succeeded"

    assert event.external_event_id == (
        original.external_event_id
    )

    assert get_execution(
        execution_id
    ).attempt_count == MAX_DISPATCH_ATTEMPTS

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_abandoned_update_claim_recovered(
    queued_update_context,
):

    _, _, provider, _, _, _, execution_id = (
        queued_update_context
    )

    first = claim_execution(
        get_session_factory(),
        execution_id,
        action_type=UPDATE_ACTION,
        clock=fixed_clock,
    )

    claim = first.claim

    assert claim is not None

    event = provider.update_event(
        event_key=claim.calendar_event_key,
        operation_id=claim.execution_id,
        external_event_id=claim.external_event_id,
        expected_revision=claim.expected_revision,
        details=claim.details,
    )

    # External commit succeeded, but the
    # original worker never recorded its result.

    active = recover(
        execution_id,
        provider,
    )

    assert active.lookup_attempted is False

    recovered = recover(
        execution_id,
        provider,
        clock=expired_clock,
    )

    assert recovered.status == "succeeded"

    assert get_execution(
        execution_id
    ).external_event_id == (
        event.external_event_id
    )

    obsolete = finalize_dispatch(
        get_session_factory(),
        claim,
        status="failed",
        error_code="obsolete_worker",
        clock=expired_clock,
    )

    assert obsolete.outcome_recorded is False

    assert get_execution(
        execution_id
    ).status == "succeeded"


def test_concurrent_update_retry_workers(
    queued_update_context,
):

    _, _, provider, _, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context,
        "timeout_before_update",
    )

    barrier = Barrier(2)

    def worker():

        barrier.wait(timeout=10)

        return retry_update(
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
        result.dispatch_attempted
        for result in results
    ) == 1

    record = get_execution(execution_id)

    assert record.status == "succeeded"
    assert record.attempt_count == 2

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_revision_during_lookup_blocks_update_retry(
    queued_update_context,
):

    document, _, provider, original, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context,
        "timeout_before_update",
    )

    class RevisingProvider(
        SimulatedCalendarProvider
    ):

        def get_event(self, event_key):

            event = super().get_event(
                event_key
            )

            revise_again(document)

            return event

    result = retry_update(
        execution_id,
        RevisingProvider(
            provider.database_path
        ),
    )

    assert result.status == "uncertain"
    assert result.dispatch_attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == "retry_stale_source"

    assert provider.get_event(
        document.document_id
    ) == original


def test_late_update_completion_is_idempotent(
    queued_update_context,
):

    _, _, provider, _, _, _, execution_id = (
        queued_update_context
    )

    first = claim_execution(
        get_session_factory(),
        execution_id,
        action_type=UPDATE_ACTION,
        clock=fixed_clock,
    )

    claim = first.claim

    assert claim is not None

    class LateCompletionProvider(
        SimulatedCalendarProvider
    ):

        def get_event(self, event_key):

            existing = super().get_event(
                event_key
            )

            # Original request completes
            # immediately after the lookup.

            if existing.revision == (
                claim.expected_revision
            ):

                super().update_event(
                    event_key=event_key,
                    operation_id=claim.execution_id,
                    external_event_id=(
                        claim.external_event_id
                    ),
                    expected_revision=(
                        claim.expected_revision
                    ),
                    details=claim.details,
                )

            return existing

    result = retry_update(
        execution_id,
        LateCompletionProvider(
            provider.database_path
        ),
        clock=expired_clock,
    )

    assert result.status == "succeeded"
    assert result.dispatch_attempted is True

    event = provider.get_event(
        claim.calendar_event_key
    )

    assert event.revision == 2

    assert event.operation_id == execution_id

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_update_retry_rejection_preserves_uncertainty(
    queued_update_context,
):

    _, _, provider, _, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context,
        "timeout_before_update",
    )

    rejecting = SimulatedCalendarProvider(
        provider.database_path,
        failure_mode="reject",
    )

    result = retry_update(
        execution_id,
        rejecting,
    )

    assert result.status == "uncertain"
    assert result.dispatch_attempted is True

    record = get_execution(execution_id)

    assert record.attempt_count == 2

    assert record.last_error_code == (
        "retry_provider_rejected"
    )

    assert provider.count_operations() == 1


def test_historical_update_recovered_after_event_date(
    queued_update_context,
):

    _, _, provider, _, _, _, _ = (
        queued_update_context
    )

    execution_id = uncertain_update(
        queued_update_context
    )

    result = recover(
        execution_id,
        provider,
        clock=lambda: (
            REFERENCE_NOW + timedelta(days=30)
        ),
    )

    assert result.status == "succeeded"

    assert get_execution(
        execution_id
    ).attempt_count == 1

    assert provider.count_events() == 1
    assert provider.count_operations() == 2
