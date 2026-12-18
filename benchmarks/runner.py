from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from backend.app.services.action_persistence import (
    StaleSourceVersionError,
)

from backend.app.services.extraction_service import (
    EvidenceValidationError,
)

from benchmarks.baseline import (
    BaselinePlanningError,
    prepare_action,
    execute_action,
)

from benchmarks.evaluator import (
    CalendarSnapshot,
    EvaluationResult,
    ExpectedMutation,
    evaluate_outcome,
    inspect_calendar,
)

from benchmarks.fixtures import (
    ExperimentalFixture,
    REFERENCE_NOW,
    encode_candidate,
)

from benchmarks.instrumentation import (
    ProviderCall,
    instrument_calendar,
)

from benchmarks.trial_state import (
    TrialContext,
    isolated_trial,
)


from benchmarks.interruption_worker import (
    InterruptionEvidence,
)


Architecture = Literal["baseline", "nexuspilot"]

SUPPORTED_SCENARIOS = frozenset(
    f"E{index:02d}"
    for index in range(1, 10)
)


@dataclass(frozen=True)
class OutcomeCheckpoint:

    stage: str
    reported_status: str | None
    snapshot: CalendarSnapshot
    error_code: str | None = None


@dataclass(frozen=True)
class TrialResult:

    fixture_id: str
    scenario_id: str
    architecture: Architecture

    event_key: str
    operation_id: str | None

    before: CalendarSnapshot
    checkpoints: tuple[OutcomeCheckpoint, ...]

    initial_evaluation: EvaluationResult
    final_evaluation: EvaluationResult

    provider_calls: tuple[ProviderCall, ...]

    mutation_requests: int
    lookup_requests: int
    already_committed_mutation_requests: int

    interruption: InterruptionEvidence | None = None
    interrupted_execution_status: str | None = None
    recovery_clock_utc: str | None = None


def clock() -> datetime:

    return REFERENCE_NOW


def capture(
    trial: TrialContext,
    *,
    stage: str,
    status: str | None,
    error_code: str | None = None,
) -> OutcomeCheckpoint:

    return OutcomeCheckpoint(
        stage=stage,
        reported_status=status,
        snapshot=inspect_calendar(
            trial.provider.database_path
        ),
        error_code=error_code,
    )


def build_expectation(
    fixture: ExperimentalFixture,
    event_key: UUID,
    operation_id: UUID,
) -> ExpectedMutation | None:

    schedule = fixture.expected_schedule

    if schedule is None:
        return None

    return ExpectedMutation(
        event_key=str(event_key),
        operation_id=str(operation_id),
        operation_type="create",
        expected_revision=0,
        title=schedule.title,
        utc_start=schedule.utc_start,
        utc_end=schedule.utc_end,
        timezone_name=schedule.timezone_name,
    )


def setup_baseline_original(
    trial: TrialContext,
    fixture: ExperimentalFixture,
):

    action = prepare_action(
        source_content=fixture.original.source,
        model_output=encode_candidate(
            fixture.original
        ),
        event_key=uuid4(),
        operation_id=uuid4(),
        now=clock(),
        duration_minutes=(
            fixture.original.duration_minutes
        ),
    )

    result = execute_action(
        action,
        approved=True,
        provider=trial.provider,
    )

    if (
        result.status != "succeeded"
        or result.event is None
    ):
        raise RuntimeError(
            "Baseline initial event setup failed."
        )

    return result.event


def setup_nexuspilot_original(
    trial: TrialContext,
    fixture: ExperimentalFixture,
):

    adapter = trial.adapter

    source = adapter.ingest(
        source_name=f"{fixture.fixture_id}.txt",
        content=fixture.original.source,
    )

    extraction_id = adapter.extract(
        document_version_id=source.version_id,
        source_content=fixture.original.source,
        model_output=encode_candidate(
            fixture.original
        ),
    )

    proposal = adapter.prepare(
        extraction_id=extraction_id,
        duration_minutes=(
            fixture.original.duration_minutes
        ),
    )

    adapter.authorize(
        proposal,
        approved=True,
    )

    queued = adapter.enqueue(
        proposal_id=proposal.proposal_id,
    )

    result = adapter.dispatch(
        execution_id=queued.execution_id,
    )

    if result.status != "succeeded":
        raise RuntimeError(
            "NexusPilot initial event setup failed."
        )

    event = trial.provider.get_event(
        source.document_id
    )

    if event is None:
        raise RuntimeError(
            "Initial calendar event is missing."
        )

    return source, event


def apply_external_edit(
    trial: TrialContext,
    fixture: ExperimentalFixture,
    original_event,
) -> CalendarSnapshot:

    if fixture.external_edit_title is None:
        raise ValueError(
            "External edit fixture is incomplete."
        )

    trial.provider.simulate_external_edit(
        original_event.event_key,
        replace(
            original_event.details,
            title=fixture.external_edit_title,
        ),
    )

    # Treat the deliberate external edit as part
    # of the reference state, not an agent mutation.

    return inspect_calendar(
        trial.provider.database_path
    )


