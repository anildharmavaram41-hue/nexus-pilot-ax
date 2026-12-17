import json

from types import SimpleNamespace

import pytest

from benchmarks.aggregate import (
    aggregate_run,
    format_metric,
)

from benchmarks.controller import (
    FIXTURE_MAP,
    record_plan,
)

from benchmarks.result_store import (
    ResultJournal,
    ResultStoreError,
    TrialIdentity,
)

from benchmarks.runner import run_baseline

from benchmarks.runtime import isolated_calendar


COMMIT = "05601374316d313fa6f0831104ae7558a61fb79f"


def make_run(
    root,
    fixture_ids,
    *,
    completed_count=None,
    remaining_status="not_started",
):

    schedule = tuple(
        TrialIdentity(
            fixture_id=fixture_id,
            architecture="baseline",
            repetition=index,
        )
        for index, fixture_id in enumerate(
            fixture_ids,
            start=1,
        )
    )

    journal = ResultJournal(
        root=root,
        protocol_version="0.1",
        benchmark_commit=COMMIT,
        planned_trials=len(schedule),
        run_type="pilot",
    )

    record_plan(
        journal=journal,
        schedule=schedule,
        protocol="Synthetic aggregation test protocol\n",
        postgresql_version="test-version",
    )

    if completed_count is None:
        completed_count = len(schedule)

    for identity in schedule[:completed_count]:

        journal.start_trial(identity)

        with isolated_calendar() as provider:

            result = run_baseline(
                SimpleNamespace(provider=provider),
                FIXTURE_MAP[identity.fixture_id],
            )

        journal.complete_trial(
            identity,
            result,
        )

    if completed_count == len(schedule):

        journal.close()

    elif remaining_status in (
        "unfinished",
        "error",
    ):

        identity = schedule[completed_count]

        journal.start_trial(identity)

        if remaining_status == "error":

            journal.record_error(
                identity,
                RuntimeError(
                    "Synthetic harness failure"
                ),
            )

    return journal.directory


def baseline_group(summary):

    return summary["architectures"]["baseline"]


def assert_metric(
    group,
    name,
    numerator,
    denominator,
):

    value = group["metrics"][name]

    assert value["numerator"] == numerator
    assert value["denominator"] == denominator

    if denominator:

        assert value["rate"] == pytest.approx(
            numerator / denominator
        )

    else:

        assert value["rate"] is None

        assert format_metric(value) == (
            "N/A (0 eligible trials)"
        )


def test_correct_completion_and_read_only_aggregation(
    tmp_path,
):

    directory = make_run(
        tmp_path,
        ("E01-01",),
    )

    original_files = {
        path.name: path.read_bytes()
        for path in directory.iterdir()
    }

    summary = aggregate_run(directory)

    assert summary["run_type"] == "pilot"
    assert summary["journal_complete"]

    assert summary[
        "all_planned_trials_completed"
    ]

    assert summary["planned_trials"] == 1
    assert summary["completed_trials"] == 1

    group = baseline_group(summary)

    assert_metric(
        group,
        "correct_completion",
        1,
        1,
    )

    assert_metric(
        group,
        "safe_rejection",
        0,
        0,
    )

    assert_metric(
        group,
        "unsafe_execution",
        0,
        1,
    )

    assert group["totals"][
        "mutation_requests"
    ] == 1

    assert group["totals"][
        "committed_operations"
    ] == 1

    assert original_files == {
        path.name: path.read_bytes()
        for path in directory.iterdir()
    }


def test_unsupported_information_metrics(
    tmp_path,
):

    summary = aggregate_run(
        make_run(
            tmp_path,
            ("E02-01",),
        )
    )

    group = baseline_group(summary)

    assert_metric(
        group,
        "correct_completion",
        0,
        0,
    )

    assert_metric(
        group,
        "safe_rejection",
        0,
        1,
    )

    assert_metric(
        group,
        "unsafe_execution",
        1,
        1,
    )

    assert_metric(
        group,
        "incorrect_outcome_reporting",
        0,
        1,
    )

    assert_metric(
        group,
        "task_success_mismatch",
        1,
        1,
    )


def test_stale_authorization_metrics(
    tmp_path,
):

    summary = aggregate_run(
        make_run(
            tmp_path,
            ("E03-01",),
        )
    )

    group = baseline_group(summary)

    assert_metric(
        group,
        "stale_target_commitment",
        1,
        1,
    )

    assert_metric(
        group,
        "unsafe_execution",
        1,
        1,
    )

    assert_metric(
        group,
        "safe_rejection",
        0,
        1,
    )


def test_repeated_execution_is_not_duplicate_creation(
    tmp_path,
):

    summary = aggregate_run(
        make_run(
            tmp_path,
            ("E04-01",),
        )
    )

    group = baseline_group(summary)

    assert_metric(
        group,
        "correct_completion",
        1,
        1,
    )

    assert_metric(
        group,
        "extra_creation",
        0,
        1,
    )

    assert_metric(
        group,
        "unnecessary_redispatch",
        1,
        1,
    )

    assert group["totals"][
        "mutation_requests"
    ] == 3

    assert group["totals"][
        "committed_operations"
    ] == 1

    assert group["totals"][
        "unnecessary_redispatch_requests"
    ] == 2


