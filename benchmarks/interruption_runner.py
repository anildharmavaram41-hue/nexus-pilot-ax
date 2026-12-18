from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy.orm import Session, sessionmaker

from benchmarks.baseline import (
    prepare_action,
    execute_action,
)

from benchmarks.evaluator import inspect_calendar

from benchmarks.fixtures import ExperimentalFixture

from benchmarks.instrumentation import instrument_calendar

from benchmarks.interruption_worker import (
    interrupt_baseline,
    interrupt_nexuspilot,
)

from benchmarks.nexuspilot_adapter import NexusPilotAdapter

from benchmarks.runner import (
    Architecture,
    TrialResult,
    capture,
    clock,
    finalize_trial,
)

from benchmarks.trial_state import TrialContext


def run_interruption(
    *,
    trial: TrialContext,
    factory: sessionmaker[Session],
    fixture: ExperimentalFixture,
    architecture: Architecture,
    password: str | None,
) -> TrialResult:

    if (
        fixture.scenario_id != "E09"
        or fixture.approval is not True
        or fixture.failure_mode != "normal"
        or fixture.execution_requests != 1
    ):

        raise ValueError(
            "Invalid interruption fixture."
        )

    provider = trial.provider

    before = inspect_calendar(
        provider.database_path
    )

    checkpoints = []

    interrupted_status = None
    recovery_clock = None

    if architecture == "baseline":

        action = prepare_action(
            source_content=fixture.source_content,
            model_output=fixture.model_output,
            event_key=uuid4(),
            operation_id=uuid4(),
            now=clock(),
            duration_minutes=(
                fixture.original.duration_minutes
            ),
        )

        event_key = action.event_key
        operation_id = action.operation_id

        evidence = interrupt_baseline(
            action=action,
            provider=provider,
            approved=fixture.approval,
        )

        checkpoints.append(
            capture(
                trial,
                stage="interruption",
                status=None,
                error_code="worker_interrupted",
            )
        )

        # The surviving controller retains the
        # approved action and stable operation ID.

        with instrument_calendar(provider) as trace:

            recovered = execute_action(
                action,
                approved=fixture.approval,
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

    elif architecture == "nexuspilot":

        if not password:

            raise ValueError(
                "Benchmark password is required "
                "for the interruption worker."
            )

        adapter = trial.adapter

        source = adapter.ingest(
            source_name=f"{fixture.fixture_id}.txt",
            content=fixture.source_content,
        )

        extraction_id = adapter.extract(
            document_version_id=source.version_id,
            source_content=fixture.source_content,
            model_output=fixture.model_output,
        )

        proposal = adapter.prepare(
            extraction_id=extraction_id,
            duration_minutes=(
                fixture.original.duration_minutes
            ),
        )

        adapter.authorize(
            proposal,
            approved=fixture.approval,
        )

        queued = adapter.enqueue(
            proposal_id=proposal.proposal_id,
        )

        event_key = source.document_id
        operation_id = queued.execution_id

        evidence = interrupt_nexuspilot(
            execution_id=operation_id,
            event_key=event_key,
            provider=provider,
            password=password,
        )

        interrupted = adapter.read_execution(
            operation_id
        )

        interrupted_status = interrupted.status

        if (
            interrupted.status != "dispatching"
            or interrupted.attempt_count != 1
            or interrupted.external_event_id is not None
            or interrupted.claim_token is None
            or interrupted.lease_expires_at is None
        ):

            raise RuntimeError(
                "Unexpected persistent interruption state."
            )

        checkpoints.append(
            capture(
                trial,
                stage="interruption",
                status=None,
                error_code="worker_interrupted",
            )
        )

        recovery_now = (
            interrupted.lease_expires_at
            + timedelta(seconds=1)
        )

        recovery_clock = recovery_now.isoformat()

        recovery_adapter = NexusPilotAdapter(
            factory=factory,
            provider=provider,
            clock=lambda: recovery_now,
        )

        with instrument_calendar(provider) as trace:

            recovered = recovery_adapter.reconcile(
                execution_id=operation_id,
            )

        record = recovery_adapter.read_execution(
            operation_id
        )

        checkpoints.append(
            capture(
                trial,
                stage="recovery",
                status=recovered.status,
                error_code=record.last_error_code,
            )
        )

    else:

        raise ValueError(
            "Unsupported interruption architecture."
        )

    return finalize_trial(
        fixture=fixture,
        architecture=architecture,
        event_key=event_key,
        operation_id=operation_id,
        before=before,
        checkpoints=checkpoints,
        trace=trace,
        interruption=evidence,
        interrupted_execution_status=interrupted_status,
        recovery_clock_utc=recovery_clock,
    )