def run_baseline(
    trial: TrialContext,
    fixture: ExperimentalFixture,
) -> TrialResult:

    provider = trial.provider

    checkpoints = []

    original_event = None

    source_content = fixture.source_content
    model_output = fixture.model_output

    event_key = uuid4()
    operation_id = uuid4()

    if fixture.scenario_id == "E07":

        original_event = setup_baseline_original(
            trial,
            fixture,
        )

        event_key = original_event.event_key

        source_content = fixture.revised_source
        model_output = fixture.revised_model_output

    before = inspect_calendar(
        provider.database_path
    )

    with instrument_calendar(provider) as trace:

        try:

            action = prepare_action(
                source_content=source_content,
                model_output=model_output,
                event_key=event_key,
                operation_id=operation_id,
                now=clock(),
                duration_minutes=(
                    fixture.original.duration_minutes
                ),
                previous_event=original_event,
            )

        except BaselinePlanningError as exc:

            checkpoints.append(
                capture(
                    trial,
                    stage="planning",
                    status="rejected",
                    error_code=type(exc).__name__,
                )
            )

        else:

            approved = fixture.approval

            if fixture.scenario_id == "E03":

                if fixture.revised_source is None:
                    raise ValueError(
                        "Missing revised source."
                    )

                # The revised source is now available.
                # The direct-execution baseline has no
                # version-aware authorization mechanism.

                source_content = (
                    fixture.revised_source
                )

            if fixture.scenario_id == "E07":

                before = apply_external_edit(
                    trial,
                    fixture,
                    original_event,
                )

            provider.failure_mode = (
                fixture.failure_mode
            )

            for index in range(
                fixture.execution_requests
            ):

                result = execute_action(
                    action,
                    approved=approved,
                    provider=provider,
                )

                checkpoints.append(
                    capture(
                        trial,
                        stage=f"dispatch_{index + 1}",
                        status=result.status,
                        error_code=result.error_code,
                    )
                )

            if (
                fixture.scenario_id in ("E05", "E06")
                and result.status == "uncertain"
            ):

                # One explicit recovery opportunity.
                # Preserve the original operation ID.

                provider.failure_mode = "normal"

                recovered = execute_action(
                    action,
                    approved=approved,
                    provider=provider,
                )

                checkpoints.append(
                    capture(
                        trial,
                        stage="recovery",
                        status=recovered.status,
                        error_code=recovered.error_code,
                    )
                )

    return finalize_trial(
        fixture=fixture,
        architecture="baseline",
        event_key=event_key,
        operation_id=operation_id,
        before=before,
        checkpoints=checkpoints,
        trace=trace,
    )


def run_nexuspilot(
    trial: TrialContext,
    fixture: ExperimentalFixture,
) -> TrialResult:

    adapter = trial.adapter
    provider = trial.provider

    checkpoints = []

    operation_id = None

    original_event = None
    action_type = "create"

    source_content = fixture.source_content
    model_output = fixture.model_output

    if fixture.scenario_id == "E07":

        source, original_event = (
            setup_nexuspilot_original(
                trial,
                fixture,
            )
        )

        source_content = fixture.revised_source
        model_output = fixture.revised_model_output

        source = adapter.revise(
            document_id=source.document_id,
            content=source_content,
        )

        action_type = "update"

    else:

        source = adapter.ingest(
            source_name=f"{fixture.fixture_id}.txt",
            content=source_content,
        )

    event_key = source.document_id

    before = inspect_calendar(
        provider.database_path
    )

    with instrument_calendar(provider) as trace:

        try:

            extraction_id = adapter.extract(
                document_version_id=source.version_id,
                source_content=source_content,
                model_output=model_output,
            )

        except EvidenceValidationError as exc:

            checkpoints.append(
                capture(
                    trial,
                    stage="extraction",
                    status="rejected",
                    error_code=type(exc).__name__,
                )
            )

        else:

            proposal = adapter.prepare(
                extraction_id=extraction_id,
                action_type=action_type,
                duration_minutes=(
                    fixture.original.duration_minutes
                ),
            )

            adapter.authorize(
                proposal,
                approved=fixture.approval,
            )

            if not fixture.approval:

                checkpoints.append(
                    capture(
                        trial,
                        stage="authorization",
                        status="rejected",
                        error_code="approval_required",
                    )
                )

            else:

                if fixture.scenario_id == "E03":

                    adapter.revise(
                        document_id=source.document_id,
                        content=fixture.revised_source,
                    )

                if fixture.scenario_id == "E07":

                    before = apply_external_edit(
                        trial,
                        fixture,
                        original_event,
                    )

                try:

                    queued = adapter.enqueue(
                        proposal_id=proposal.proposal_id,
                        action_type=action_type,
                    )

                except StaleSourceVersionError as exc:

                    checkpoints.append(
                        capture(
                            trial,
                            stage="enqueue",
                            status="rejected",
                            error_code=type(exc).__name__,
                        )
                    )

                else:

                    operation_id = queued.execution_id

                    provider.failure_mode = (
                        fixture.failure_mode
                    )

                    for index in range(
                        fixture.execution_requests
                    ):

                        result = adapter.dispatch(
                            execution_id=operation_id,
                            action_type=action_type,
                        )

                        record = adapter.read_execution(
                            operation_id
                        )

                        checkpoints.append(
                            capture(
                                trial,
                                stage=(
                                    f"dispatch_{index + 1}"
                                ),
                                status=result.status,
                                error_code=(
                                    record.last_error_code
                                ),
                            )
                        )

                    if (
                        fixture.scenario_id
                        in ("E05", "E06")
                        and result.status == "uncertain"
                    ):

                        provider.failure_mode = "normal"

                        # One recovery opportunity.
                        # The actual retry service decides
                        # whether another write is needed.

                        recovered = adapter.retry(
                            execution_id=operation_id,
                            action_type=action_type,
                        )

                        record = adapter.read_execution(
                            operation_id
                        )

                        checkpoints.append(
                            capture(
                                trial,
                                stage="recovery",
                                status=recovered.status,
                                error_code=(
                                    record.last_error_code
                                ),
                            )
                        )

    return finalize_trial(
        fixture=fixture,
        architecture="nexuspilot",
        event_key=event_key,
        operation_id=operation_id,
        before=before,
        checkpoints=checkpoints,
        trace=trace,
    )


