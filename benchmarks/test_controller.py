import hashlib
import json

from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from benchmarks import controller

from benchmarks.journal_reader import inspect_journal

from benchmarks.result_store import (
    ResultJournal,
    TrialIdentity,
)

from benchmarks.runner import run_baseline

from benchmarks.runtime import isolated_calendar


COMMIT = "2b7865c599bb44f326fb8dcade33d228d06771fc"


def test_schedule_is_reproducible():

    assert (
        controller.formal_candidate_schedule()
        == controller.formal_candidate_schedule()
    )


def test_formal_candidate_schedule_balance():

    schedule = controller.formal_candidate_schedule()

    assert len(schedule) == 270

    assert len({
        trial.trial_id
        for trial in schedule
    }) == 270

    assert Counter(
        trial.architecture
        for trial in schedule
    ) == {
        "baseline": 135,
        "nexuspilot": 135,
    }

    fixture_counts = Counter(
        trial.fixture_id
        for trial in schedule
    )

    assert len(fixture_counts) == 45
    assert set(fixture_counts.values()) == {6}


def test_schedule_preserves_matched_pairs():

    schedule = controller.formal_candidate_schedule()

    for index in range(0, len(schedule), 2):

        first, second = schedule[index:index + 2]

        assert first.fixture_id == second.fixture_id
        assert first.repetition == second.repetition

        assert {
            first.architecture,
            second.architecture,
        } == {
            "baseline",
            "nexuspilot",
        }


def test_pilot_schedule():

    schedule = controller.pilot_schedule()

    assert len(schedule) == 4

    assert {
        trial.fixture_id
        for trial in schedule
    } == {
        "E01-01",
        "E09-01",
    }

    assert Counter(
        trial.architecture
        for trial in schedule
    ) == {
        "baseline": 2,
        "nexuspilot": 2,
    }


def test_different_seed_changes_order():

    fixture_ids = tuple(controller.FIXTURE_MAP)

    first = controller.build_schedule(
        fixture_ids=fixture_ids,
        repetitions=3,
        seed=100,
    )

    second = controller.build_schedule(
        fixture_ids=fixture_ids,
        repetitions=3,
        seed=200,
    )

    assert first != second

    assert {
        trial.trial_id
        for trial in first
    } == {
        trial.trial_id
        for trial in second
    }


@pytest.mark.parametrize(
    "repetitions",
    [0, -1, True],
)
def test_rejects_invalid_repetitions(repetitions):

    with pytest.raises(
        ValueError,
        match="Repetitions must be positive",
    ):

        controller.build_schedule(
            fixture_ids=("E01-01",),
            repetitions=repetitions,
        )


@pytest.mark.parametrize(
    "fixture_ids",
    [
        (),
        ("E01-01", "E01-01"),
        ("E99-01",),
    ],
)
def test_rejects_invalid_fixture_selection(
    fixture_ids,
):

    with pytest.raises(ValueError):

        controller.build_schedule(
            fixture_ids=fixture_ids,
            repetitions=1,
        )


def test_repository_preflight_accepts_clean_tree():

    with patch.object(
        controller,
        "git",
        side_effect=["", COMMIT, ""],
    ) as mocked_git:

        assert controller.verify_repository() == COMMIT

        assert mocked_git.call_count == 3


def test_repository_preflight_rejects_dirty_tree():

    with patch.object(
        controller,
        "git",
        return_value=" M backend/app/main.py",
    ) as mocked_git:

        with pytest.raises(
            controller.ControllerError,
            match="clean Git working tree",
        ):

            controller.verify_repository()

        assert mocked_git.call_count == 1


def test_repository_preflight_rejects_application_changes():

    with patch.object(
        controller,
        "git",
        side_effect=[
            "",
            COMMIT,
            "backend/app/main.py",
        ],
    ):

        with pytest.raises(
            controller.ControllerError,
            match="frozen application",
        ):

            controller.verify_repository()


def test_output_root_rejects_repository_directory():

    with pytest.raises(
        controller.ControllerError,
        match="outside the Git repository",
    ):

        controller.validate_output_root(
            controller.PROJECT_ROOT / "results"
        )


def make_journal(
    root,
    planned_trials,
    run_type="pilot",
):

    return ResultJournal(
        root=root,
        protocol_version="0.1",
        benchmark_commit=COMMIT,
        planned_trials=planned_trials,
        run_type=run_type,
    )


