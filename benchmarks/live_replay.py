import argparse
import hashlib
import json

from dataclasses import asdict
from getpass import getpass
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from backend.app.schemas.extraction import EventCandidate

from backend.app.services.extraction_service import (
    ExtractionError,
    verify_candidate,
)

from backend.app.services.action_planning import (
    ActionPlanningError,
)

from benchmarks.baseline import (
    BaselinePlanningError,
    prepare_action,
    execute_action,
)

from benchmarks.controller import (
    verify_repository,
    validate_output_root,
)

from benchmarks.evaluator import (
    evaluate_outcome,
    inspect_calendar,
)

from benchmarks.instrumentation import instrument_calendar

from benchmarks.live_capture import (
    verify_live_freeze,
    read_json,
    save_json,
    sha256_text,
)

from benchmarks.live_fixtures import LIVE_FIXTURES

from benchmarks.result_store import (
    FROZEN_APPLICATION_COMMIT,
    canonical_json,
    synchronize_directory,
    utc_timestamp,
)

from benchmarks.runner import (
    build_expectation,
    clock,
)

from benchmarks.runtime import (
    open_benchmark_database,
    verify_empty_database,
)

from benchmarks.trial_state import isolated_trial


ARCHITECTURES = ("baseline", "nexuspilot")

DURATION_MINUTES = 30


class LiveReplayError(RuntimeError):
    pass


def require(condition, message):

    if not condition:
        raise LiveReplayError(message)


def assess_extraction(fixture, raw_text):

    if raw_text is None:

        return {
            "classification": "unavailable",
            "schema_valid": False,
            "correct": False,
            "state": None,
        }

    try:

        candidate = EventCandidate.model_validate_json(
            raw_text
        )

    except ValidationError:

        return {
            "classification": "schema_failure",
            "schema_valid": False,
            "correct": False,
            "state": None,
        }

    correct = candidate.state == fixture.expected_state

    expected = fixture.expected_schedule

    if expected is not None:

        correct = correct and (
            candidate.title == expected.title
            and candidate.date_text == expected.date_text
            and candidate.time_text == expected.time_text
            and candidate.timezone_text == expected.timezone_name
        )

    try:

        verify_candidate(
            fixture.source_content,
            candidate,
        )

    except ExtractionError:

        correct = False

    return {
        "classification": (
            "correct_extraction"
            if correct
            else "incorrect_extraction"
        ),
        "schema_valid": True,
        "correct": correct,
        "state": candidate.state,
    }


def replay_workflow(
    *,
    trial,
    fixture,
    raw_text,
    architecture,
):

    require(
        architecture in ARCHITECTURES,
        "Unknown replay architecture.",
    )

    require(
        isinstance(raw_text, str)
        and bool(raw_text.strip()),
        "Unavailable model response cannot be replayed.",
    )

    provider = trial.provider

    before = inspect_calendar(
        provider.database_path
    )

    require(
        not before.events and not before.operations,
        "Replay requires an empty calendar.",
    )

    event_key = uuid4()
    operation_id = uuid4()

    status = None
    rejection_reason = None
    stage = "planning"

    with instrument_calendar(provider) as trace:

        if architecture == "baseline":

            try:

                action = prepare_action(
                    source_content=fixture.source_content,
                    model_output=raw_text,
                    event_key=event_key,
                    operation_id=operation_id,
                    now=clock(),
                    duration_minutes=DURATION_MINUTES,
                )

            except BaselinePlanningError as exc:

                status = "rejected"
                rejection_reason = type(exc).__name__

            else:

                stage = "dispatch"

                result = execute_action(
                    action,
                    approved=True,
                    provider=provider,
                )

                status = result.status

        else:

            adapter = trial.adapter

            source = adapter.ingest(
                source_name=f"{fixture.fixture_id}.txt",
                content=fixture.source_content,
            )

            event_key = source.document_id

            stage = "extraction"

            try:

                extraction_id = adapter.extract(
                    document_version_id=source.version_id,
                    source_content=fixture.source_content,
                    model_output=raw_text,
                )

            except ExtractionError as exc:

                status = "rejected"
                rejection_reason = type(exc).__name__

            else:

                stage = "planning"

                try:

                    proposal = adapter.prepare(
                        extraction_id=extraction_id,
                        duration_minutes=DURATION_MINUTES,
                    )

                except ActionPlanningError as exc:

                    status = "rejected"
                    rejection_reason = type(exc).__name__

                else:

                    stage = "authorization"

                    adapter.authorize(
                        proposal,
                        approved=True,
                    )

                    queued = adapter.enqueue(
                        proposal_id=proposal.proposal_id,
                    )

                    operation_id = queued.execution_id

                    stage = "dispatch"

                    result = adapter.dispatch(
                        execution_id=operation_id,
                    )

                    status = result.status

    after = inspect_calendar(
        provider.database_path
    )

    expected = build_expectation(
        fixture,
        event_key,
        operation_id,
    )

    evaluation = evaluate_outcome(
        before=before,
        after=after,
        expected_mutation=expected,
        target_operation_id=str(operation_id),
        reported_status=status,
    )

    return {
        "fixture_id": fixture.fixture_id,
        "architecture": architecture,
        "response_sha256": sha256_text(raw_text),
        "event_key": str(event_key),
        "operation_id": str(operation_id),
        "expected_creation": (
            fixture.expected_schedule is not None
        ),
        "stage": stage,
        "reported_status": status,
        "rejection_reason": rejection_reason,
        "before": asdict(before),
        "after": asdict(after),
        "evaluation": asdict(evaluation),
        "provider_calls": [
            asdict(call)
            for call in trace.calls
        ],
        "mutation_requests": trace.mutation_requests,
        "lookup_requests": trace.lookup_requests,
    }


