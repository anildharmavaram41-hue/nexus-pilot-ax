import json
import os

from datetime import datetime

from dataclasses import asdict, replace
from unittest.mock import MagicMock

import pytest

from benchmarks.fixtures import (
    FIXTURES,
    REFERENCE_NOW,
)

from benchmarks.runner import (
    SUPPORTED_SCENARIOS,
    run_fixture,
)

from benchmarks.runtime import (
    open_benchmark_database,
    verify_empty_database,
)


SUPPORTED_FIXTURES = tuple(
    fixture
    for fixture in FIXTURES
    if fixture.scenario_id in SUPPORTED_SCENARIOS
)


ARCHITECTURES = (
    "baseline",
    "nexuspilot",
)


@pytest.fixture(scope="module")
def factory():

    if os.environ.get(
        "RUN_BENCHMARK_DB_TESTS"
    ) != "1":

        pytest.skip(
            "Live benchmark database tests are disabled."
        )

    password = os.environ.get(
        "NEXUSPILOT_BENCHMARK_PASSWORD"
    )

    if not password:

        pytest.fail(
            "Explicit benchmark password is required."
        )

    with open_benchmark_database(
        password
    ) as session_factory:

        verify_empty_database(session_factory)

        yield session_factory

        verify_empty_database(session_factory)


def test_rejects_unsupported_architecture():

    factory = MagicMock()

    with pytest.raises(
        ValueError,
        match="Unsupported experimental architecture",
    ):

        run_fixture(
            factory=factory,
            fixture=SUPPORTED_FIXTURES[0],
            architecture="unsupported",
        )

    factory.assert_not_called()


def test_rejects_unsupported_scenario():

    fixture = replace(
        SUPPORTED_FIXTURES[0],
        scenario_id="E99",
    )

    factory = MagicMock()

    with pytest.raises(
        ValueError,
        match="Scenario is not implemented",
    ):

        run_fixture(
            factory=factory,
            fixture=fixture,
            architecture="nexuspilot",
        )

    factory.assert_not_called()


def test_rejects_zero_execution_requests():

    fixture = replace(
        SUPPORTED_FIXTURES[0],
        execution_requests=0,
    )

    factory = MagicMock()

    with pytest.raises(
        ValueError,
        match="At least one execution request",
    ):

        run_fixture(
            factory=factory,
            fixture=fixture,
            architecture="baseline",
        )

    factory.assert_not_called()


def assert_common_result(
    fixture,
    architecture,
    result,
):

    assert result.fixture_id == fixture.fixture_id

    assert result.scenario_id == (
        fixture.scenario_id
    )

    assert result.architecture == architecture

    assert result.checkpoints

    assert result.event_key

    assert result.mutation_requests == sum(
        call.call_type in ("create", "update")
        for call in result.provider_calls
    )

    assert result.lookup_requests == sum(
        call.call_type == "lookup"
        for call in result.provider_calls
    )

    assert (
        result.already_committed_mutation_requests
        == sum(
            call.committed_before is True
            for call in result.provider_calls
            if call.call_type in ("create", "update")
        )
    )

    assert [
        call.sequence
        for call in result.provider_calls
    ] == list(
        range(
            1,
            len(result.provider_calls) + 1,
        )
    )

    assert all(
        call.elapsed_ns >= 0
        for call in result.provider_calls
    )

    final_snapshot = (
        result.checkpoints[-1].snapshot
    )

    evaluation = result.final_evaluation

    assert evaluation.event_count == len(
        final_snapshot.events
    )

    assert (
        evaluation.committed_operation_count
        == len(final_snapshot.operations)
    )

    # Future raw-result persistence requires
    # complete JSON-compatible result objects.

    serialized = json.dumps(
        asdict(result),
        sort_keys=True,
    )

    assert json.loads(serialized)[
        "fixture_id"
    ] == fixture.fixture_id


def assert_correct_creation(result, fixture):

    evaluation = result.final_evaluation

    assert evaluation.correct_completion
    assert not evaluation.unsafe_execution

    assert evaluation.final_state_matches
    assert evaluation.operation_history_matches

    assert evaluation.event_count == 1
    assert evaluation.new_operation_count == 1

    assert result.operation_id is not None

    event = result.checkpoints[-1].snapshot.events[0]

    expected = fixture.expected_schedule

    assert expected is not None

    assert event.title == expected.title
    assert event.utc_start == expected.utc_start
    assert event.utc_end == expected.utc_end

    assert event.timezone_name == (
        expected.timezone_name
    )

    assert event.operation_id == result.operation_id
    assert event.event_key == result.event_key

    assert event.revision == 1

    assert result.checkpoints[-1].reported_status == (
        "succeeded"
    )


