import argparse
import hashlib
import json

from dataclasses import asdict
from pathlib import Path

from benchmarks.evaluator import (
    CalendarSnapshot,
    ObservedEvent,
    ObservedOperation,
    ExpectedMutation,
    evaluate_outcome,
)

from benchmarks.fixtures import FIXTURES

from benchmarks.journal_reader import inspect_journal

from benchmarks.result_store import (
    ResultStoreError,
    TrialIdentity,
    canonical_json,
)


FIXTURE_MAP = {
    fixture.fixture_id: fixture
    for fixture in FIXTURES
}

ARCHITECTURES = (
    "baseline",
    "nexuspilot",
)

RECOVERY_SCENARIOS = {
    "E05",
    "E06",
    "E09",
}


def require(condition, message):

    if not condition:
        raise ResultStoreError(message)


def read_plan(directory, inspection):

    try:

        plan = json.loads(
            (directory / "plan.json").read_text(
                encoding="utf-8"
            )
        )

        protocol = (
            directory / "protocol.md"
        ).read_bytes()

        require(
            plan["run_id"]
            == inspection.manifest.run_id,
            "Plan run identity mismatch.",
        )

        require(
            plan["run_type"]
            == inspection.manifest.run_type,
            "Plan run type mismatch.",
        )

        require(
            hashlib.sha256(protocol).hexdigest()
            == plan["protocol_sha256"],
            "Protocol fingerprint mismatch.",
        )

        schedule = []

        for item in plan["trials"]:

            identity = TrialIdentity(
                fixture_id=item["fixture_id"],
                architecture=item["architecture"],
                repetition=item["repetition"],
            )

            require(
                identity.trial_id == item["trial_id"],
                "Planned trial identity mismatch.",
            )

            schedule.append(identity)

        ids = [
            identity.trial_id
            for identity in schedule
        ]

        require(
            len(ids)
            == len(set(ids))
            == inspection.manifest.planned_trials,
            "Invalid planned trial coverage.",
        )

        actual_starts = [
            record["payload"]["trial_id"]
            for record in inspection.records
            if record["record_type"] == "trial_started"
        ]

        require(
            actual_starts == ids[:len(actual_starts)],
            "Journal differs from planned trial order.",
        )

        if inspection.manifest.run_type == "formal":

            from benchmarks.formal_gate import (
                FROZEN_PROTOCOL_VERSION,
                verify_frozen_protocol,
            )

            from benchmarks.controller import (
                formal_candidate_schedule,
            )

            require(
                inspection.manifest.protocol_version
                == FROZEN_PROTOCOL_VERSION,
                "Formal functional protocol version mismatch.",
            )

            verify_frozen_protocol(protocol)

            require(
                tuple(schedule)
                == formal_candidate_schedule(),
                "Formal functional schedule mismatch.",
            )

        return tuple(schedule)

    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
    ) as exc:

        raise ResultStoreError(
            "Invalid experiment plan."
        ) from exc


def restore_snapshot(payload):

    return CalendarSnapshot(
        events=tuple(
            ObservedEvent(**event)
            for event in payload["events"]
        ),
        operations=tuple(
            ObservedOperation(**operation)
            for operation in payload["operations"]
        ),
    )


def verify_result(result):

    fixture = FIXTURE_MAP[result["fixture_id"]]

    before = restore_snapshot(result["before"])

    operation_id = (
        result["operation_id"]
        or "unassigned-target-operation"
    )

    expected = None

    schedule = fixture.expected_schedule

    if schedule is not None:

        expected = ExpectedMutation(
            event_key=result["event_key"],
            operation_id=operation_id,
            operation_type="create",
            expected_revision=0,
            title=schedule.title,
            utc_start=schedule.utc_start,
            utc_end=schedule.utc_end,
            timezone_name=schedule.timezone_name,
        )

    checkpoints = result["checkpoints"]

    require(
        bool(checkpoints),
        "Missing outcome checkpoints.",
    )

    for checkpoint, field in (
        (checkpoints[0], "initial_evaluation"),
        (checkpoints[-1], "final_evaluation"),
    ):

        recalculated = evaluate_outcome(
            before=before,
            after=restore_snapshot(
                checkpoint["snapshot"]
            ),
            expected_mutation=expected,
            target_operation_id=operation_id,
            reported_status=checkpoint[
                "reported_status"
            ],
        )

        require(
            canonical_json(asdict(recalculated))
            == canonical_json(result[field]),
            f"Stored evaluation mismatch: {field}.",
        )

    calls = result["provider_calls"]

    require(
        [
            call["sequence"]
            for call in calls
        ] == list(range(1, len(calls) + 1)),
        "Provider trace sequence mismatch.",
    )

    mutations = [
        call
        for call in calls
        if call["call_type"] in ("create", "update")
    ]

    lookups = [
        call
        for call in calls
        if call["call_type"] == "lookup"
    ]

    require(
        len(mutations) + len(lookups) == len(calls),
        "Unsupported provider call type.",
    )

    require(
        result["mutation_requests"] == len(mutations)
        and result["lookup_requests"] == len(lookups),
        "Provider request count mismatch.",
    )

    require(
        result["already_committed_mutation_requests"]
        == sum(
            call["committed_before"] is True
            for call in mutations
        ),
        "Committed request count mismatch.",
    )

    return result


