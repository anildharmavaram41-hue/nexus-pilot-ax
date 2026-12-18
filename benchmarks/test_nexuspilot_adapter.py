import json
import os

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from backend.app.services.action_persistence import (
    StaleSourceVersionError,
)

from backend.app.services.action_execution import (
    ExecutionAuthorizationError,
)

from backend.app.services.extraction_service import (
    EvidenceValidationError,
)

from benchmarks.runtime import (
    APPLICATION_TABLES,
    BenchmarkIsolationError,
    open_benchmark_database,
    verify_empty_database,
)

from benchmarks.trial_state import (
    isolated_trial,
    require_empty_state,
)


REFERENCE_NOW = datetime(
    2026, 12, 17,
    tzinfo=timezone.utc,
)

SOURCE = (
    "Technical interview scheduled for "
    "January 25, 2027 at 2:30 PM Asia/Kolkata."
)

REVISED_SOURCE = SOURCE.replace(
    "January 25, 2027",
    "January 28, 2027",
)


def clock():
    return REFERENCE_NOW


def model_output(
    source=SOURCE,
    date_text="January 25, 2027",
):
    return json.dumps({
        "state": "candidate",
        "title": "Technical interview",
        "date_text": date_text,
        "time_text": "2:30 PM",
        "timezone_text": "Asia/Kolkata",
        "evidence": source,
    })


@pytest.fixture(scope="module")
def factory():

    if os.environ.get("RUN_BENCHMARK_DB_TESTS") != "1":
        pytest.skip(
            "Live benchmark database tests are disabled."
        )

    password = os.environ.get(
        "NEXUSPILOT_BENCHMARK_PASSWORD",
    )

    if not password:
        pytest.fail(
            "Explicit benchmark password is required."
        )

    with open_benchmark_database(password) as session_factory:

        verify_empty_database(session_factory)

        yield session_factory

        verify_empty_database(session_factory)


@pytest.fixture
def trial(factory):

    with isolated_trial(
        factory=factory,
        clock=clock,
    ) as context:

        yield context

    verify_empty_database(factory)


def prepare_original(trial):

    source = trial.adapter.ingest(
        source_name="interview.txt",
        content=SOURCE,
    )

    extraction_id = trial.adapter.extract(
        document_version_id=source.version_id,
        source_content=SOURCE,
        model_output=model_output(),
    )

    proposal = trial.adapter.prepare(
        extraction_id=extraction_id,
    )

    return source, proposal


def enqueue_original(trial):

    source, proposal = prepare_original(trial)

    authorization = trial.adapter.authorize(
        proposal,
        approved=True,
    )

    assert authorization.decision == "approved"

    queued = trial.adapter.enqueue(
        proposal_id=proposal.proposal_id,
    )

    return source, proposal, queued


def test_accepts_empty_trial_state():

    connection = MagicMock()

    connection.execute.return_value.scalar_one.return_value = 0

    require_empty_state(connection)

    assert connection.execute.call_count == len(
        APPLICATION_TABLES
    )


def test_refuses_populated_trial_state():

    connection = MagicMock()

    counts = [
        1 if table == "documents" else 0
        for table in APPLICATION_TABLES
    ]

    connection.execute.return_value.scalar_one.side_effect = (
        counts
    )

    with pytest.raises(
        BenchmarkIsolationError,
        match="Automatic entry cleanup refused",
    ):
        require_empty_state(connection)

    statements = [
        str(call.args[0])
        for call in connection.execute.call_args_list
    ]

    assert all(
        statement.startswith("SELECT COUNT(*)")
        for statement in statements
    )


def test_trial_lock_and_exception_cleanup(factory):

    class ControlledError(RuntimeError):
        pass

    with pytest.raises(ControlledError):

        with isolated_trial(
            factory=factory,
            clock=clock,
        ) as context:

            path = context.provider.database_path

            context.adapter.ingest(
                source_name="cleanup-test.txt",
                content=SOURCE,
            )

            with pytest.raises(
                BenchmarkIsolationError,
                match="Another benchmark trial is active",
            ):

                with isolated_trial(
                    factory=factory,
                    clock=clock,
                ):
                    pytest.fail(
                        "Overlapping trial was allowed."
                    )

            raise ControlledError(
                "Synthetic trial exception."
            )

    assert not path.exists()

    verify_empty_database(factory)


def test_complete_create_and_repeated_dispatch(trial):

    source, proposal, queued = enqueue_original(trial)

    result = trial.adapter.dispatch(
        execution_id=queued.execution_id,
    )

    assert result.status == "succeeded"
    assert result.attempted is True
    assert result.outcome_recorded is True

    record = trial.adapter.read_execution(
        queued.execution_id,
    )

    assert record.status == "succeeded"
    assert record.attempt_count == 1
    assert record.document_version_id == source.version_id
    assert record.proposal_sha256 == proposal.proposal_sha256

    event = trial.provider.get_event(
        source.document_id,
    )

    assert event is not None
    assert event.external_event_id == record.external_event_id
    assert event.operation_id == queued.execution_id
    assert event.revision == 1

    assert event.details.utc_start == (
        "2027-01-25T09:00:00+00:00"
    )

    assert event.details.utc_end == (
        "2027-01-25T09:30:00+00:00"
    )

    repeated = trial.adapter.dispatch(
        execution_id=queued.execution_id,
    )

    assert repeated.status == "succeeded"
    assert repeated.attempted is False

    assert trial.provider.count_events() == 1
    assert trial.provider.count_operations() == 1