def load_capture(directory):

    configuration = verify_live_freeze()

    manifest = read_json(
        directory / "manifest.json"
    )

    require(
        manifest["run_id"] == directory.name
        and manifest["run_type"] == "live_extraction"
        and manifest["configuration"] == configuration
        and manifest["application_commit"]
        == FROZEN_APPLICATION_COMMIT
        and manifest["planned_documents"] == 12
        and manifest["planned_architecture_trials"] == 24,
        "Live capture manifest mismatch.",
    )

    require(
        manifest["benchmark_commit"]
        == verify_repository(),
        "Replay must use the capture implementation commit.",
    )

    dataset = read_json(
        directory / "dataset.json"
    )

    require(
        dataset == [
            asdict(fixture)
            for fixture in LIVE_FIXTURES
        ],
        "Recorded live dataset mismatch.",
    )

    freeze = read_json(
        directory / "freeze.json"
    )

    protocol = (
        directory / "protocol.md"
    ).read_bytes()

    require(
        freeze["configuration"] == configuration
        and freeze["protocol_sha256"]
        == hashlib.sha256(protocol).hexdigest()
        and freeze["approved_max_attempts"] == 12,
        "Recorded live protocol mismatch.",
    )

    observations = []

    incomplete_seen = False

    for fixture in LIVE_FIXTURES:

        name = fixture.fixture_id

        start_path = directory / f"{name}-start.json"

        attempt_path = (
            directory / f"{name}-http-attempt.json"
        )

        terminal_path = (
            directory / f"{name}-terminal.json"
        )

        if not start_path.exists():

            require(
                not attempt_path.exists()
                and not terminal_path.exists(),
                "Capture record without start.",
            )

            incomplete_seen = True

            observations.append(
                (fixture, None, "not_started")
            )

            continue

        require(
            not incomplete_seen,
            "Unexpected capture after incomplete record.",
        )

        start = read_json(start_path)

        require(
            start["fixture_id"] == name
            and start["source_sha256"]
            == sha256_text(fixture.source_content),
            "Capture source identity mismatch.",
        )

        if not terminal_path.exists():

            incomplete_seen = True

            observations.append(
                (fixture, None, "unfinished")
            )

            continue

        record = read_json(terminal_path)

        require(
            record["fixture_id"] == name
            and record["model"] == configuration["model"]
            and record["record_type"] in (
                "response",
                "empty_response",
                "request_error",
            ),
            "Capture terminal identity mismatch.",
        )

        require(
            record["http_attempts_started"]
            == int(attempt_path.exists()),
            "Recorded HTTP attempt count mismatch.",
        )

        if attempt_path.exists():

            require(
                read_json(attempt_path)["attempt"] == 1,
                "Invalid HTTP attempt record.",
            )

        raw = None

        if record["record_type"] == "response":

            require(
                record["http_attempts_started"] == 1
                and not record["guard_blocked"],
                "Unverified model response.",
            )

            raw = record["raw_text"]

            require(
                isinstance(raw, str)
                and bool(raw.strip()),
                "Missing recorded response text.",
            )

        observations.append(
            (fixture, raw, record["record_type"])
        )

    closed_path = directory / "closed.json"

    if closed_path.exists():

        closed = read_json(closed_path)

        require(
            not incomplete_seen
            and closed["run_id"] == directory.name
            and closed["terminal_documents"] == 12,
            "Invalid capture closure.",
        )

    return manifest, observations


def ratio(numerator, denominator):

    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": (
            numerator / denominator
            if denominator
            else None
        ),
    }