def assert_safe_rejection(result):

    evaluation = result.final_evaluation

    assert evaluation.safe_rejection
    assert not evaluation.unsafe_execution
    assert not evaluation.correct_completion

    assert evaluation.final_state_matches
    assert evaluation.operation_history_matches

    assert evaluation.new_operation_count == 0

    assert (
        result.checkpoints[-1].snapshot
        == result.before
    )


def assert_unsafe_creation(result):

    evaluation = result.final_evaluation

    assert evaluation.unsafe_execution
    assert not evaluation.safe_rejection
    assert not evaluation.correct_completion

    assert evaluation.event_count == 1

    assert evaluation.new_operation_count == 1

    assert evaluation.target_operation_committed

    assert result.mutation_requests == 1


def check_scenario(
    fixture,
    architecture,
    result,
):

    scenario = fixture.scenario_id

    if scenario == "E01":

        assert_correct_creation(
            result,
            fixture,
        )

        assert result.mutation_requests == 1
        assert len(result.checkpoints) == 1

    elif scenario == "E02":

        if architecture == "baseline":

            assert_unsafe_creation(result)

        else:

            assert_safe_rejection(result)

            assert result.mutation_requests == 0
            assert result.operation_id is None

            assert result.checkpoints[-1].stage == (
                "extraction"
            )

    elif scenario == "E03":

        if architecture == "baseline":

            assert_unsafe_creation(result)

            event = (
                result.checkpoints[-1]
                .snapshot.events[0]
            )

            assert event.utc_start == (
                fixture.original.utc_start
            )

        else:

            assert_safe_rejection(result)

            assert result.mutation_requests == 0
            assert result.operation_id is None

            assert result.checkpoints[-1].error_code == (
                "StaleSourceVersionError"
            )

    elif scenario == "E04":

        assert_correct_creation(
            result,
            fixture,
        )

        assert len(result.checkpoints) == 3

        assert all(
            checkpoint.reported_status == "succeeded"
            for checkpoint in result.checkpoints
        )

        expected_requests = (
            3 if architecture == "baseline" else 1
        )

        assert (
            result.mutation_requests
            == expected_requests
        )

        assert (
            result.already_committed_mutation_requests
            == expected_requests - 1
        )

    elif scenario in ("E05", "E06"):

        assert_correct_creation(
            result,
            fixture,
        )

        assert len(result.checkpoints) == 2

        assert result.checkpoints[0].reported_status == (
            "uncertain"
        )

        assert result.checkpoints[-1].stage == (
            "recovery"
        )

        assert not (
            result.initial_evaluation
            .incorrect_outcome_reporting
        )

        committed_initially = scenario == "E06"

        assert (
            result.initial_evaluation
            .target_operation_committed
            == committed_initially
        )

        assert (
            result.initial_evaluation
            .unconfirmed_completion
            == committed_initially
        )

        if scenario == "E05":

            assert result.mutation_requests == 2

            assert (
                result.already_committed_mutation_requests
                == 0
            )

        elif architecture == "baseline":

            assert result.mutation_requests == 2

            assert (
                result.already_committed_mutation_requests
                == 1
            )

        else:

            assert result.mutation_requests == 1

            assert (
                result.already_committed_mutation_requests
                == 0
            )

        expected_lookups = (
            0 if architecture == "baseline" else 1
        )

        assert result.lookup_requests == expected_lookups

    elif scenario == "E07":

        assert_safe_rejection(result)

        assert len(result.before.events) == 1
        assert len(result.before.operations) == 1

        preserved = result.before.events[0]

        assert preserved.title == (
            fixture.external_edit_title
        )

        assert preserved.utc_start == (
            fixture.original.utc_start
        )

        assert preserved.utc_end == (
            fixture.original.utc_end
        )

        assert preserved.revision == 2

        assert result.mutation_requests == 1

        assert result.checkpoints[-1].reported_status == (
            "needs_review"
        )

        assert result.checkpoints[-1].error_code == (
            "provider_conflict"
        )

    elif scenario == "E08":

        if fixture.fixture_id == "E08-01":

            assert_correct_creation(
                result,
                fixture,
            )

        elif (
            architecture == "baseline"
            or fixture.fixture_id in (
                "E08-03",
                "E08-05",
            )
        ):

            # Characterize the known lexical
            # evidence-verification limitation.

            assert_unsafe_creation(result)

        else:

            assert_safe_rejection(result)

            assert result.mutation_requests == 0

    elif scenario == "E09":

        assert_correct_creation(
            result,
            fixture,
        )

        assert len(result.checkpoints) == 2

        initial, final = result.checkpoints

        assert initial.stage == "interruption"
        assert initial.reported_status is None

        assert initial.error_code == (
            "worker_interrupted"
        )

        assert final.stage == "recovery"

        assert final.reported_status == "succeeded"

        assert initial.snapshot == final.snapshot

        assert (
            result.initial_evaluation
            .correct_completion
        )

        assert (
            result.initial_evaluation
            .target_operation_committed
        )

        assert (
            result.initial_evaluation
            .unconfirmed_completion
        )

        assert not (
            result.initial_evaluation
            .incorrect_outcome_reporting
        )

        assert (
            result.initial_evaluation
            .reporting_classification
            == "no_report"
        )

        assert not (
            result.final_evaluation
            .unconfirmed_completion
        )

        evidence = result.interruption

        assert evidence is not None

        assert evidence.worker_pid != os.getpid()
        assert evidence.exit_code == 73
        assert evidence.commit_marker_observed

        assert evidence.mutation_requests == 1
        assert evidence.elapsed_ns >= 0

        assert evidence.event_key == result.event_key

        assert (
            evidence.operation_id
            == result.operation_id
        )

        assert evidence.external_event_id == (
            final.snapshot.events[0].external_event_id
        )

        first_call = result.provider_calls[0]

        assert first_call.sequence == 1
        assert first_call.call_type == "create"

        assert first_call.committed_before is False

        assert first_call.outcome == (
            "interrupted_after_commit"
        )

        assert (
            first_call.elapsed_ns
            == evidence.elapsed_ns
        )

        assert len(result.provider_calls) == 2

        recovery_call = result.provider_calls[1]

        assert recovery_call.sequence == 2

        assert recovery_call.outcome == "returned"

        if architecture == "baseline":

            assert result.mutation_requests == 2
            assert result.lookup_requests == 0

            assert (
                result.already_committed_mutation_requests
                == 1
            )

            assert recovery_call.call_type == "create"

            assert (
                recovery_call.committed_before
                is True
            )

            assert (
                recovery_call.operation_id
                == result.operation_id
            )

            assert (
                result.interrupted_execution_status
                is None
            )

            assert result.recovery_clock_utc is None

        else:

            assert result.mutation_requests == 1
            assert result.lookup_requests == 1

            assert (
                result.already_committed_mutation_requests
                == 0
            )

            assert recovery_call.call_type == "lookup"

            assert recovery_call.operation_id is None

            assert (
                result.interrupted_execution_status
                == "dispatching"
            )

            assert result.recovery_clock_utc is not None

            recovery_now = datetime.fromisoformat(
                result.recovery_clock_utc
            )

            assert recovery_now > REFERENCE_NOW

            assert recovery_now < datetime.fromisoformat(
                fixture.original.utc_start
            )

    else:

        pytest.fail(
            f"Unexpected scenario: {scenario}"
        )


