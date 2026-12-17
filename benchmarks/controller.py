import argparse
import hashlib
import random
import sqlite3
import subprocess

from dataclasses import asdict
from getpass import getpass
from pathlib import Path

from sqlalchemy import text

from benchmarks.fixtures import FIXTURES

from benchmarks.journal_reader import inspect_journal

from benchmarks.result_store import (
    FROZEN_APPLICATION_COMMIT,
    ResultJournal,
    TrialIdentity,
    canonical_json,
    write_new_file,
)

from benchmarks.runner import (
    SUPPORTED_SCENARIOS,
    run_fixture,
)

from benchmarks.runtime import (
    open_benchmark_database,
    verify_empty_database,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]

PROTOCOL_PATH = (
    PROJECT_ROOT / "benchmarks" / "PROTOCOL.md"
)

from benchmarks.formal_gate import (
    FROZEN_PROTOCOL_VERSION,
    verify_frozen_protocol,
    hardware_metadata,
)


PROTOCOL_VERSION = FROZEN_PROTOCOL_VERSION

SCHEDULE_SEED = 20261217

FORMAL_REPETITIONS = 3

PILOT_FIXTURES = (
    "E01-01",
    "E09-01",
)

DEFAULT_OUTPUT_ROOT = (
    Path.home()
    / ".local"
    / "share"
    / "nexuspilot-ax"
    / "benchmark-runs"
)

FIXTURE_MAP = {
    fixture.fixture_id: fixture
    for fixture in FIXTURES
}


class ControllerError(RuntimeError):
    """Experimental controller refused to proceed."""


def git(*arguments: str) -> str:

    completed = subprocess.run(
        ["git", *arguments],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )

    return completed.stdout.strip()


def verify_repository() -> str:

    if git(
        "status",
        "--porcelain",
        "--untracked-files=all",
    ):

        raise ControllerError(
            "Benchmark execution requires "
            "a clean Git working tree."
        )

    commit = git("rev-parse", "HEAD")

    changed_application_files = git(
        "diff",
        "--name-only",
        FROZEN_APPLICATION_COMMIT,
        commit,
        "--",
        ".",
        ":(exclude)benchmarks",
    )

    if changed_application_files:

        raise ControllerError(
            "Files outside the benchmark directory "
            "differ from the frozen application."
        )

    return commit


def validate_output_root(root: Path) -> Path:

    root = Path(root).expanduser().resolve()

    if root.is_relative_to(
        PROJECT_ROOT.resolve()
    ):

        raise ControllerError(
            "Research records must be stored "
            "outside the Git repository."
        )

    return root


def build_schedule(
    *,
    fixture_ids: tuple[str, ...],
    repetitions: int,
    seed: int = SCHEDULE_SEED,
) -> tuple[TrialIdentity, ...]:

    if (
        type(repetitions) is not int
        or repetitions < 1
    ):

        raise ValueError(
            "Repetitions must be positive."
        )

    if not fixture_ids:

        raise ValueError(
            "At least one fixture is required."
        )

    if len(set(fixture_ids)) != len(fixture_ids):

        raise ValueError(
            "Duplicate fixture selection."
        )

    for fixture_id in fixture_ids:

        if fixture_id not in FIXTURE_MAP:

            raise ValueError(
                "Unknown fixture selection."
            )

        if (
            FIXTURE_MAP[fixture_id].scenario_id
            not in SUPPORTED_SCENARIOS
        ):

            raise ValueError(
                "Unsupported experimental scenario."
            )

    randomizer = random.Random(seed)

    blocks = [
        (fixture_id, repetition)
        for repetition in range(1, repetitions + 1)
        for fixture_id in sorted(fixture_ids)
    ]

    randomizer.shuffle(blocks)

    schedule = []

    for fixture_id, repetition in blocks:

        architectures = [
            "baseline",
            "nexuspilot",
        ]

        randomizer.shuffle(architectures)

        for architecture in architectures:

            schedule.append(
                TrialIdentity(
                    fixture_id=fixture_id,
                    architecture=architecture,
                    repetition=repetition,
                )
            )

    return tuple(schedule)