def test_unsupported_evidence_is_rejected(trial):

    source = trial.adapter.ingest(
        source_name="unsupported-evidence.txt",
        content=SOURCE,
    )

    with pytest.raises(
        EvidenceValidationError,
        match="Unsupported extracted field",
    ):

        trial.adapter.extract(
            document_version_id=source.version_id,
            source_content=SOURCE,
            model_output=model_output(
                date_text="January 30, 2027",
            ),
        )

    assert trial.provider.count_events() == 0
    assert trial.provider.count_operations() == 0


def test_rejected_proposal_cannot_be_enqueued(trial):

    _, proposal = prepare_original(trial)

    authorization = trial.adapter.authorize(
        proposal,
        approved=False,
    )

    assert authorization.decision == "rejected"

    with pytest.raises(ExecutionAuthorizationError):

        trial.adapter.enqueue(
            proposal_id=proposal.proposal_id,
        )

    assert trial.provider.count_events() == 0
    assert trial.provider.count_operations() == 0


def test_source_revision_invalidates_approval(trial):

    source, proposal = prepare_original(trial)

    trial.adapter.authorize(
        proposal,
        approved=True,
    )

    revised = trial.adapter.revise(
        document_id=source.document_id,
        content=REVISED_SOURCE,
    )

    assert revised.document_id == source.document_id
    assert revised.version_number == 2
    assert revised.version_id != source.version_id

    with pytest.raises(StaleSourceVersionError):

        trial.adapter.enqueue(
            proposal_id=proposal.proposal_id,
        )

    assert trial.provider.count_events() == 0
    assert trial.provider.count_operations() == 0


@pytest.mark.parametrize(
    "failure_mode,initial_count",
    [
        ("timeout_before_create", 0),
        ("timeout_after_create", 1),
    ],
)
def test_timeout_recovery(
    trial,
    failure_mode,
    initial_count,
):

    source, _, queued = enqueue_original(trial)

    trial.provider.failure_mode = failure_mode

    initial = trial.adapter.dispatch(
        execution_id=queued.execution_id,
    )

    assert initial.status == "uncertain"
    assert initial.attempted is True

    assert trial.provider.count_events() == initial_count

    trial.provider.failure_mode = "normal"

    if failure_mode == "timeout_before_create":

        recovered = trial.adapter.retry(
            execution_id=queued.execution_id,
        )

        assert recovered.lookup_attempted is True
        assert recovered.dispatch_attempted is True

        expected_attempts = 2

    else:

        recovered = trial.adapter.reconcile(
            execution_id=queued.execution_id,
        )

        assert recovered.lookup_attempted is True

        expected_attempts = 1

    assert recovered.status == "succeeded"

    record = trial.adapter.read_execution(
        queued.execution_id,
    )

    assert record.attempt_count == expected_attempts

    event = trial.provider.get_event(
        source.document_id,
    )

    assert event is not None
    assert event.operation_id == queued.execution_id
    assert event.external_event_id == record.external_event_id

    assert trial.provider.count_events() == 1
    assert trial.provider.count_operations() == 1


def test_revised_source_updates_existing_event(trial):

    source, _, queued = enqueue_original(trial)

    original_result = trial.adapter.dispatch(
        execution_id=queued.execution_id,
    )

    assert original_result.status == "succeeded"

    original_event = trial.provider.get_event(
        source.document_id,
    )

    assert original_event is not None

    revised = trial.adapter.revise(
        document_id=source.document_id,
        content=REVISED_SOURCE,
    )

    extraction_id = trial.adapter.extract(
        document_version_id=revised.version_id,
        source_content=REVISED_SOURCE,
        model_output=model_output(
            source=REVISED_SOURCE,
            date_text="January 28, 2027",
        ),
    )

    proposal = trial.adapter.prepare(
        extraction_id=extraction_id,
        action_type="update",
    )

    trial.adapter.authorize(
        proposal,
        approved=True,
    )

    queued_update = trial.adapter.enqueue(
        proposal_id=proposal.proposal_id,
        action_type="update",
    )

    result = trial.adapter.dispatch(
        execution_id=queued_update.execution_id,
        action_type="update",
    )

    assert result.status == "succeeded"

    updated_event = trial.provider.get_event(
        source.document_id,
    )

    assert updated_event is not None

    assert updated_event.external_event_id == (
        original_event.external_event_id
    )

    assert updated_event.revision == 2

    assert updated_event.operation_id == (
        queued_update.execution_id
    )

    assert updated_event.details.utc_start == (
        "2027-01-28T09:00:00+00:00"
    )

    assert trial.provider.count_events() == 1
    assert trial.provider.count_operations() == 2