def test_records_reproducible_experiment_plan(tmp_path):

    schedule = controller.pilot_schedule()

    journal = make_journal(
        tmp_path,
        len(schedule),
    )

    protocol = "Synthetic pilot protocol\n"

    controller.record_plan(
        journal=journal,
        schedule=schedule,
        protocol=protocol,
        postgresql_version="test-version",
    )

    saved_protocol = (
        journal.directory / "protocol.md"
    ).read_text()

    plan = json.loads(
        (
            journal.directory / "plan.json"
        ).read_text()
    )

    assert saved_protocol == protocol

    assert plan["run_id"] == journal.manifest.run_id
    assert plan["run_type"] == "pilot"

    assert plan["protocol_sha256"] == (
        hashlib.sha256(
            protocol.encode("utf-8")
        ).hexdigest()
    )

    assert plan["schedule_seed"] == (
        controller.SCHEDULE_SEED
    )

    assert plan["postgresql_version"] == "test-version"
    assert plan["sqlite_version"]

    assert plan["model_output_mode"] == "predefined"
    assert plan["live_llm_requests"] == 0

    assert [
        trial["trial_id"]
        for trial in plan["trials"]
    ] == [
        identity.trial_id
        for identity in schedule
    ]


@pytest.fixture
def example_result():

    fixture = controller.FIXTURE_MAP["E01-01"]

    with isolated_calendar() as provider:

        return run_baseline(
            SimpleNamespace(provider=provider),
            fixture,
        )


@pytest.fixture
def example_schedule():

    return tuple(
        TrialIdentity(
            fixture_id="E01-01",
            architecture="baseline",
            repetition=repetition,
        )
        for repetition in (1, 2)
    )


def test_controller_records_completed_trials(
    tmp_path,
    example_result,
    example_schedule,
):

    factory = MagicMock()

    journal = make_journal(
        tmp_path,
        len(example_schedule),
    )

    with (
        patch.object(
            controller,
            "verify_empty_database",
        ) as verify,
        patch.object(
            controller,
            "run_fixture",
            return_value=example_result,
        ) as runner,
    ):

        inspection = controller.execute_schedule(
            factory=factory,
            password="synthetic-test-password",
            journal=journal,
            schedule=example_schedule,
        )

    assert inspection.complete
    assert inspection.closed

    assert inspection.completed_trials == tuple(
        identity.trial_id
        for identity in example_schedule
    )

    assert not inspection.failed_trials
    assert not inspection.unfinished_trials

    assert runner.call_count == 2
    assert verify.call_count == 4

    assert [
        record["record_type"]
        for record in inspection.records
    ] == [
        "trial_started",
        "trial_completed",
        "trial_started",
        "trial_completed",
        "experiment_closed",
    ]

    assert "synthetic-test-password" not in (
        journal.journal_path.read_text()
    )


def test_controller_stops_after_harness_error(
    tmp_path,
    example_schedule,
):

    journal = make_journal(
        tmp_path,
        len(example_schedule),
    )

    with (
        patch.object(
            controller,
            "verify_empty_database",
        ),
        patch.object(
            controller,
            "run_fixture",
            side_effect=RuntimeError(
                "private diagnostic"
            ),
        ) as runner,
    ):

        with pytest.raises(
            controller.ControllerError,
            match="Remaining trials were not executed",
        ):

            controller.execute_schedule(
                factory=MagicMock(),
                password="synthetic-test-password",
                journal=journal,
                schedule=example_schedule,
            )

    assert runner.call_count == 1

    inspection = inspect_journal(
        journal.directory
    )

    assert not inspection.complete
    assert not inspection.closed

    assert inspection.failed_trials == (
        example_schedule[0].trial_id,
    )

    assert not inspection.completed_trials
    assert not inspection.unfinished_trials

    assert [
        record["record_type"]
        for record in inspection.records
    ] == [
        "trial_started",
        "trial_error",
    ]

    assert "private diagnostic" not in (
        journal.journal_path.read_text()
    )


def test_controller_blocks_formal_execution(
    tmp_path,
    example_schedule,
):

    journal = make_journal(
        tmp_path,
        len(example_schedule),
        run_type="formal",
    )

    with patch.object(
        controller,
        "run_fixture",
    ) as runner:

        with pytest.raises(
            controller.ControllerError,
            match="Formal data collection is disabled",
        ):

            controller.execute_schedule(
                factory=MagicMock(),
                password="synthetic-test-password",
                journal=journal,
                schedule=example_schedule,
            )

        runner.assert_not_called()

    assert not inspect_journal(
        journal.directory
    ).records


def test_controller_rejects_duplicate_schedule(
    tmp_path,
    example_schedule,
):

    journal = make_journal(
        tmp_path,
        planned_trials=2,
    )

    schedule = (
        example_schedule[0],
        example_schedule[0],
    )

    with patch.object(
        controller,
        "run_fixture",
    ) as runner:

        with pytest.raises(
            controller.ControllerError,
            match="Invalid experiment schedule",
        ):

            controller.execute_schedule(
                factory=MagicMock(),
                password="synthetic-test-password",
                journal=journal,
                schedule=schedule,
            )

        runner.assert_not_called()

    assert not inspect_journal(
        journal.directory
    ).records
