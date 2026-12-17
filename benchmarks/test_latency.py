import json

from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from benchmarks import latency
from benchmarks import latency_store

from benchmarks.latency import (
    LatencyTrial,
    LatencyBenchmarkError,
    build_latency_schedule,
    calculate_statistics,
    measure_workflow,
    run_latency_trial,
    summarize_latency,
)

from benchmarks.latency_store import (
    inspect_latency_run,
    pilot_latency_schedule,
    record_latency_pilot,
)

from benchmarks.result_store import TrialIdentity

from benchmarks.runtime import (
    isolated_calendar,
    verify_empty_database,
)

# Reuse the existing isolated live database
# fixture and its explicit credential checks.

from benchmarks.test_runner import factory


COMMIT = "dbce73fb653f4b072412d00722f319468c0b50dd"


def test_latency_schedule():

    schedule = build_latency_schedule()

    assert schedule == build_latency_schedule()
    assert len(schedule) == 70

    assert len({
        trial.trial_id
        for trial in schedule
    }) == 70

    assert all(
        trial.warmup
        for trial in schedule[:10]
    )

    assert not any(
        trial.warmup
        for trial in schedule[10:]
    )

    assert Counter(
        trial.identity.architecture
        for trial in schedule[10:]
    ) == {
        "baseline": 30,
        "nexuspilot": 30,
    }

    for index in range(0, 70, 2):

        first, second = schedule[index:index + 2]

        assert first.warmup == second.warmup

        assert (
            first.identity.fixture_id
            == second.identity.fixture_id
        )

        assert (
            first.identity.repetition
            == second.identity.repetition
        )

        assert {
            first.identity.architecture,
            second.identity.architecture,
        } == {
            "baseline",
            "nexuspilot",
        }


def test_latency_statistics():

    statistics = calculate_statistics(
        tuple(
            index * 1_000_000
            for index in range(1, 31)
        )
    )

    assert statistics.count == 30
    assert statistics.minimum_ms == 1.0
    assert statistics.maximum_ms == 30.0
    assert statistics.median_ms == 15.5
    assert statistics.p95_ms == 29.0


@pytest.mark.parametrize(
    "durations",
    [
        (),
        (-1,),
        (1.5,),
        (True,),
    ],
)
def test_invalid_duration_rejected(durations):

    with pytest.raises(ValueError):

        calculate_statistics(durations)


def test_single_duration():

    statistics = calculate_statistics(
        (2_000_000,)
    )

    assert statistics.count == 1

    assert statistics.median_ms == 2.0
    assert statistics.p95_ms == 2.0


def specification(
    architecture="baseline",
    warmup=False,
):

    return LatencyTrial(
        identity=TrialIdentity(
            fixture_id="E01-01",
            architecture=architecture,
            repetition=1,
        ),
        warmup=warmup,
    )


@pytest.fixture
def sample():

    with isolated_calendar() as provider:

        return measure_workflow(
            trial=SimpleNamespace(
                provider=provider,
            ),
            specification=specification(),
        )


def test_baseline_measurement(sample):

    assert sample.successful
    assert sample.elapsed_ns >= 0

    assert sample.elapsed_ms == (
        sample.elapsed_ns / 1_000_000
    )

    assert not sample.before.events
    assert len(sample.after.events) == 1

    assert len(sample.after.operations) == 1


def test_independent_verification_outside_timer(
    monkeypatch,
):

    observed = []

    real_inspect = latency.inspect_calendar

    real_evaluate = latency.evaluate_outcome

    def inspect(path):

        observed.append("inspect")

        return real_inspect(path)

    def evaluate(**kwargs):

        observed.append("evaluate")

        return real_evaluate(**kwargs)

    clock_values = iter(
        [100, 2_000_100]
    )

    def performance_clock():

        observed.append("clock")

        return next(clock_values)

    monkeypatch.setattr(
        latency,
        "inspect_calendar",
        inspect,
    )

    monkeypatch.setattr(
        latency,
        "evaluate_outcome",
        evaluate,
    )

    monkeypatch.setattr(
        latency,
        "perf_counter_ns",
        performance_clock,
    )

    with isolated_calendar() as provider:

        result = measure_workflow(
            trial=SimpleNamespace(
                provider=provider,
            ),
            specification=specification(),
        )

    assert result.elapsed_ms == 2.0

    assert observed == [
        "inspect",
        "clock",
        "clock",
        "inspect",
        "evaluate",
    ]


def test_warmup_excluded_from_statistics(sample):

    warmup = replace(
        sample,
        trial=specification(warmup=True),
        elapsed_ns=999_000_000,
    )

    measured = replace(
        sample,
        elapsed_ns=2_000_000,
    )

    summary = summarize_latency(
        (warmup, measured)
    )["baseline"]

    assert summary["warmup_trials"] == 1
    assert summary["measured_trials"] == 1

    assert (
        summary["statistics"].median_ms
        == 2.0
    )


def test_failed_measurement_blocks_statistics(sample):

    failed = replace(
        sample,
        reported_status="failed",
    )

    summary = summarize_latency(
        (failed,)
    )["baseline"]

    assert summary["unsuccessful_trials"] == 1

    assert summary["statistics"] is None


def test_failed_warmup_blocks_statistics(sample):

    warmup = replace(
        sample,
        trial=specification(warmup=True),
        reported_status="failed",
    )

    summary = summarize_latency(
        (warmup, sample)
    )["baseline"]

    assert summary["failed_warmup_trials"] == 1

    assert summary["statistics"] is None