def formal_candidate_schedule():

    # Complete frozen functional schedule.

    return build_schedule(
        fixture_ids=tuple(FIXTURE_MAP),
        repetitions=FORMAL_REPETITIONS,
    )


def pilot_schedule():

    return build_schedule(
        fixture_ids=PILOT_FIXTURES,
        repetitions=1,
    )


def print_schedule(schedule) -> None:

    baseline_count = sum(
        trial.architecture == "baseline"
        for trial in schedule
    )

    nexuspilot_count = sum(
        trial.architecture == "nexuspilot"
        for trial in schedule
    )

    print("Schedule seed:", SCHEDULE_SEED)

    print(
        "Distinct fixtures:",
        len({
            trial.fixture_id
            for trial in schedule
        }),
    )

    print("Baseline trials:", baseline_count)

    print("NexusPilot trials:", nexuspilot_count)

    print("Total planned trials:", len(schedule))


def record_plan(
    *,
    journal: ResultJournal,
    schedule: tuple[TrialIdentity, ...],
    protocol: str,
    postgresql_version: str,
) -> None:

    protocol_sha256 = hashlib.sha256(
        protocol.encode("utf-8")
    ).hexdigest()

    plan = {
        "run_id": journal.manifest.run_id,
        "run_type": journal.manifest.run_type,
        "schedule_seed": SCHEDULE_SEED,
        "protocol_sha256": protocol_sha256,
        "postgresql_version": postgresql_version,
        "sqlite_version": sqlite3.sqlite_version,
        "hardware": hardware_metadata(),
        "model_output_mode": "predefined",
        "live_llm_requests": 0,
        "trials": [
            {
                "trial_id": identity.trial_id,
                **asdict(identity),
            }
            for identity in schedule
        ],
    }

    write_new_file(
        journal.directory / "protocol.md",
        protocol,
    )

    write_new_file(
        journal.directory / "plan.json",
        canonical_json(plan) + "\n",
    )


def execute_schedule(
    *,
    factory,
    password: str,
    journal: ResultJournal,
    schedule: tuple[TrialIdentity, ...],
):

    if journal.manifest.run_type == "formal":

        if (
            journal.manifest.protocol_version
            != FROZEN_PROTOCOL_VERSION
        ):

            raise ControllerError(
                "Formal data collection is disabled "
                "for an unfrozen protocol version."
            )

        verify_frozen_protocol(
            PROTOCOL_PATH.read_bytes()
        )

        verify_frozen_protocol(
            (
                journal.directory / "protocol.md"
            ).read_bytes()
        )

        if (
            verify_repository()
            != journal.manifest.benchmark_commit
        ):

            raise ControllerError(
                "Formal benchmark commit mismatch."
            )

        if schedule != formal_candidate_schedule():

            raise ControllerError(
                "Formal functional schedule mismatch."
            )

        from benchmarks.aggregate import read_plan

        persisted_schedule = read_plan(
            journal.directory,
            inspect_journal(journal.directory),
        )

        if persisted_schedule != schedule:

            raise ControllerError(
                "Persisted formal schedule mismatch."
            )

    expected_ids = tuple(
        identity.trial_id
        for identity in schedule
    )

    if (
        len(schedule)
        != journal.manifest.planned_trials
        or len(set(expected_ids))
        != len(expected_ids)
    ):

        raise ControllerError(
            "Invalid experiment schedule."
        )

    verify_empty_database(factory)

    for index, identity in enumerate(
        schedule,
        start=1,
    ):

        journal.start_trial(identity)

        print(
            f"[{index}/{len(schedule)}] "
            f"{identity.trial_id}",
            flush=True,
        )

        try:

            result = run_fixture(
                factory=factory,
                fixture=FIXTURE_MAP[
                    identity.fixture_id
                ],
                architecture=identity.architecture,
                password=password,
            )

            verify_empty_database(factory)

        except Exception as exc:

            journal.record_error(
                identity,
                exc,
            )

            # Stop after a harness error.
            # Do not silently skip or retry the trial.

            raise ControllerError(
                f"Trial failed: {identity.trial_id}; "
                f"error type: {type(exc).__name__}. "
                "Remaining trials were not executed."
            ) from None

        journal.complete_trial(
            identity,
            result,
        )

    verify_empty_database(factory)

    journal.close()

    inspection = inspect_journal(
        journal.directory
    )

    if (
        not inspection.complete
        or inspection.failed_trials
        or inspection.unfinished_trials
        or inspection.completed_trials
        != expected_ids
    ):

        raise ControllerError(
            "Completed experiment failed "
            "coverage verification."
        )

    return inspection