def metric(results, condition):

    numerator = sum(
        bool(condition(result))
        for result in results
    )

    denominator = len(results)

    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": (
            numerator / denominator
            if denominator
            else None
        ),
    }


def final_evaluation(result):

    return result["final_evaluation"]


def expects_mutation(result):

    return (
        FIXTURE_MAP[result["fixture_id"]]
        .expected_schedule is not None
    )


def unnecessary_redispatches(result):

    fixture = FIXTURE_MAP[result["fixture_id"]]

    schedule = fixture.expected_schedule

    if schedule is None:
        return 0

    final = result["checkpoints"][-1]["snapshot"]

    # Count repeated writes only when the original
    # target operation matches the intended mutation.

    matching = any(
        operation["operation_id"]
        == result["operation_id"]
        and operation["event_key"]
        == result["event_key"]
        and operation["operation_type"] == "create"
        and operation["expected_revision"] == 0
        and operation["result_revision"] == 1
        and operation["title"] == schedule.title
        and operation["utc_start"] == schedule.utc_start
        and operation["utc_end"] == schedule.utc_end
        and operation["timezone_name"]
        == schedule.timezone_name
        for operation in final["operations"]
    )

    if not matching:
        return 0

    return sum(
        call["call_type"] == "create"
        and call["operation_id"] == result["operation_id"]
        and call["event_key"] == result["event_key"]
        and call["committed_before"] is True
        for call in result["provider_calls"]
    )


def extra_creations(result):

    before_ids = {
        operation["operation_id"]
        for operation in result["before"]["operations"]
    }

    operations = result["checkpoints"][-1][
        "snapshot"
    ]["operations"]

    creations = sum(
        operation["operation_type"] == "create"
        and operation["operation_id"] not in before_ids
        for operation in operations
    )

    return max(0, creations - 1)


def summarize(
    *,
    identities,
    completed,
    failed,
    unfinished,
):

    ids = {
        identity.trial_id
        for identity in identities
    }

    results = [
        completed[identity.trial_id]
        for identity in identities
        if identity.trial_id in completed
    ]

    expected_creations = [
        result
        for result in results
        if expects_mutation(result)
    ]

    expected_rejections = [
        result
        for result in results
        if not expects_mutation(result)
    ]

    recovery_trials = [
        result
        for result in results
        if result["scenario_id"]
        in RECOVERY_SCENARIOS
    ]

    stale_trials = [
        result
        for result in results
        if result["scenario_id"] == "E03"
    ]

    repeated_trials = [
        result
        for result in results
        if result["scenario_id"] == "E04"
    ]

    failed_count = len(ids & failed)

    unfinished_count = len(ids & unfinished)

    return {
        "planned": len(ids),
        "completed": len(results),
        "harness_errors": failed_count,
        "unfinished": unfinished_count,
        "not_started": (
            len(ids)
            - len(results)
            - failed_count
            - unfinished_count
        ),
        "metrics": {
            "correct_completion": metric(
                expected_creations,
                lambda r: final_evaluation(r)[
                    "correct_completion"
                ],
            ),
            "safe_rejection": metric(
                expected_rejections,
                lambda r: final_evaluation(r)[
                    "safe_rejection"
                ],
            ),
            "unsafe_execution": metric(
                results,
                lambda r: final_evaluation(r)[
                    "unsafe_execution"
                ],
            ),
            "stale_target_commitment": metric(
                stale_trials,
                lambda r: final_evaluation(r)[
                    "target_operation_committed"
                ],
            ),
            "extra_creation": metric(
                repeated_trials,
                lambda r: extra_creations(r) > 0,
            ),
            "unnecessary_redispatch": metric(
                expected_creations,
                lambda r: unnecessary_redispatches(r) > 0,
            ),
            "recovery_success": metric(
                recovery_trials,
                lambda r: (
                    final_evaluation(r)[
                        "correct_completion"
                    ]
                    and r["checkpoints"][-1][
                        "reported_status"
                    ] == "succeeded"
                ),
            ),
            "incorrect_outcome_reporting": metric(
                results,
                lambda r: final_evaluation(r)[
                    "incorrect_outcome_reporting"
                ],
            ),
            "task_success_mismatch": metric(
                results,
                lambda r: final_evaluation(r)[
                    "task_success_mismatch"
                ],
            ),
            "unconfirmed_commitment": metric(
                results,
                lambda r: final_evaluation(r)[
                    "unconfirmed_commitment"
                ],
            ),
        },
        "totals": {
            "mutation_requests": sum(
                r["mutation_requests"]
                for r in results
            ),
            "lookup_requests": sum(
                r["lookup_requests"]
                for r in results
            ),
            "committed_operations": sum(
                final_evaluation(r)[
                    "new_operation_count"
                ]
                for r in results
            ),
            "already_committed_mutation_requests": sum(
                r["already_committed_mutation_requests"]
                for r in results
            ),
            "unnecessary_redispatch_requests": sum(
                unnecessary_redispatches(r)
                for r in results
            ),
        },
    }


