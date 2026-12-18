from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter_ns
from typing import Literal, TypeVar
from unittest.mock import patch
from uuid import UUID

from backend.app.providers.calendar_provider import (
    CalendarEventDetails,
    SimulatedCalendarProvider,
)

from benchmarks.evaluator import inspect_calendar


CallType = Literal["create", "update", "lookup"]

T = TypeVar("T")


@dataclass(frozen=True)
class ProviderCall:

    sequence: int
    call_type: CallType

    event_key: str
    operation_id: str | None

    committed_before: bool | None

    outcome: str
    elapsed_ns: int


class ProviderTrace:

    def __init__(self):

        self._calls: list[ProviderCall] = []

    @property
    def calls(self) -> tuple[ProviderCall, ...]:

        return tuple(self._calls)

    @property
    def mutation_requests(self) -> int:

        return sum(
            call.call_type in ("create", "update")
            for call in self._calls
        )

    @property
    def lookup_requests(self) -> int:

        return sum(
            call.call_type == "lookup"
            for call in self._calls
        )

    @property
    def already_committed_mutation_requests(
        self,
    ) -> int:

        return sum(
            call.call_type in ("create", "update")
            and call.committed_before is True
            for call in self._calls
        )


@contextmanager
def instrument_calendar(
    provider: SimulatedCalendarProvider,
    *,
    observe_commits: bool = True,
) -> Iterator[ProviderTrace]:

    if getattr(
        provider,
        "_benchmark_trace_active",
        False,
    ):
        raise RuntimeError(
            "Provider instrumentation is already active."
        )

    trace = ProviderTrace()

    original_create = provider.create_event
    original_update = provider.update_event
    original_lookup = provider.get_event

    def invoke(
        *,
        call_type: CallType,
        event_key: UUID,
        operation_id: UUID | None,
        operation: Callable[[], T],
    ) -> T:

        committed_before = None

        if (
            observe_commits
            and operation_id is not None
        ):

            snapshot = inspect_calendar(
                provider.database_path
            )

            committed_before = any(
                item.operation_id == str(operation_id)
                for item in snapshot.operations
            )

        sequence = len(trace._calls) + 1

        started = perf_counter_ns()

        outcome = "returned"

        try:

            return operation()

        except BaseException as exc:

            outcome = type(exc).__name__

            raise

        finally:

            elapsed = perf_counter_ns() - started

            trace._calls.append(
                ProviderCall(
                    sequence=sequence,
                    call_type=call_type,
                    event_key=str(event_key),
                    operation_id=(
                        str(operation_id)
                        if operation_id is not None
                        else None
                    ),
                    committed_before=committed_before,
                    outcome=outcome,
                    elapsed_ns=elapsed,
                )
            )

    def traced_create(
        *,
        event_key: UUID,
        operation_id: UUID,
        details: CalendarEventDetails,
    ):

        return invoke(
            call_type="create",
            event_key=event_key,
            operation_id=operation_id,
            operation=lambda: original_create(
                event_key=event_key,
                operation_id=operation_id,
                details=details,
            ),
        )

    def traced_update(
        *,
        event_key: UUID,
        operation_id: UUID,
        external_event_id: str,
        expected_revision: int,
        details: CalendarEventDetails,
    ):

        return invoke(
            call_type="update",
            event_key=event_key,
            operation_id=operation_id,
            operation=lambda: original_update(
                event_key=event_key,
                operation_id=operation_id,
                external_event_id=external_event_id,
                expected_revision=expected_revision,
                details=details,
            ),
        )

    def traced_lookup(
        event_key: UUID,
    ):

        return invoke(
            call_type="lookup",
            event_key=event_key,
            operation_id=None,
            operation=lambda: original_lookup(
                event_key
            ),
        )

    # Temporarily wrap the actual instance methods.
    # All real provider behaviour is preserved.

    with (
        patch.object(
            provider,
            "_benchmark_trace_active",
            True,
            create=True,
        ),
        patch.object(
            provider,
            "create_event",
            traced_create,
        ),
        patch.object(
            provider,
            "update_event",
            traced_update,
        ),
        patch.object(
            provider,
            "get_event",
            traced_lookup,
        ),
    ):

        yield trace