def test_duplicate_sample_rejected(sample):

    with pytest.raises(
        LatencyBenchmarkError,
        match="Duplicate latency sample",
    ):

        summarize_latency(
            (sample, sample)
        )


def test_non_latency_fixture_rejected():

    invalid = LatencyTrial(
        identity=TrialIdentity(
            fixture_id="E02-01",
            architecture="baseline",
            repetition=1,
        ),
        warmup=False,
    )

    with isolated_calendar() as provider:

        with pytest.raises(
            LatencyBenchmarkError,
            match="valid scheduling fixture",
        ):

            measure_workflow(
                trial=SimpleNamespace(
                    provider=provider,
                ),
                specification=invalid,
            )


def test_pilot_schedule():

    schedule = pilot_latency_schedule()

    assert len(schedule) == 4

    assert all(
        trial.warmup
        for trial in schedule[:2]
    )

    assert not any(
        trial.warmup
        for trial in schedule[2:]
    )

    assert Counter(
        trial.identity.architecture
        for trial in schedule
    ) == {
        "baseline": 2,
        "nexuspilot": 2,
    }


@pytest.fixture
def recorded_pilot(
    tmp_path,
    monkeypatch,
):

    def synthetic_runner(
        *,
        factory,
        specification,
    ):

        # Exercise real baseline calendar processing
        # for each source fixture. The architecture
        # label is substituted ONLY for this mocked
        # persistence test, never for research results.

        baseline_trial = replace(
            specification,
            identity=replace(
                specification.identity,
                architecture="baseline",
            ),
        )

        with isolated_calendar() as provider:

            sample = measure_workflow(
                trial=SimpleNamespace(
                    provider=provider,
                ),
                specification=baseline_trial,
            )

        return replace(
            sample,
            trial=specification,
            elapsed_ns=2_000_000,
        )

    monkeypatch.setattr(
        latency_store,
        "verify_empty_database",
        lambda factory: None,
    )

    monkeypatch.setattr(
        latency_store,
        "run_latency_trial",
        synthetic_runner,
    )

    return record_latency_pilot(
        factory=MagicMock(),
        root=tmp_path,
        benchmark_commit=COMMIT,
        protocol="Synthetic latency test protocol\n",
        postgresql_version="test-version",
    )


def test_recorded_latency_roundtrip(
    recorded_pilot,
):

    summary = inspect_latency_run(
        recorded_pilot
    )

    assert summary["complete"]
    assert summary["run_type"] == "pilot"

    assert summary["planned_trials"] == 4
    assert summary["completed_trials"] == 4

    assert not summary["errors"]
    assert not summary["unfinished_trials"]
    assert not summary["not_started_trials"]

    for group in summary["statistics"].values():

        assert group["warmup_trials"] == 1
        assert group["measured_trials"] == 1

        assert (
            group["statistics"]["median_ms"]
            == 2.0
        )


def test_incomplete_latency_suppresses_statistics(
    recorded_pilot,
):

    (recorded_pilot / "closed.json").unlink()

    (
        recorded_pilot / "trial-004-terminal.json"
    ).unlink()

    summary = inspect_latency_run(
        recorded_pilot
    )

    assert not summary["complete"]
    assert summary["completed_trials"] == 3

    assert len(
        summary["unfinished_trials"]
    ) == 1

    assert summary["statistics"] is None


def test_inconsistent_latency_evaluation_rejected(
    recorded_pilot,
):

    path = (
        recorded_pilot / "trial-001-terminal.json"
    )

    record = json.loads(
        path.read_text()
    )

    record["sample"]["evaluation"][
        "correct_completion"
    ] = False

    path.write_text(
        json.dumps(record)
    )

    with pytest.raises(
        LatencyBenchmarkError,
        match="Latency outcome evaluation mismatch",
    ):

        inspect_latency_run(recorded_pilot)


def test_latency_harness_error_preserved(
    tmp_path,
    monkeypatch,
):

    def fail(**kwargs):

        raise RuntimeError(
            "Private synthetic diagnostic"
        )

    monkeypatch.setattr(
        latency_store,
        "verify_empty_database",
        lambda factory: None,
    )

    monkeypatch.setattr(
        latency_store,
        "run_latency_trial",
        fail,
    )

    with pytest.raises(
        LatencyBenchmarkError,
        match="Remaining trials were not executed",
    ):

        record_latency_pilot(
            factory=MagicMock(),
            root=tmp_path,
            benchmark_commit=COMMIT,
            protocol="Synthetic protocol\n",
            postgresql_version="test-version",
        )

    directory = next(tmp_path.iterdir())

    summary = inspect_latency_run(directory)

    assert not summary["complete"]

    assert len(summary["errors"]) == 1

    assert len(
        summary["not_started_trials"]
    ) == 3

    assert summary["statistics"] is None

    assert "Private synthetic diagnostic" not in (
        directory / "trial-001-terminal.json"
    ).read_text()


@pytest.mark.parametrize(
    "architecture",
    ["baseline", "nexuspilot"],
)
def test_live_latency_workflow(
    factory,
    architecture,
):

    sample = run_latency_trial(
        factory=factory,
        specification=specification(
            architecture=architecture,
        ),
    )

    assert sample.successful
    assert sample.elapsed_ns >= 0

    assert len(sample.after.events) == 1
    assert len(sample.after.operations) == 1

    verify_empty_database(factory)