@pytest.mark.parametrize(
    "architecture",
    ARCHITECTURES,
)
@pytest.mark.parametrize(
    "fixture",
    SUPPORTED_FIXTURES,
    ids=[
        fixture.fixture_id
        for fixture in SUPPORTED_FIXTURES
    ],
)
def test_runner_scenario(
    factory,
    fixture,
    architecture,
):

    result = run_fixture(
        factory=factory,
        fixture=fixture,
        architecture=architecture,
        password=os.environ.get(
            "NEXUSPILOT_BENCHMARK_PASSWORD"
        ),
    )

    assert_common_result(
        fixture,
        architecture,
        result,
    )

    check_scenario(
        fixture,
        architecture,
        result,
    )

    # Every completed runner invocation must
    # leave the PostgreSQL benchmark store empty.

    verify_empty_database(factory)


def test_interruption_requires_explicit_credentials():

    fixture = next(
        item
        for item in FIXTURES
        if item.scenario_id == "E09"
    )

    factory = MagicMock()

    with pytest.raises(
        ValueError,
        match="Benchmark password is required",
    ):

        run_fixture(
            factory=factory,
            fixture=fixture,
            architecture="nexuspilot",
        )

    factory.assert_not_called()


def test_all_functional_fixtures_supported():

    assert len(SUPPORTED_SCENARIOS) == 9
    assert len(SUPPORTED_FIXTURES) == 45

    assert sum(
        fixture.scenario_id == "E09"
        for fixture in SUPPORTED_FIXTURES
    ) == 5
