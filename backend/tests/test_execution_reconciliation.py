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
from backend.app.services.execution_reconciliation import (
    claim_reconciliation,
    finalize_reconciliation,
    reconcile_execution,
)
from backend.app.services.execution_worker import (
    ExecutionNotFoundError,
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
    dispatch,
    fixed_clock,
    get_execution,
    worker_context,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


def reconcile(
    execution_id,
    provider,
    clock=fixed_clock,
):

    return reconcile_execution(
        factory=get_session_factory(),
        execution_id=execution_id,
        provider=provider,
        clock=clock,
    )


def create_uncertain_execution(
    context,
    failure_mode="timeout_after_create",
):

    _, _, execution_id, _, path = context

    provider = SimulatedCalendarProvider(
        path,
        failure_mode=failure_mode,
    )

    outcome = dispatch(
        execution_id,
        provider,
    )

    assert outcome.status == "uncertain"

    return execution_id


def expired_clock():
    return REFERENCE_NOW + timedelta(
        seconds=120
    )


def test_timeout_after_creation_reconciled(
    worker_context,
):

    document, _, _, _, path = worker_context

    execution_id = create_uncertain_execution(
        worker_context
    )

    provider = SimulatedCalendarProvider(path)

    event = provider.get_event(
        document.document_id
    )

    result = reconcile(
        execution_id,
        provider,
    )

    record = get_execution(execution_id)

    assert result.status == "succeeded"
    assert result.lookup_attempted is True
    assert result.outcome_recorded is True

    assert record.external_event_id == (
        event.external_event_id
    )

    assert record.attempt_count == 1

    assert record.claim_token is None
    assert record.lease_expires_at is None
    assert record.last_error_code is None

    assert provider.count_events() == 1


def test_timeout_before_creation_remains_uncertain(
    worker_context,
):

    _, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    result = reconcile(
        execution_id,
        provider,
    )

    record = get_execution(execution_id)

    assert result.status == "uncertain"

    assert record.last_error_code == (
        "external_event_not_found"
    )

    assert record.attempt_count == 1
    assert record.claim_token is None

    assert provider.count_events() == 0


def test_lookup_timeout_preserves_uncertainty(
    worker_context,
):

    _, _, _, provider, path = worker_context

    execution_id = create_uncertain_execution(
        worker_context
    )

    unavailable = SimulatedCalendarProvider(
        path,
        lookup_timeout=True,
    )

    result = reconcile(
        execution_id,
        unavailable,
    )

    assert result.status == "uncertain"

    record = get_execution(execution_id)

    assert record.last_error_code == (
        "reconciliation_lookup_timeout"
    )

    assert record.external_event_id is None

    assert provider.count_events() == 1


def test_external_modification_requires_review(
    worker_context,
):

    document, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context
    )

    event = provider.get_event(
        document.document_id
    )

    provider.simulate_external_edit(
        document.document_id,
        replace(
            event.details,
            title="Externally modified interview",
        ),
    )

    result = reconcile(
        execution_id,
        provider,
    )

    assert result.status == "needs_review"

    record = get_execution(execution_id)

    assert record.last_error_code == (
        "external_event_conflict"
    )

    assert record.external_event_id is None

    current = provider.get_event(
        document.document_id
    )

    assert current.revision == 2

    assert provider.count_events() == 1


def test_conflicting_operation_requires_review(
    worker_context,
):

    document, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context,
        failure_mode="timeout_before_create",
    )

    _, claim = claim_reconciliation(
        get_session_factory(),
        execution_id,
        clock=fixed_clock,
    )

    assert claim is not None

    provider.create_event(
        event_key=document.document_id,
        operation_id=uuid4(),
        details=claim.details,
    )

    result = reconcile(
        execution_id,
        provider,
        clock=expired_clock,
    )

    assert result.status == "needs_review"

    assert provider.count_events() == 1


