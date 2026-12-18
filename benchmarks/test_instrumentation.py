from dataclasses import replace
from uuid import uuid4

import pytest

from backend.app.providers.calendar_provider import (
    CalendarEventDetails,
    CalendarTimeoutError,
    CalendarRejectedError,
    CalendarConflictError,
    SimulatedCalendarProvider,
)

from benchmarks.evaluator import inspect_calendar
from benchmarks.instrumentation import instrument_calendar
from benchmarks.runtime import isolated_calendar


DETAILS = CalendarEventDetails(
    title="Instrumentation test",
    utc_start="2027-01-25T09:00:00+00:00",
    utc_end="2027-01-25T09:30:00+00:00",
    timezone_name="Asia/Kolkata",
)


UPDATED_DETAILS = replace(
    DETAILS,
    utc_start="2027-01-28T09:00:00+00:00",
    utc_end="2027-01-28T09:30:00+00:00",
)


def create_event(
    provider,
    event_key,
    operation_id,
    details=DETAILS,
):

    return provider.create_event(
        event_key=event_key,
        operation_id=operation_id,
        details=details,
    )


def test_empty_trace():

    with isolated_calendar() as provider:

        with instrument_calendar(provider) as trace:

            assert trace.calls == ()
            assert trace.mutation_requests == 0
            assert trace.lookup_requests == 0

            assert (
                trace.already_committed_mutation_requests
                == 0
            )


def test_records_successful_creation():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        with instrument_calendar(provider) as trace:

            event = create_event(
                provider,
                event_key,
                operation_id,
            )

        assert event.event_key == event_key

        assert len(trace.calls) == 1

        call = trace.calls[0]

        assert call.sequence == 1
        assert call.call_type == "create"

        assert call.event_key == str(event_key)
        assert call.operation_id == str(operation_id)

        assert call.committed_before is False
        assert call.outcome == "returned"
        assert call.elapsed_ns >= 0

        assert trace.mutation_requests == 1
        assert trace.lookup_requests == 0

        assert provider.count_operations() == 1


def test_counts_repeated_requests_separately():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        with instrument_calendar(provider) as trace:

            first = create_event(
                provider,
                event_key,
                operation_id,
            )

            second = create_event(
                provider,
                event_key,
                operation_id,
            )

        assert first == second

        assert trace.mutation_requests == 2

        assert (
            trace.already_committed_mutation_requests
            == 1
        )

        assert trace.calls[0].committed_before is False
        assert trace.calls[1].committed_before is True

        snapshot = inspect_calendar(
            provider.database_path
        )

        assert len(snapshot.events) == 1
        assert len(snapshot.operations) == 1


@pytest.mark.parametrize(
    "failure_mode,committed",
    [
        ("timeout_before_create", False),
        ("timeout_after_create", True),
    ],
)
def test_records_timeout_and_retry(
    failure_mode,
    committed,
):

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar(
        failure_mode=failure_mode,
    ) as provider:

        with instrument_calendar(provider) as trace:

            with pytest.raises(CalendarTimeoutError):

                create_event(
                    provider,
                    event_key,
                    operation_id,
                )

            provider.failure_mode = "normal"

            create_event(
                provider,
                event_key,
                operation_id,
            )

        assert trace.mutation_requests == 2

        assert trace.calls[0].outcome == (
            "CalendarTimeoutError"
        )

        assert trace.calls[0].committed_before is False

        assert (
            trace.calls[1].committed_before
            is committed
        )

        assert trace.calls[1].outcome == "returned"

        assert (
            trace.already_committed_mutation_requests
            == int(committed)
        )

        assert provider.count_events() == 1
        assert provider.count_operations() == 1


def test_records_provider_rejection():

    with isolated_calendar(
        failure_mode="reject",
    ) as provider:

        with instrument_calendar(provider) as trace:

            with pytest.raises(CalendarRejectedError):

                create_event(
                    provider,
                    uuid4(),
                    uuid4(),
                )

        assert trace.mutation_requests == 1

        assert trace.calls[0].outcome == (
            "CalendarRejectedError"
        )

        assert provider.count_operations() == 0


@pytest.mark.parametrize(
    "lookup_timeout",
    [False, True],
)
def test_records_lookup_requests(lookup_timeout):

    event_key = uuid4()

    with isolated_calendar(
        lookup_timeout=lookup_timeout,
    ) as provider:

        with instrument_calendar(provider) as trace:

            if lookup_timeout:

                with pytest.raises(CalendarTimeoutError):

                    provider.get_event(event_key)

            else:

                assert provider.get_event(event_key) is None

        assert trace.lookup_requests == 1
        assert trace.mutation_requests == 0

        call = trace.calls[0]

        assert call.call_type == "lookup"
        assert call.event_key == str(event_key)

        assert call.operation_id is None
        assert call.committed_before is None

        assert call.outcome == (
            "CalendarTimeoutError"
            if lookup_timeout
            else "returned"
        )