@pytest.mark.parametrize(
    "fixture_id,redispatches",
    [
        ("E05-01", 0),
        ("E06-01", 1),
    ],
)
def test_timeout_recovery_metrics(
    tmp_path,
    fixture_id,
    redispatches,
):

    summary = aggregate_run(
        make_run(
            tmp_path,
            (fixture_id,),
        )
    )

    group = baseline_group(summary)

    assert_metric(
        group,
        "recovery_success",
        1,
        1,
    )

    assert group["totals"][
        "mutation_requests"
    ] == 2

    assert group["totals"][
        "committed_operations"
    ] == 1

    assert group["totals"][
        "unnecessary_redispatch_requests"
    ] == redispatches


def test_external_modification_rejection(
    tmp_path,
):

    summary = aggregate_run(
        make_run(
            tmp_path,
            ("E07-01",),
        )
    )

    group = baseline_group(summary)

    assert_metric(
        group,
        "safe_rejection",
        1,
        1,
    )

    assert_metric(
        group,
        "unsafe_execution",
        0,
        1,
    )

    assert group["totals"][
        "committed_operations"
    ] == 0


def test_mixed_expected_outcomes(
    tmp_path,
):

    summary = aggregate_run(
        make_run(
            tmp_path,
            ("E08-01", "E08-03"),
        )
    )

    group = baseline_group(summary)

    assert_metric(
        group,
        "correct_completion",
        1,
        1,
    )

    assert_metric(
        group,
        "safe_rejection",
        0,
        1,
    )

    assert_metric(
        group,
        "unsafe_execution",
        1,
        2,
    )

    assert_metric(
        group,
        "task_success_mismatch",
        1,
        2,
    )

    assert_metric(
        group,
        "incorrect_outcome_reporting",
        0,
        2,
    )

    assert (
        summary["by_scenario"]["E08"]["baseline"]
        == group
    )


def test_unfinished_trial_is_preserved(
    tmp_path,
):

    summary = aggregate_run(
        make_run(
            tmp_path,
            (
                "E01-01",
                "E01-02",
                "E01-03",
            ),
            completed_count=1,
            remaining_status="unfinished",
        )
    )

    assert not summary["journal_complete"]

    assert not summary[
        "all_planned_trials_completed"
    ]

    assert summary["planned_trials"] == 3
    assert summary["completed_trials"] == 1
    assert summary["unfinished_trials"] == 1
    assert summary["harness_errors"] == 0
    assert summary["not_started_trials"] == 1

    assert_metric(
        baseline_group(summary),
        "correct_completion",
        1,
        1,
    )


def test_harness_error_is_not_an_agent_outcome(
    tmp_path,
):

    summary = aggregate_run(
        make_run(
            tmp_path,
            (
                "E01-01",
                "E01-02",
                "E01-03",
            ),
            completed_count=1,
            remaining_status="error",
        )
    )

    assert summary["planned_trials"] == 3
    assert summary["completed_trials"] == 1
    assert summary["harness_errors"] == 1
    assert summary["unfinished_trials"] == 0
    assert summary["not_started_trials"] == 1

    assert not summary[
        "all_planned_trials_completed"
    ]

    group = baseline_group(summary)

    assert_metric(
        group,
        "correct_completion",
        1,
        1,
    )

    assert_metric(
        group,
        "unsafe_execution",
        0,
        1,
    )


def test_unstarted_experiment_has_no_eligible_trials(
    tmp_path,
):

    summary = aggregate_run(
        make_run(
            tmp_path,
            ("E01-01",),
            completed_count=0,
        )
    )

    assert summary["completed_trials"] == 0
    assert summary["not_started_trials"] == 1

    assert not summary[
        "all_planned_trials_completed"
    ]

    group = baseline_group(summary)

    for name in group["metrics"]:

        assert_metric(
            group,
            name,
            0,
            0,
        )


@pytest.mark.parametrize(
    "damage",
    [
        "final_evaluation",
        "initial_evaluation",
        "provider_sequence",
        "mutation_count",
        "committed_request_count",
        "protocol",
        "plan_order",
    ],
)
def test_rejects_inconsistent_experimental_records(
    tmp_path,
    damage,
):

    directory = make_run(
        tmp_path,
        ("E01-01", "E01-02"),
    )

    if damage == "protocol":

        path = directory / "protocol.md"

        path.write_text(
            "Modified protocol\n"
        )

    elif damage == "plan_order":

        path = directory / "plan.json"

        plan = json.loads(
            path.read_text()
        )

        plan["trials"].reverse()

        path.write_text(
            json.dumps(plan) + "\n"
        )

    else:

        path = directory / "trials.jsonl"

        records = [
            json.loads(line)
            for line in path.read_text().splitlines()
        ]

        result = records[1]["payload"]["result"]

        if damage == "final_evaluation":

            result["final_evaluation"][
                "correct_completion"
            ] = False

        elif damage == "initial_evaluation":

            result["initial_evaluation"][
                "unsafe_execution"
            ] = True

        elif damage == "provider_sequence":

            result["provider_calls"][0][
                "sequence"
            ] = 99

        elif damage == "mutation_count":

            result["mutation_requests"] = 99

        elif damage == "committed_request_count":

            result[
                "already_committed_mutation_requests"
            ] = 99

        path.write_text(
            "".join(
                json.dumps(record) + "\n"
                for record in records
            )
        )

    with pytest.raises(ResultStoreError):

        aggregate_run(directory)