def test_active_dispatch_lease_not_interrupted(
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

    assert result.claim is not None

    outcome = reconcile(
        execution_id,
        provider,
    )

    assert outcome.status == "dispatching"
    assert outcome.lookup_attempted is False

    record = get_execution(execution_id)

    assert record.claim_token == (
        result.claim.claim_token
    )


def test_crash_after_creation_is_recovered(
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

    claim = result.claim

    assert claim is not None

    event = provider.create_event(
        event_key=claim.calendar_event_key,
        operation_id=claim.execution_id,
        details=claim.details,
    )

    # Do not finalize the dispatch.
    # Model interruption after external commit.

    restarted_provider = (
        SimulatedCalendarProvider(path)
    )

    recovered = reconcile(
        execution_id,
        restarted_provider,
        clock=expired_clock,
    )

    assert recovered.status == "succeeded"

    record = get_execution(execution_id)

    assert record.external_event_id == (
        event.external_event_id
    )

    assert record.attempt_count == 1

    assert restarted_provider.count_events() == 1

    obsolete_result = finalize_dispatch(
        get_session_factory(),
        claim,
        status="failed",
        error_code="obsolete_worker",
        clock=expired_clock,
    )

    assert obsolete_result.outcome_recorded is False

    assert get_execution(
        execution_id
    ).status == "succeeded"


def test_abandoned_reconciliation_claim_recovered(
    worker_context,
):

    _, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context
    )

    status, original_claim = (
        claim_reconciliation(
            get_session_factory(),
            execution_id,
            clock=fixed_clock,
        )
    )

    assert status == "reconciling"
    assert original_claim is not None

    active = reconcile(
        execution_id,
        provider,
    )

    assert active.lookup_attempted is False

    recovered = reconcile(
        execution_id,
        provider,
        clock=expired_clock,
    )

    assert recovered.status == "succeeded"

    obsolete_result = finalize_reconciliation(
        get_session_factory(),
        original_claim,
        status="uncertain",
        error_code="obsolete_recovery_worker",
        clock=expired_clock,
    )

    assert obsolete_result.outcome_recorded is False

    assert get_execution(
        execution_id
    ).status == "succeeded"


def test_superseded_execution_can_be_reconciled(
    worker_context,
):

    document, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context
    )

    revise_document(document)

    result = reconcile(
        execution_id,
        provider,
    )

    assert result.status == "succeeded"

    assert get_execution(
        execution_id
    ).attempt_count == 1

    assert provider.count_events() == 1


def test_historical_event_can_be_reconciled_after_date(
    worker_context,
):

    _, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context
    )

    result = reconcile(
        execution_id,
        provider,
        clock=lambda: (
            REFERENCE_NOW + timedelta(days=30)
        ),
    )

    assert result.status == "succeeded"

    assert provider.count_events() == 1


def test_modified_authorization_blocks_reconciliation(
    worker_context,
):

    _, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context
    )

    with get_session_factory().begin() as session:

        execution = session.get(
            ActionExecution,
            execution_id,
        )

        authorization = session.get(
            ActionAuthorization,
            execution.authorization_id,
        )

        authorization.proposal_sha256 = (
            "0" * 64
        )

    result = reconcile(
        execution_id,
        provider,
    )

    assert result.status == "needs_review"

    assert result.lookup_attempted is False

    assert get_execution(
        execution_id
    ).last_error_code == (
        "historical_integrity_error"
    )


def test_repeated_reconciliation_is_idempotent(
    worker_context,
):

    _, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context
    )

    first = reconcile(
        execution_id,
        provider,
    )

    second = reconcile(
        execution_id,
        provider,
    )

    assert first.status == "succeeded"

    assert second.status == "succeeded"

    assert second.lookup_attempted is False

    assert provider.count_events() == 1


def test_concurrent_reconciliation_workers(
    worker_context,
):

    _, _, _, provider, _ = worker_context

    execution_id = create_uncertain_execution(
        worker_context
    )

    barrier = Barrier(2)

    def worker():

        barrier.wait(timeout=10)

        return reconcile(
            execution_id,
            provider,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:

        first_future = pool.submit(worker)
        second_future = pool.submit(worker)

        results = [
            first_future.result(timeout=30),
            second_future.result(timeout=30),
        ]

    assert sum(
        result.lookup_attempted
        for result in results
    ) == 1

    assert get_execution(
        execution_id
    ).status == "succeeded"

    assert provider.count_events() == 1


def test_late_external_creation_can_be_recovered(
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

    missing = reconcile(
        execution_id,
        provider,
        clock=expired_clock,
    )

    assert missing.status == "uncertain"

    assert provider.count_events() == 0

    # Model a delayed request completing after
    # its original worker lease has expired.

    provider.create_event(
        event_key=claim.calendar_event_key,
        operation_id=claim.execution_id,
        details=claim.details,
    )

    recovered = reconcile(
        execution_id,
        provider,
        clock=expired_clock,
    )

    assert recovered.status == "succeeded"

    assert get_execution(
        execution_id
    ).attempt_count == 1

    assert provider.count_events() == 1


def test_unknown_execution_rejected(tmp_path):

    provider = SimulatedCalendarProvider(
        tmp_path / "unknown_recovery.sqlite3"
    )

    with pytest.raises(ExecutionNotFoundError):

        reconcile(
            uuid4(),
            provider,
        )

    assert provider.count_events() == 0
