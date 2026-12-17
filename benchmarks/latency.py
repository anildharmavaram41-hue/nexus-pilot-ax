from dataclasses import dataclass
from math import ceil
from statistics import median
from time import perf_counter_ns
from uuid import uuid4

from benchmarks.baseline import (
    prepare_action,
    execute_action,
)

from benchmarks.controller import (
    FIXTURE_MAP,
    SCHEDULE_SEED,
    build_schedule,
)

from benchmarks.evaluator import (
    CalendarSnapshot,
    EvaluationResult,
    evaluate_outcome,
    inspect_calendar,
)

from benchmarks.result_store import TrialIdentity

from benchmarks.runner import (
    build_expectation,
    clock,
)

from benchmarks.trial_state import isolated_trial


LATENCY_FIXTURE_IDS = tuple(
    sorted(
        fixture_id
        for fixture_id in FIXTURE_MAP
        if fixture_id.startswith("E01-")
    )
)

WARMUP_REPETITIONS = 1

MEASURED_REPETITIONS = 6

WARMUP_SEED = SCHEDULE_SEED + 1

LATENCY_SEED = SCHEDULE_SEED + 2


class LatencyBenchmarkError(RuntimeError):
    """Latency benchmark validation failed."""


@dataclass(frozen=True)
class LatencyTrial:

    identity: TrialIdentity
    warmup: bool

    @property
    def trial_id(self) -> str:

        phase = (
            "warmup" if self.warmup
            else "measured"
        )

        return (
            f"E10:{phase}:"
            f"{self.identity.trial_id}"
        )


@dataclass(frozen=True)
class LatencySample:

    trial: LatencyTrial

    elapsed_ns: int

    reported_status: str

    event_key: str
    operation_id: str

    before: CalendarSnapshot
    after: CalendarSnapshot

    evaluation: EvaluationResult

    @property
    def elapsed_ms(self) -> float:

        return self.elapsed_ns / 1_000_000

    @property
    def successful(self) -> bool:

        return (
            self.reported_status == "succeeded"
            and self.evaluation.correct_completion
            and not self.evaluation.unsafe_execution
            and not self.evaluation.incorrect_outcome_reporting
        )


@dataclass(frozen=True)
class LatencyStatistics:

    count: int

    minimum_ms: float
    maximum_ms: float

    median_ms: float
    p95_ms: float


def build_latency_schedule() -> tuple[LatencyTrial, ...]:

    warmup = build_schedule(
        fixture_ids=LATENCY_FIXTURE_IDS,
        repetitions=WARMUP_REPETITIONS,
        seed=WARMUP_SEED,
    )

    measured = build_schedule(
        fixture_ids=LATENCY_FIXTURE_IDS,
        repetitions=MEASURED_REPETITIONS,
        seed=LATENCY_SEED,
    )

    return (
        tuple(
            LatencyTrial(
                identity=identity,
                warmup=True,
            )
            for identity in warmup
        )
        + tuple(
            LatencyTrial(
                identity=identity,
                warmup=False,
            )
            for identity in measured
        )
    )


