import json
import os
import subprocess
import sys

from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch
from uuid import UUID

from backend.app.providers.calendar_provider import (
    CalendarEventDetails,
    SimulatedCalendarProvider,
)

from benchmarks.baseline import (
    BaselineAction,
    execute_action,
)

from benchmarks.evaluator import inspect_calendar

from benchmarks.fixtures import REFERENCE_NOW

from benchmarks.nexuspilot_adapter import (
    NexusPilotAdapter,
)

from benchmarks.runtime import (
    BenchmarkIsolationError,
    open_benchmark_database,
)


INTERRUPTION_EXIT_CODE = 73

WORKER_TIMEOUT_SECONDS = 30

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class InterruptionEvidence:

    worker_pid: int
    exit_code: int

    event_key: str
    operation_id: str
    external_event_id: str

    mutation_requests: int

    commit_marker_observed: bool
    elapsed_ns: int


def validate_calendar_path(
    database_path: str | Path,
) -> Path:

    path = Path(
        database_path
    ).resolve(strict=True)

    if (
        not path.is_file()
        or path.name != "calendar.sqlite3"
        or not path.parent.name.startswith(
            "nexuspilot-benchmark-"
        )
    ):

        raise BenchmarkIsolationError(
            "Interruption requires an isolated "
            "benchmark calendar."
        )

    return path


def require_empty_calendar(path: Path) -> None:

    snapshot = inspect_calendar(path)

    if snapshot.events or snapshot.operations:

        raise BenchmarkIsolationError(
            "Interruption requires an empty "
            "initial calendar."
        )


def emit_marker(**values) -> None:

    print(
        json.dumps(values, sort_keys=True),
        flush=True,
    )


def launch_worker(
    database_path: str | Path,
    request: dict,
) -> InterruptionEvidence:

    path = validate_calendar_path(
        database_path
    )

    require_empty_calendar(path)

    payload = {
        **request,
        "database_path": str(path),
    }

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmarks.interruption_worker",
        ],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        cwd=PROJECT_ROOT,
        timeout=WORKER_TIMEOUT_SECONDS,
        check=False,
    )

    if (
        completed.returncode
        != INTERRUPTION_EXIT_CODE
    ):

        raise RuntimeError(
            "Interruption worker did not reach "
            "the expected termination boundary. "
            f"Exit code: {completed.returncode}. "
            f"Diagnostic: {completed.stderr.strip()}"
        )

    markers = [
        json.loads(line)
        for line in completed.stdout.splitlines()
        if line.strip()
    ]

    if len(markers) != 2:

        raise RuntimeError(
            "Unexpected interruption marker count."
        )

    started, committed = markers

    if (
        started.get("stage") != "mutation_started"
        or committed.get("stage") != "mutation_committed"
    ):

        raise RuntimeError(
            "Interruption markers are inconsistent."
        )

    for marker in markers:

        if (
            marker.get("event_key")
            != request["event_key"]
            or marker.get("operation_id")
            != request["operation_id"]
        ):

            raise RuntimeError(
                "Interrupted operation identity mismatch."
            )

    worker_pid = committed["worker_pid"]

    if (
        worker_pid == os.getpid()
        or worker_pid != started["worker_pid"]
    ):

        raise RuntimeError(
            "Independent worker identity not verified."
        )

    # Independently confirm the committed mutation.
    # Do not rely solely on worker markers.

    snapshot = inspect_calendar(path)

    if (
        len(snapshot.events) != 1
        or len(snapshot.operations) != 1
    ):

        raise RuntimeError(
            "Unexpected post-interruption calendar state."
        )

    event = snapshot.events[0]
    operation = snapshot.operations[0]

    if (
        event.event_key != request["event_key"]
        or event.operation_id != request["operation_id"]
        or operation.operation_id
        != request["operation_id"]
        or operation.event_key
        != request["event_key"]
        or operation.operation_type != "create"
        or operation.expected_revision != 0
        or operation.result_revision != 1
        or event.revision != 1
        or event.external_event_id
        != committed["external_event_id"]
        or operation.external_event_id
        != event.external_event_id
    ):

        raise RuntimeError(
            "Committed interruption evidence mismatch."
        )

    return InterruptionEvidence(
        worker_pid=worker_pid,
        exit_code=completed.returncode,
        event_key=event.event_key,
        operation_id=event.operation_id,
        external_event_id=event.external_event_id,
        mutation_requests=1,
        commit_marker_observed=True,
        elapsed_ns=committed["elapsed_ns"],
    )