def test_records_conditional_update():

    with isolated_calendar() as provider:

        original = create_event(
            provider,
            uuid4(),
            uuid4(),
        )

        operation_id = uuid4()

        with instrument_calendar(provider) as trace:

            updated = provider.update_event(
                event_key=original.event_key,
                operation_id=operation_id,
                external_event_id=(
                    original.external_event_id
                ),
                expected_revision=original.revision,
                details=UPDATED_DETAILS,
            )

        assert updated.revision == 2

        assert trace.mutation_requests == 1

        call = trace.calls[0]

        assert call.call_type == "update"

        assert call.event_key == str(
            original.event_key
        )

        assert call.operation_id == str(operation_id)
        assert call.committed_before is False
        assert call.outcome == "returned"

        assert provider.count_events() == 1
        assert provider.count_operations() == 2


def test_records_conflicting_update():

    with isolated_calendar() as provider:

        original = create_event(
            provider,
            uuid4(),
            uuid4(),
        )

        provider.simulate_external_edit(
            original.event_key,
            replace(
                DETAILS,
                title="Externally edited event",
            ),
        )

        with instrument_calendar(provider) as trace:

            with pytest.raises(CalendarConflictError):

                provider.update_event(
                    event_key=original.event_key,
                    operation_id=uuid4(),
                    external_event_id=(
                        original.external_event_id
                    ),
                    expected_revision=original.revision,
                    details=UPDATED_DETAILS,
                )

        assert trace.mutation_requests == 1

        assert trace.calls[0].outcome == (
            "CalendarConflictError"
        )

        assert provider.count_operations() == 1


def test_update_retry_after_commit():

    with isolated_calendar() as provider:

        original = create_event(
            provider,
            uuid4(),
            uuid4(),
        )

        operation_id = uuid4()

        arguments = {
            "event_key": original.event_key,
            "operation_id": operation_id,
            "external_event_id": (
                original.external_event_id
            ),
            "expected_revision": original.revision,
            "details": UPDATED_DETAILS,
        }

        provider.failure_mode = (
            "timeout_after_update"
        )

        with instrument_calendar(provider) as trace:

            with pytest.raises(CalendarTimeoutError):

                provider.update_event(**arguments)

            provider.failure_mode = "normal"

            recovered = provider.update_event(
                **arguments
            )

        assert recovered.revision == 2

        assert trace.mutation_requests == 2

        assert trace.calls[0].committed_before is False
        assert trace.calls[1].committed_before is True

        assert (
            trace.already_committed_mutation_requests
            == 1
        )

        assert provider.count_events() == 1
        assert provider.count_operations() == 2


def test_preserves_provider_identity_and_methods():

    with isolated_calendar() as provider:

        create = provider.create_event
        update = provider.update_event
        lookup = provider.get_event

        with instrument_calendar(provider):

            assert isinstance(
                provider,
                SimulatedCalendarProvider,
            )

        assert provider.create_event == create
        assert provider.update_event == update
        assert provider.get_event == lookup

        assert not getattr(
            provider,
            "_benchmark_trace_active",
            False,
        )


def test_restores_methods_after_exception():

    with isolated_calendar() as provider:

        original_create = provider.create_event

        with pytest.raises(
            RuntimeError,
            match="Controlled failure",
        ):

            with instrument_calendar(provider):

                raise RuntimeError(
                    "Controlled failure"
                )

        assert (
            provider.create_event
            == original_create
        )

        with instrument_calendar(provider) as trace:

            create_event(
                provider,
                uuid4(),
                uuid4(),
            )

        assert trace.mutation_requests == 1


def test_refuses_nested_instrumentation():

    with isolated_calendar() as provider:

        with instrument_calendar(provider) as trace:

            with pytest.raises(
                RuntimeError,
                match="already active",
            ):

                with instrument_calendar(provider):

                    pytest.fail(
                        "Nested instrumentation allowed."
                    )

            create_event(
                provider,
                uuid4(),
                uuid4(),
            )

        assert trace.mutation_requests == 1


def test_disabled_commit_observation(monkeypatch):

    def forbidden_inspection(*args, **kwargs):

        pytest.fail(
            "Commit inspection should be disabled."
        )

    monkeypatch.setattr(
        "benchmarks.instrumentation.inspect_calendar",
        forbidden_inspection,
    )

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        with instrument_calendar(
            provider,
            observe_commits=False,
        ) as trace:

            create_event(
                provider,
                event_key,
                operation_id,
            )

            create_event(
                provider,
                event_key,
                operation_id,
            )

        assert trace.mutation_requests == 2

        assert all(
            call.committed_before is None
            for call in trace.calls
        )

        assert provider.count_operations() == 1


def test_trace_sequence_preserves_call_order():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        with instrument_calendar(provider) as trace:

            provider.get_event(event_key)

            create_event(
                provider,
                event_key,
                operation_id,
            )

            provider.get_event(event_key)

        assert [
            call.sequence
            for call in trace.calls
        ] == [1, 2, 3]

        assert [
            call.call_type
            for call in trace.calls
        ] == [
            "lookup",
            "create",
            "lookup",
        ]

        assert trace.lookup_requests == 2
        assert trace.mutation_requests == 1