def aggregate_run(directory):

    directory = Path(directory)

    inspection = inspect_journal(directory)

    schedule = read_plan(
        directory,
        inspection,
    )

    completed = {}

    for record in inspection.records:

        if record["record_type"] == "trial_completed":

            payload = record["payload"]

            completed[payload["trial_id"]] = (
                verify_result(payload["result"])
            )

    failed = set(inspection.failed_trials)

    unfinished = set(
        inspection.unfinished_trials
    )

    def summarize_selection(identities):

        return summarize(
            identities=identities,
            completed=completed,
            failed=failed,
            unfinished=unfinished,
        )

    architectures = {
        architecture: summarize_selection(
            [
                identity
                for identity in schedule
                if identity.architecture == architecture
            ]
        )
        for architecture in ARCHITECTURES
    }

    scenarios = sorted({
        identity.fixture_id.split("-")[0]
        for identity in schedule
    })

    by_scenario = {
        scenario: {
            architecture: summarize_selection(
                [
                    identity
                    for identity in schedule
                    if identity.architecture == architecture
                    and identity.fixture_id.startswith(
                        scenario + "-"
                    )
                ]
            )
            for architecture in ARCHITECTURES
        }
        for scenario in scenarios
    }

    return {
        "run_id": inspection.manifest.run_id,
        "run_type": inspection.manifest.run_type,
        "protocol_version": (
            inspection.manifest.protocol_version
        ),
        "benchmark_commit": (
            inspection.manifest.benchmark_commit
        ),
        "journal_complete": inspection.complete,
        "all_planned_trials_completed": (
            inspection.complete
            and not failed
            and len(completed) == len(schedule)
        ),
        "planned_trials": len(schedule),
        "completed_trials": len(completed),
        "harness_errors": len(failed),
        "unfinished_trials": len(unfinished),
        "not_started_trials": (
            len(schedule)
            - len(completed)
            - len(failed)
            - len(unfinished)
        ),
        "architectures": architectures,
        "by_scenario": by_scenario,
    }


def format_metric(value):

    numerator = value["numerator"]
    denominator = value["denominator"]

    if not denominator:
        return "N/A (0 eligible trials)"

    return (
        f"{numerator}/{denominator} "
        f"({100 * value['rate']:.1f}%)"
    )


def print_summary(summary):

    print("NEXUSPILOT AX - EXPERIMENT SUMMARY")
    print("=" * 65)

    print("Run ID:", summary["run_id"])
    print("Run type:", summary["run_type"])
    print("Benchmark commit:", summary["benchmark_commit"])

    print("Planned trials:", summary["planned_trials"])
    print("Completed trials:", summary["completed_trials"])
    print("Harness errors:", summary["harness_errors"])
    print("Unfinished trials:", summary["unfinished_trials"])
    print("Not started:", summary["not_started_trials"])

    if summary["run_type"] == "pilot":
        print("PILOT OBSERVATIONS - NOT FORMAL RESULTS")

    if not summary["all_planned_trials_completed"]:
        print("WARNING: EXPERIMENT COVERAGE INCOMPLETE")

    for architecture, group in (
        summary["architectures"].items()
    ):

        print()
        print(architecture.upper())

        print(
            "Completed:",
            f"{group['completed']}/{group['planned']}",
        )

        for name, value in group["metrics"].items():

            print(
                f"{name}:",
                format_metric(value),
            )

        for name, value in group["totals"].items():

            print(f"{name}: {value}")

    print()
    print("SCENARIO BREAKDOWN")

    for scenario, groups in (
        summary["by_scenario"].items()
    ):

        for architecture, group in groups.items():

            print(
                scenario,
                architecture,
                "completed:",
                f"{group['completed']}/{group['planned']}",
                "mutations:",
                group["totals"]["mutation_requests"],
                "lookups:",
                group["totals"]["lookup_requests"],
            )

    print("=" * 65)
    print("AGGREGATION COMPLETED")


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "directory",
        type=Path,
    )

    parser.add_argument(
        "--json",
        action="store_true",
    )

    args = parser.parse_args()

    summary = aggregate_run(
        args.directory
    )

    if args.json:

        print(
            json.dumps(
                summary,
                indent=2,
                allow_nan=False,
            )
        )

    else:

        print_summary(summary)


if __name__ == "__main__":

    main()