def interrupt_baseline(
    *,
    action: BaselineAction,
    provider: SimulatedCalendarProvider,
    approved: bool,
) -> InterruptionEvidence:

    if approved is not True:

        raise ValueError(
            "An approved action is required."
        )

    if action.previous_event is not None:

        raise ValueError(
            "Interruption currently supports creation only."
        )

    return launch_worker(
        provider.database_path,
        {
            "architecture": "baseline",
            "event_key": str(action.event_key),
            "operation_id": str(action.operation_id),
            "details": asdict(action.details),
            "approved": approved,
        },
    )


def interrupt_nexuspilot(
    *,
    execution_id: UUID,
    event_key: UUID,
    provider: SimulatedCalendarProvider,
    password: str,
) -> InterruptionEvidence:

    if not password or not password.strip():

        raise BenchmarkIsolationError(
            "Explicit benchmark credentials required."
        )

    # Credentials are transmitted through stdin.
    # Never put them in command-line arguments.

    return launch_worker(
        provider.database_path,
        {
            "architecture": "nexuspilot",
            "event_key": str(event_key),
            "operation_id": str(execution_id),
            "password": password,
        },
    )


def worker_main() -> None:

    request = json.load(sys.stdin)

    path = validate_calendar_path(
        request["database_path"]
    )

    require_empty_calendar(path)

    provider = SimulatedCalendarProvider(path)

    expected_event_key = UUID(
        request["event_key"]
    )

    expected_operation_id = UUID(
        request["operation_id"]
    )

    original_create = provider.create_event

    def create_then_interrupt(
        *,
        event_key: UUID,
        operation_id: UUID,
        details: CalendarEventDetails,
    ):

        if (
            event_key != expected_event_key
            or operation_id != expected_operation_id
        ):

            raise BenchmarkIsolationError(
                "Unexpected worker operation identity."
            )

        emit_marker(
            stage="mutation_started",
            worker_pid=os.getpid(),
            event_key=str(event_key),
            operation_id=str(operation_id),
        )

        started_ns = perf_counter_ns()

        event = original_create(
            event_key=event_key,
            operation_id=operation_id,
            details=details,
        )

        elapsed_ns = perf_counter_ns() - started_ns

        # The provider has committed both the event
        # and its operation history at this point.

        emit_marker(
            stage="mutation_committed",
            worker_pid=os.getpid(),
            event_key=str(event_key),
            operation_id=str(operation_id),
            external_event_id=event.external_event_id,
            elapsed_ns=elapsed_ns,
        )

        # Terminate only this dedicated child process.
        # No exception handlers or finally blocks run.
        # The agent never receives the provider result.

        os._exit(INTERRUPTION_EXIT_CODE)

    with patch.object(
        provider,
        "create_event",
        create_then_interrupt,
    ):

        architecture = request["architecture"]

        if architecture == "baseline":

            action = BaselineAction(
                event_key=expected_event_key,
                operation_id=expected_operation_id,
                details=CalendarEventDetails(
                    **request["details"]
                ),
            )

            execute_action(
                action,
                approved=request["approved"],
                provider=provider,
            )

        elif architecture == "nexuspilot":

            with open_benchmark_database(
                request["password"]
            ) as factory:

                adapter = NexusPilotAdapter(
                    factory=factory,
                    provider=provider,
                    clock=lambda: REFERENCE_NOW,
                )

                record = adapter.read_execution(
                    expected_operation_id
                )

                if (
                    record.status != "queued"
                    or record.calendar_event_key
                    != expected_event_key
                ):

                    raise BenchmarkIsolationError(
                        "Expected a queued benchmark "
                        "calendar execution."
                    )

                adapter.dispatch(
                    execution_id=expected_operation_id,
                )

        else:

            raise ValueError(
                "Unsupported interruption architecture."
            )

    # Reaching this point means the interruption
    # boundary was not triggered.

    raise RuntimeError(
        "Worker unexpectedly completed normally."
    )


if __name__ == "__main__":

    try:

        worker_main()

    except Exception as exc:

        # Avoid exposing credentials or request payloads.

        print(
            f"Worker error: {type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )

        sys.exit(1)
