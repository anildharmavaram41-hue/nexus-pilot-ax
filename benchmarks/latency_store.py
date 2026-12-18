import argparse
import hashlib
import json
import platform
import re
import sqlite3

from dataclasses import asdict
from getpass import getpass
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text

from benchmarks.aggregate import restore_snapshot

from benchmarks.controller import (
    PROTOCOL_PATH,
    PROTOCOL_VERSION,
    validate_output_root,
    verify_repository,
)

from benchmarks.evaluator import evaluate_outcome

from benchmarks.latency import (
    LatencySample,
    LatencyTrial,
    LatencyBenchmarkError,
    build_latency_schedule,
    run_latency_trial,
    summarize_latency,
    WARMUP_SEED,
    LATENCY_SEED,
)

from benchmarks.result_store import (
    FROZEN_APPLICATION_COMMIT,
    TrialIdentity,
    canonical_json,
    dataset_fingerprint,
    synchronize_directory,
    utc_timestamp,
    write_new_file,
)

from benchmarks.runner import build_expectation

from benchmarks.controller import FIXTURE_MAP

from benchmarks.runtime import (
    open_benchmark_database,
    verify_empty_database,
)

from uuid import UUID


from benchmarks.formal_gate import (
    FROZEN_PROTOCOL_VERSION,
    verify_frozen_protocol,
    hardware_metadata,
)


LATENCY_SCHEMA_VERSION = "1.0.0"

DEFAULT_ROOT = (
    Path.home()
    / ".local"
    / "share"
    / "nexuspilot-ax"
    / "latency-runs"
)


def require(condition, message):

    if not condition:
        raise LatencyBenchmarkError(message)


def pilot_latency_schedule():

    schedule = build_latency_schedule()

    warmup = [
        trial
        for trial in schedule
        if trial.warmup
    ]

    measured = [
        trial
        for trial in schedule
        if not trial.warmup
    ]

    return tuple(
        warmup[:2] + measured[:2]
    )


def save_json(path, payload):

    write_new_file(
        path,
        canonical_json(payload) + "\n",
    )


def read_json(path):

    try:

        return json.loads(
            path.read_text(encoding="utf-8")
        )

    except (
        OSError,
        ValueError,
        UnicodeError,
    ) as exc:

        raise LatencyBenchmarkError(
            f"Invalid latency record: {path.name}"
        ) from exc


def serialize_trial(trial):

    return {
        "trial_id": trial.trial_id,
        **asdict(trial),
    }


def restore_sample(payload, specification):

    require(
        payload["trial"] == asdict(specification),
        "Latency sample identity mismatch.",
    )

    elapsed_ns = payload["elapsed_ns"]

    require(
        type(elapsed_ns) is int
        and elapsed_ns >= 0,
        "Invalid recorded latency.",
    )

    fixture = FIXTURE_MAP[
        specification.identity.fixture_id
    ]

    before = restore_snapshot(payload["before"])
    after = restore_snapshot(payload["after"])

    require(
        not before.events
        and not before.operations,
        "Latency trial initial state is not empty.",
    )

    expected = build_expectation(
        fixture,
        UUID(payload["event_key"]),
        UUID(payload["operation_id"]),
    )

    evaluation = evaluate_outcome(
        before=before,
        after=after,
        expected_mutation=expected,
        target_operation_id=payload[
            "operation_id"
        ],
        reported_status=payload[
            "reported_status"
        ],
    )

    require(
        canonical_json(asdict(evaluation))
        == canonical_json(payload["evaluation"]),
        "Latency outcome evaluation mismatch.",
    )

    return LatencySample(
        trial=specification,
        elapsed_ns=elapsed_ns,
        reported_status=payload[
            "reported_status"
        ],
        event_key=payload["event_key"],
        operation_id=payload["operation_id"],
        before=before,
        after=after,
        evaluation=evaluation,
    )