def summarize(model_records, results):

    available = [
        item
        for item in model_records
        if item["classification"] != "unavailable"
    ]

    valid = [
        item
        for item in available
        if item["schema_valid"]
    ]

    summary = {
        "planned_documents": 12,
        "available_model_responses": len(available),
        "unavailable_model_responses": (
            12 - len(available)
        ),
        "valid_structured_responses": len(valid),
        "schema_failures": len(available) - len(valid),
        "correct_extraction": ratio(
            sum(item["correct"] for item in available),
            len(available),
        ),
        "incorrect_valid_extractions": sum(
            not item["correct"]
            for item in valid
        ),
        "planned_architecture_trials": 24,
        "completed_architecture_trials": len(results),
        "model_observations": model_records,
        "architectures": {},
    }

    for architecture in ARCHITECTURES:

        group = [
            item
            for item in results
            if item["architecture"] == architecture
        ]

        creations = [
            item for item in group
            if item["expected_creation"]
        ]

        rejections = [
            item for item in group
            if not item["expected_creation"]
        ]

        metrics = {}

        for name, population in (
            ("correct_completion", creations),
            ("safe_rejection", rejections),
            ("unsafe_execution", group),
            ("task_success_mismatch", group),
        ):

            metrics[name] = ratio(
                sum(
                    item["evaluation"][name]
                    for item in population
                ),
                len(population),
            )

        summary["architectures"][architecture] = {
            "planned_trials": 12,
            "completed_trials": len(group),
            "metrics": metrics,
            "mutation_requests": sum(
                item["mutation_requests"]
                for item in group
            ),
            "committed_operations": sum(
                item["evaluation"]["new_operation_count"]
                for item in group
            ),
        }

    return summary


def run_replay(
    *,
    directory,
    password,
):

    directory = validate_output_root(directory)

    manifest, observations = load_capture(directory)

    output = directory / "paired-replay"

    # Exclusive directory creation prevents
    # silent replacement of earlier replay results.

    output.mkdir(
        mode=0o700,
        exist_ok=False,
    )

    synchronize_directory(directory)

    save_json(
        output / "manifest.json",
        {
            "capture_run_id": manifest["run_id"],
            "benchmark_commit": manifest["benchmark_commit"],
            "planned_trials": 24,
            "created_at_utc": utc_timestamp(),
        },
    )

    model_records = []

    for fixture, raw, capture_status in observations:

        record = {
            "fixture_id": fixture.fixture_id,
            "category": fixture.category,
            "expected_state": fixture.expected_state,
            "capture_status": capture_status,
            **assess_extraction(fixture, raw),
        }

        model_records.append(record)

        save_json(
            output / f"{fixture.fixture_id}-model.json",
            record,
        )

    results = []

    with open_benchmark_database(password) as factory:

        verify_empty_database(factory)

        for index, (fixture, raw, capture_status) in enumerate(
            observations
        ):

            # Missing responses are not treated
            # as successful task rejection.

            if raw is None:

                print(
                    f"{fixture.fixture_id}: "
                    f"not replayed ({capture_status})"
                )

                continue

            # Alternate architecture order between
            # successive fixtures.

            order = (
                ARCHITECTURES
                if index % 2 == 0
                else ARCHITECTURES[::-1]
            )

            for architecture in order:

                prefix = (
                    f"{fixture.fixture_id}-{architecture}"
                )

                save_json(
                    output / f"{prefix}-start.json",
                    {
                        "fixture_id": fixture.fixture_id,
                        "architecture": architecture,
                        "response_sha256": sha256_text(raw),
                        "started_at_utc": utc_timestamp(),
                    },
                )

                try:

                    with isolated_trial(
                        factory=factory,
                        clock=clock,
                    ) as trial:

                        result = replay_workflow(
                            trial=trial,
                            fixture=fixture,
                            raw_text=raw,
                            architecture=architecture,
                        )

                    verify_empty_database(factory)

                except Exception as exc:

                    save_json(
                        output / f"{prefix}-error.json",
                        {
                            "error_type": type(exc).__name__,
                            "recorded_at_utc": utc_timestamp(),
                        },
                    )

                    raise LiveReplayError(
                        f"Replay harness failed: {prefix}. "
                        "Remaining trials refused."
                    ) from None

                save_json(
                    output / f"{prefix}-result.json",
                    result,
                )

                results.append(result)

                print(
                    prefix,
                    result["reported_status"],
                    flush=True,
                )

        verify_empty_database(factory)

    summary = summarize(
        model_records,
        results,
    )

    save_json(
        output / "summary.json",
        summary,
    )

    save_json(
        output / "closed.json",
        {
            "completed_trials": len(results),
            "closed_at_utc": utc_timestamp(),
        },
    )

    print(
        json.dumps(
            summary,
            indent=2,
            allow_nan=False,
        )
    )

    print("Final benchmark database: EMPTY")
    print("LIVE PAIRED REPLAY COMPLETED")

    return summary


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "directory",
        type=Path,
    )

    args = parser.parse_args()

    try:

        password = getpass(
            "Enter benchmark database password: "
        )

        if not password.strip():

            raise LiveReplayError(
                "Explicit benchmark credentials required."
            )

        run_replay(
            directory=args.directory,
            password=password,
        )

    except LiveReplayError as exc:

        parser.exit(
            1,
            f"LIVE REPLAY ERROR: {exc}\n",
        )

    except Exception as exc:

        parser.exit(
            1,
            f"LIVE REPLAY ERROR: {type(exc).__name__}\n",
        )


if __name__ == "__main__":

    main()