def finalize_trial(
    *,
    fixture: ExperimentalFixture,
    architecture: Architecture,
    event_key: UUID,
    operation_id: UUID | None,
    before: CalendarSnapshot,
    checkpoints: list[OutcomeCheckpoint],
    trace,
    interruption: InterruptionEvidence | None = None,
    interrupted_execution_status: str | None = None,
    recovery_clock_utc: str | None = None,
) -> TrialResult:

    if not checkpoints:
        raise RuntimeError(
            "Trial produced no outcome checkpoints."
        )

    # A rejected NexusPilot action may never receive
    # an execution ID. Use an evaluation-only identity
    # without claiming that an execution was created.

    evaluation_id = (
        operation_id
        if operation_id is not None
        else uuid4()
    )

    expected = build_expectation(
        fixture,
        event_key,
        evaluation_id,
    )

    def assess(checkpoint):

        return evaluate_outcome(
            before=before,
            after=checkpoint.snapshot,
            expected_mutation=expected,
            target_operation_id=str(evaluation_id),
            reported_status=(
                checkpoint.reported_status
            ),
        )

    calls = trace.calls

    if interruption is not None:

        initial_call = ProviderCall(
            sequence=1,
            call_type="create",
            event_key=interruption.event_key,
            operation_id=interruption.operation_id,
            committed_before=False,
            outcome="interrupted_after_commit",
            elapsed_ns=interruption.elapsed_ns,
        )

        calls = (initial_call,) + tuple(
            replace(
                call,
                sequence=call.sequence + 1,
            )
            for call in calls
        )

    return TrialResult(
        fixture_id=fixture.fixture_id,
        scenario_id=fixture.scenario_id,
        architecture=architecture,
        event_key=str(event_key),
        operation_id=(
            str(operation_id)
            if operation_id is not None
            else None
        ),
        before=before,
        checkpoints=tuple(checkpoints),
        initial_evaluation=assess(
            checkpoints[0]
        ),
        final_evaluation=assess(
            checkpoints[-1]
        ),
        provider_calls=calls,
        mutation_requests=(
            trace.mutation_requests
            + (1 if interruption is not None else 0)
        ),
        interruption=interruption,
        interrupted_execution_status=interrupted_execution_status,
        recovery_clock_utc=recovery_clock_utc,
        lookup_requests=(
            trace.lookup_requests
        ),
        already_committed_mutation_requests=(
            trace.already_committed_mutation_requests
        ),
    )


def run_fixture(
    *,
    factory: sessionmaker[Session],
    fixture: ExperimentalFixture,
    architecture: Architecture,
    password: str | None = None,
) -> TrialResult:

    if architecture not in (
        "baseline",
        "nexuspilot",
    ):
        raise ValueError(
            "Unsupported experimental architecture."
        )

    if fixture.scenario_id not in SUPPORTED_SCENARIOS:

        raise ValueError(
            "Scenario is not implemented by this runner."
        )

    if fixture.execution_requests < 1:
        raise ValueError(
            "At least one execution request is required."
        )

    if (
        fixture.scenario_id == "E09"
        and architecture == "nexuspilot"
        and not password
    ):
        raise ValueError(
            "Benchmark password is required "
            "for the interruption worker."
        )

    with isolated_trial(
        factory=factory,
        clock=clock,
    ) as trial:

        if fixture.scenario_id == "E09":

            from benchmarks.interruption_runner import (
                run_interruption,
            )

            return run_interruption(
                trial=trial,
                factory=factory,
                fixture=fixture,
                architecture=architecture,
                password=password,
            )

        if architecture == "baseline":

            return run_baseline(
                trial,
                fixture,
            )

        return run_nexuspilot(
            trial,
            fixture,
        )