def measure_workflow(
    *,
    trial,
    specification: LatencyTrial,
) -> LatencySample:

    identity = specification.identity

    if identity.fixture_id not in LATENCY_FIXTURE_IDS:

        raise LatencyBenchmarkError(
            "Latency measurement requires "
            "a valid scheduling fixture."
        )

    fixture = FIXTURE_MAP[
        identity.fixture_id
    ]

    if (
        fixture.expected_schedule is None
        or fixture.approval is not True
        or fixture.failure_mode != "normal"
        or fixture.execution_requests != 1
    ):

        raise LatencyBenchmarkError(
            "Invalid latency fixture conditions."
        )

    provider = trial.provider

    # Independent inspection remains outside
    # the measured workflow.

    before = inspect_calendar(
        provider.database_path
    )

    if before.events or before.operations:

        raise LatencyBenchmarkError(
            "Latency trial requires an empty calendar."
        )

    source_content = fixture.source_content

    model_output = fixture.model_output

    duration = fixture.original.duration_minutes

    approved = fixture.approval

    source_name = f"{fixture.fixture_id}.txt"

    if identity.architecture == "baseline":

        # BEGIN BASELINE TIMING

        started_ns = perf_counter_ns()

        event_key = uuid4()
        operation_id = uuid4()

        action = prepare_action(
            source_content=source_content,
            model_output=model_output,
            event_key=event_key,
            operation_id=operation_id,
            now=clock(),
            duration_minutes=duration,
        )

        result = execute_action(
            action,
            approved=approved,
            provider=provider,
        )

        finished_ns = perf_counter_ns()

        # END BASELINE TIMING

    elif identity.architecture == "nexuspilot":

        adapter = trial.adapter

        # BEGIN NEXUSPILOT TIMING

        started_ns = perf_counter_ns()

        source = adapter.ingest(
            source_name=source_name,
            content=source_content,
        )

        extraction_id = adapter.extract(
            document_version_id=source.version_id,
            source_content=source_content,
            model_output=model_output,
        )

        proposal = adapter.prepare(
            extraction_id=extraction_id,
            duration_minutes=duration,
        )

        adapter.authorize(
            proposal,
            approved=approved,
        )

        queued = adapter.enqueue(
            proposal_id=proposal.proposal_id,
        )

        result = adapter.dispatch(
            execution_id=queued.execution_id,
        )

        finished_ns = perf_counter_ns()

        # END NEXUSPILOT TIMING

        event_key = source.document_id

        operation_id = queued.execution_id

    else:

        raise LatencyBenchmarkError(
            "Unsupported architecture."
        )

    elapsed_ns = finished_ns - started_ns

    if elapsed_ns < 0:

        raise LatencyBenchmarkError(
            "Invalid monotonic clock measurement."
        )

    # All independent verification happens
    # after the performance clock has stopped.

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
        reported_status=result.status,
    )

    return LatencySample(
        trial=specification,
        elapsed_ns=elapsed_ns,
        reported_status=result.status,
        event_key=str(event_key),
        operation_id=str(operation_id),
        before=before,
        after=after,
        evaluation=evaluation,
    )


def run_latency_trial(
    *,
    factory,
    specification: LatencyTrial,
) -> LatencySample:

    # Isolation setup and cleanup are excluded
    # from measured workflow latency.

    with isolated_trial(
        factory=factory,
        clock=clock,
    ) as trial:

        return measure_workflow(
            trial=trial,
            specification=specification,
        )


def calculate_statistics(
    durations_ns: tuple[int, ...],
) -> LatencyStatistics:

    if not durations_ns:

        raise ValueError(
            "At least one duration is required."
        )

    if any(
        type(duration) is not int
        or duration < 0
        for duration in durations_ns
    ):

        raise ValueError(
            "Durations must be non-negative integers."
        )

    ordered = sorted(durations_ns)

    count = len(ordered)

    # Nearest-rank percentile:
    # ceil(0.95 * sample count), using 1-based ranks.

    p95_index = ceil(
        0.95 * count
    ) - 1

    return LatencyStatistics(
        count=count,
        minimum_ms=ordered[0] / 1_000_000,
        maximum_ms=ordered[-1] / 1_000_000,
        median_ms=median(ordered) / 1_000_000,
        p95_ms=ordered[p95_index] / 1_000_000,
    )


def summarize_latency(
    samples: tuple[LatencySample, ...],
) -> dict:

    identities = [
        sample.trial.trial_id
        for sample in samples
    ]

    if len(identities) != len(set(identities)):

        raise LatencyBenchmarkError(
            "Duplicate latency sample identity."
        )

    summary = {}

    for architecture in (
        "baseline",
        "nexuspilot",
    ):

        warmup = [
            sample
            for sample in samples
            if (
                sample.trial.identity.architecture
                == architecture
                and sample.trial.warmup
            )
        ]

        measured = [
            sample
            for sample in samples
            if (
                sample.trial.identity.architecture
                == architecture
                and not sample.trial.warmup
            )
        ]

        unsuccessful = [
            sample
            for sample in measured
            if not sample.successful
        ]

        failed_warmup = [
            sample
            for sample in warmup
            if not sample.successful
        ]

        statistics = None

        # Do not silently exclude unsuccessful
        # measured executions from latency statistics.

        if (
            measured
            and not unsuccessful
            and not failed_warmup
        ):

            statistics = calculate_statistics(
                tuple(
                    sample.elapsed_ns
                    for sample in measured
                )
            )

        summary[architecture] = {
            "warmup_trials": len(warmup),
            "failed_warmup_trials": len(failed_warmup),
            "measured_trials": len(measured),
            "successful_trials": (
                len(measured) - len(unsuccessful)
            ),
            "unsuccessful_trials": len(unsuccessful),
            "statistics": statistics,
        }

    return summary