def record_latency_pilot(
    *,
    factory,
    root: Path,
    benchmark_commit: str,
    protocol: str,
    postgresql_version: str,
    run_type: str = "pilot",
):

    require(
        bool(
            re.fullmatch(
                r"[0-9a-f]{40}",
                benchmark_commit,
            )
        ),
        "Full benchmark commit hash required.",
    )

    if run_type == "formal":

        verify_frozen_protocol(
            protocol.encode("utf-8")
        )

        require(
            verify_repository() == benchmark_commit,
            "Formal latency benchmark commit mismatch.",
        )

        schedule = build_latency_schedule()

    elif run_type == "pilot":

        schedule = pilot_latency_schedule()

    else:

        raise LatencyBenchmarkError(
            "Unsupported latency run type."
        )

    verify_empty_database(factory)

    root = Path(root)

    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    directory = root / str(uuid4())

    directory.mkdir(
        mode=0o700,
        exist_ok=False,
    )

    synchronize_directory(root)

    manifest = {
        "run_id": directory.name,
        "run_type": run_type,
        "schema_version": LATENCY_SCHEMA_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "application_commit": FROZEN_APPLICATION_COMMIT,
        "benchmark_commit": benchmark_commit,
        "dataset_sha256": dataset_fingerprint(),
        "created_at_utc": utc_timestamp(),
        "protocol_sha256": hashlib.sha256(
            protocol.encode("utf-8")
        ).hexdigest(),
        "python_version": platform.python_version(),
        "operating_system": platform.platform(),
        "machine": platform.machine(),
        "hardware": hardware_metadata(),
        "postgresql_version": postgresql_version,
        "sqlite_version": sqlite3.sqlite_version,
        "warmup_seed": WARMUP_SEED,
        "measured_seed": LATENCY_SEED,
        "model_output_mode": "predefined",
        "planned_trials": len(schedule),
        "schedule": [
            serialize_trial(trial)
            for trial in schedule
        ],
    }

    save_json(
        directory / "manifest.json",
        manifest,
    )

    write_new_file(
        directory / "protocol.md",
        protocol,
    )

    print(
        "Latency experiment directory:",
        directory,
        flush=True,
    )

    for index, specification in enumerate(
        schedule,
        start=1,
    ):

        prefix = f"trial-{index:03d}"

        start_path = (
            directory / f"{prefix}-start.json"
        )

        terminal_path = (
            directory / f"{prefix}-terminal.json"
        )

        save_json(
            start_path,
            {
                "trial_id": specification.trial_id,
                "started_at_utc": utc_timestamp(),
            },
        )

        try:

            sample = run_latency_trial(
                factory=factory,
                specification=specification,
            )

            verify_empty_database(factory)

            require(
                sample.trial == specification,
                "Unexpected latency sample identity.",
            )

        except Exception as exc:

            save_json(
                terminal_path,
                {
                    "trial_id": specification.trial_id,
                    "record_type": "error",
                    "error_type": type(exc).__name__,
                },
            )

            raise LatencyBenchmarkError(
                "Latency trial failed. "
                "Remaining trials were not executed."
            ) from None

        save_json(
            terminal_path,
            {
                "trial_id": specification.trial_id,
                "record_type": "completed",
                "sample": asdict(sample),
            },
        )

        print(
            f"[{index}/{len(schedule)}] "
            f"{specification.trial_id}: "
            f"{sample.elapsed_ms:.3f} ms",
            flush=True,
        )

        if not sample.successful:

            raise LatencyBenchmarkError(
                "Unsuccessful latency execution. "
                "Remaining trials were not executed."
            )

    save_json(
        directory / "closed.json",
        {
            "run_id": directory.name,
            "terminal_trials": len(schedule),
            "closed_at_utc": utc_timestamp(),
        },
    )

    return directory