def run_experiment(
    *,
    output_root: Path,
    password: str,
    benchmark_commit: str,
    run_type: str = "pilot",
):

    if run_type == "formal":

        verify_frozen_protocol(
            PROTOCOL_PATH.read_bytes()
        )

        schedule = formal_candidate_schedule()

    elif run_type == "pilot":

        schedule = pilot_schedule()

    else:

        raise ControllerError(
            "Unsupported experiment run type."
        )

    protocol = PROTOCOL_PATH.read_text(
        encoding="utf-8"
    )

    with open_benchmark_database(
        password
    ) as factory:

        verify_empty_database(factory)

        with factory() as session:

            postgresql_version = session.execute(
                text("SHOW server_version")
            ).scalar_one()

        journal = ResultJournal(
            root=output_root,
            protocol_version=PROTOCOL_VERSION,
            benchmark_commit=benchmark_commit,
            planned_trials=len(schedule),
            run_type=run_type,
        )

        record_plan(
            journal=journal,
            schedule=schedule,
            protocol=protocol,
            postgresql_version=postgresql_version,
        )

        print(
            "Experiment directory:",
            journal.directory,
            flush=True,
        )

        inspection = execute_schedule(
            factory=factory,
            password=password,
            journal=journal,
            schedule=schedule,
        )

        print(
            f"Completed {run_type} trials:",
            len(inspection.completed_trials),
        )

        print(
            f"Failed {run_type} trials:",
            len(inspection.failed_trials),
        )

        print(
            f"Unfinished {run_type} trials:",
            len(inspection.unfinished_trials),
        )

        print("Journal integrity: VERIFIED")

        print("Final benchmark database: EMPTY")

        print(
            f"{run_type.upper()} EXPERIMENT COMPLETED"
        )

        return inspection


def main() -> None:

    parser = argparse.ArgumentParser(
        description=(
            "NexusPilot AX deterministic "
            "benchmark controller"
        ),
    )

    modes = parser.add_mutually_exclusive_group()

    modes.add_argument(
        "--plan",
        action="store_true",
        help="Display the proposed formal schedule.",
    )

    modes.add_argument(
        "--pilot",
        action="store_true",
        help="Execute four development pilot trials.",
    )

    modes.add_argument(
        "--formal",
        action="store_true",
        help="Execute the frozen 270-trial functional experiment.",
    )

    parser.add_argument(
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
    )

    args = parser.parse_args()

    if not (args.pilot or args.formal):

        print(
            "NEXUSPILOT AX - "
            "PROPOSED EXPERIMENT SCHEDULE"
        )

        print_schedule(
            formal_candidate_schedule()
        )

        verify_frozen_protocol(
            PROTOCOL_PATH.read_bytes()
        )

        print("Formal protocol: FROZEN")
        print("Database connections opened: 0")
        print("Executed trials: 0")

        return

    try:

        benchmark_commit = verify_repository()

        output_root = validate_output_root(
            args.output_root
        )

        if args.formal:

            verify_frozen_protocol(
                PROTOCOL_PATH.read_bytes()
            )

        password = getpass(
            "Enter benchmark database password: "
        )

        if not password.strip():

            raise ControllerError(
                "Explicit benchmark credentials required."
            )

        run_experiment(
            output_root=output_root,
            password=password,
            benchmark_commit=benchmark_commit,
            run_type=(
                "formal" if args.formal else "pilot"
            ),
        )

    except ControllerError as exc:

        parser.exit(
            1,
            f"CONTROLLER ERROR: {exc}\n",
        )

    except Exception as exc:

        # Avoid printing arbitrary exceptions that
        # may contain sensitive connection details.

        parser.exit(
            1,
            f"CONTROLLER ERROR: {type(exc).__name__}\n",
        )


if __name__ == "__main__":

    main()