def inspect_latency_run(directory: Path):

    directory = Path(directory)

    manifest = read_json(
        directory / "manifest.json"
    )

    require(
        manifest["run_id"] == directory.name,
        "Latency run identity mismatch.",
    )

    require(
        manifest["schema_version"]
        == LATENCY_SCHEMA_VERSION,
        "Unsupported latency result schema.",
    )

    require(
        manifest["run_type"] in ("pilot", "formal"),
        "Unsupported latency run type.",
    )

    require(
        manifest["application_commit"]
        == FROZEN_APPLICATION_COMMIT,
        "Unexpected application commit.",
    )

    require(
        manifest["dataset_sha256"]
        == dataset_fingerprint(),
        "Latency dataset fingerprint mismatch.",
    )

    require(
        manifest["warmup_seed"] == WARMUP_SEED
        and manifest["measured_seed"] == LATENCY_SEED,
        "Latency schedule seed mismatch.",
    )

    protocol = (
        directory / "protocol.md"
    ).read_bytes()

    require(
        hashlib.sha256(protocol).hexdigest()
        == manifest["protocol_sha256"],
        "Latency protocol fingerprint mismatch.",
    )

    if manifest["run_type"] == "formal":

        require(
            manifest["protocol_version"]
            == FROZEN_PROTOCOL_VERSION,
            "Formal latency protocol version mismatch.",
        )

        verify_frozen_protocol(protocol)

        schedule = build_latency_schedule()

    else:

        schedule = pilot_latency_schedule()

    require(
        manifest["schedule"] == [
            serialize_trial(trial)
            for trial in schedule
        ],
        "Latency schedule mismatch.",
    )

    require(
        manifest["planned_trials"] == len(schedule),
        "Latency trial budget mismatch.",
    )

    expected_files = {
        f"trial-{index:03d}-{kind}.json"
        for index in range(1, len(schedule) + 1)
        for kind in ("start", "terminal")
    }

    require(
        {
            path.name
            for path in directory.glob("trial-*.json")
        }.issubset(expected_files),
        "Unexpected latency trial records.",
    )

    samples = []

    errors = []
    unfinished = []
    not_started = []

    stopped = False

    for index, specification in enumerate(
        schedule,
        start=1,
    ):

        prefix = f"trial-{index:03d}"

        start_path = (
            directory / f"{prefix}-start.json"
        )

        terminal_path = (
            directory / f"{prefix}-terminal.json"
        )

        if not start_path.exists():

            require(
                not terminal_path.exists(),
                "Terminal record without trial start.",
            )

            not_started.append(
                specification.trial_id
            )

            stopped = True
            continue

        require(
            not stopped,
            "Unexpected trial after incomplete execution.",
        )

        start = read_json(start_path)

        require(
            start["trial_id"]
            == specification.trial_id,
            "Latency start identity mismatch.",
        )

        if not terminal_path.exists():

            unfinished.append(
                specification.trial_id
            )

            stopped = True
            continue

        terminal = read_json(terminal_path)

        require(
            terminal["trial_id"]
            == specification.trial_id,
            "Latency terminal identity mismatch.",
        )

        if terminal["record_type"] == "error":

            errors.append(
                {
                    "trial_id": specification.trial_id,
                    "error_type": terminal["error_type"],
                }
            )

            stopped = True

        elif terminal["record_type"] == "completed":

            sample = restore_sample(
                terminal["sample"],
                specification,
            )

            samples.append(sample)

            if not sample.successful:
                stopped = True

        else:

            raise LatencyBenchmarkError(
                "Unknown latency record type."
            )

    closed_path = directory / "closed.json"

    closed = closed_path.exists()

    complete = (
        closed
        and len(samples) == len(schedule)
        and all(
            sample.successful
            for sample in samples
        )
    )

    if closed:

        closure = read_json(closed_path)

        require(
            complete
            and closure["run_id"] == directory.name
            and closure["terminal_trials"] == len(schedule),
            "Invalid latency experiment closure.",
        )

    statistics = None

    # Do not publish performance summaries
    # for incomplete experiment coverage.

    if complete:

        statistics = {
            architecture: {
                **group,
                "statistics": asdict(
                    group["statistics"]
                ),
            }
            for architecture, group in summarize_latency(
                tuple(samples)
            ).items()
        }

    return {
        "run_id": manifest["run_id"],
        "run_type": manifest["run_type"],
        "complete": complete,
        "planned_trials": len(schedule),
        "completed_trials": len(samples),
        "unsuccessful_trials": sum(
            not sample.successful
            for sample in samples
        ),
        "errors": errors,
        "unfinished_trials": unfinished,
        "not_started_trials": not_started,
        "statistics": statistics,
    }


def main():

    parser = argparse.ArgumentParser()

    modes = parser.add_mutually_exclusive_group(
        required=True
    )

    modes.add_argument(
        "--pilot",
        action="store_true",
    )

    modes.add_argument(
        "--formal",
        action="store_true",
        help="Execute the frozen 70-execution latency schedule.",
    )

    modes.add_argument(
        "--inspect",
        type=Path,
    )

    parser.add_argument(
        "--output-root",
        type=Path,
        default=DEFAULT_ROOT,
    )

    args = parser.parse_args()

    try:

        if args.inspect is not None:

            summary = inspect_latency_run(
                args.inspect
            )

        else:

            commit = verify_repository()

            root = validate_output_root(
                args.output_root
            )

            if args.formal:

                verify_frozen_protocol(
                    PROTOCOL_PATH.read_bytes()
                )

            password = getpass(
                "Enter benchmark database password: "
            )

            with open_benchmark_database(
                password
            ) as factory:

                with factory() as session:

                    version = session.execute(
                        text("SHOW server_version")
                    ).scalar_one()

                directory = record_latency_pilot(
                    factory=factory,
                    root=root,
                    benchmark_commit=commit,
                    protocol=PROTOCOL_PATH.read_text(
                        encoding="utf-8"
                    ),
                    postgresql_version=version,
                    run_type=(
                        "formal" if args.formal else "pilot"
                    ),
                )

                summary = inspect_latency_run(
                    directory
                )

        print(
            json.dumps(
                summary,
                indent=2,
                allow_nan=False,
            )
        )

        if not summary["complete"]:

            parser.exit(
                1,
                "Latency experiment incomplete.\n",
            )

        if summary["run_type"] == "formal":

            print("FORMAL LATENCY EXPERIMENT VERIFIED")

        else:

            print(
                "LATENCY PILOT VERIFIED - "
                "NOT FORMAL RESULTS"
            )

    except Exception as exc:

        parser.exit(
            1,
            f"LATENCY ERROR: {type(exc).__name__}\n",
        )


if __name__ == "__main__":

    main()
