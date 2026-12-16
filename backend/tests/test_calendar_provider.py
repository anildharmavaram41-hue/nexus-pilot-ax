from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from uuid import uuid4

import pytest

from backend.app.providers.calendar_provider import (
    CalendarConflictError,
    CalendarEventDetails,
    CalendarRejectedError,
    CalendarTimeoutError,
    SimulatedCalendarProvider,
)


DETAILS = CalendarEventDetails(
    title="technical interview",
    utc_start="2026-12-24T09:30:00+00:00",
    utc_end="2026-12-24T10:00:00+00:00",
    timezone_name="Asia/Kolkata",
)


@pytest.fixture
def calendar_context(tmp_path):

    database_path = (
        tmp_path / "simulated_calendar.sqlite3"
    )

    provider = SimulatedCalendarProvider(
        database_path
    )

    event_key = uuid4()
    operation_id = uuid4()

    return (
        provider,
        database_path,
        event_key,
        operation_id,
    )


def test_normal_event_creation(calendar_context):

    provider, _, event_key, operation_id = (
        calendar_context
    )

    event = provider.create_event(
        event_key=event_key,
        operation_id=operation_id,
        details=DETAILS,
    )

    assert event.external_event_id
    assert event.event_key == event_key
    assert event.operation_id == operation_id
    assert event.details == DETAILS
    assert event.revision == 1

    assert provider.count_events() == 1

    assert provider.get_event(event_key) == event


def test_event_survives_provider_restart(
    calendar_context,
):

    provider, path, event_key, operation_id = (
        calendar_context
    )

    original = provider.create_event(
        event_key=event_key,
        operation_id=operation_id,
        details=DETAILS,
    )

    restarted_provider = SimulatedCalendarProvider(
        path
    )

    recovered = restarted_provider.get_event(
        event_key
    )

    assert recovered == original

    assert restarted_provider.count_events() == 1


def test_timeout_before_creation(calendar_context):

    _, path, event_key, operation_id = (
        calendar_context
    )

    provider = SimulatedCalendarProvider(
        path,
        failure_mode="timeout_before_create",
    )

    with pytest.raises(
        CalendarTimeoutError,
        match="Calendar request timed out",
    ):

        provider.create_event(
            event_key=event_key,
            operation_id=operation_id,
            details=DETAILS,
        )

    assert provider.get_event(event_key) is None

    assert provider.count_events() == 0


def test_timeout_after_creation(calendar_context):

    _, path, event_key, operation_id = (
        calendar_context
    )

    provider = SimulatedCalendarProvider(
        path,
        failure_mode="timeout_after_create",
    )

    with pytest.raises(
        CalendarTimeoutError,
        match="Calendar request timed out",
    ):

        provider.create_event(
            event_key=event_key,
            operation_id=operation_id,
            details=DETAILS,
        )

    restarted_provider = SimulatedCalendarProvider(
        path
    )

    recovered = restarted_provider.get_event(
        event_key
    )

    assert recovered is not None
    assert recovered.operation_id == operation_id
    assert recovered.details == DETAILS

    assert restarted_provider.count_events() == 1


def test_confirmed_provider_rejection(
    calendar_context,
):

    _, path, event_key, operation_id = (
        calendar_context
    )

    provider = SimulatedCalendarProvider(
        path,
        failure_mode="reject",
    )

    with pytest.raises(CalendarRejectedError):

        provider.create_event(
            event_key=event_key,
            operation_id=operation_id,
            details=DETAILS,
        )

    assert provider.get_event(event_key) is None

    assert provider.count_events() == 0


def test_identical_request_is_idempotent(
    calendar_context,
):

    provider, _, event_key, operation_id = (
        calendar_context
    )

    first = provider.create_event(
        event_key=event_key,
        operation_id=operation_id,
        details=DETAILS,
    )

    second = provider.create_event(
        event_key=event_key,
        operation_id=operation_id,
        details=DETAILS,
    )

    assert first == second

    assert provider.count_events() == 1


def test_operation_cannot_change_payload(
    calendar_context,
):

    provider, _, event_key, operation_id = (
        calendar_context
    )

    original = provider.create_event(
        event_key=event_key,
        operation_id=operation_id,
        details=DETAILS,
    )

    modified = replace(
        DETAILS,
        title="different interview",
    )

    with pytest.raises(CalendarConflictError):

        provider.create_event(
            event_key=event_key,
            operation_id=operation_id,
            details=modified,
        )

    assert provider.get_event(event_key) == original

    assert provider.count_events() == 1


def test_new_operation_cannot_duplicate_event(
    calendar_context,
):

    provider, _, event_key, operation_id = (
        calendar_context
    )

    provider.create_event(
        event_key=event_key,
        operation_id=operation_id,
        details=DETAILS,
    )

    with pytest.raises(CalendarConflictError):

        provider.create_event(
            event_key=event_key,
            operation_id=uuid4(),
            details=DETAILS,
        )

    assert provider.count_events() == 1


def test_operation_cannot_target_another_event(
    calendar_context,
):

    provider, _, event_key, operation_id = (
        calendar_context
    )

    provider.create_event(
        event_key=event_key,
        operation_id=operation_id,
        details=DETAILS,
    )

    with pytest.raises(CalendarConflictError):

        provider.create_event(
            event_key=uuid4(),
            operation_id=operation_id,
            details=DETAILS,
        )

    assert provider.count_events() == 1


def test_external_modification_is_detectable(
    calendar_context,
):

    provider, path, event_key, operation_id = (
        calendar_context
    )

    original = provider.create_event(
        event_key=event_key,
        operation_id=operation_id,
        details=DETAILS,
    )

    changed_details = replace(
        DETAILS,
        title="externally modified interview",
    )

    provider.simulate_external_edit(
        event_key,
        changed_details,
    )

    restarted_provider = SimulatedCalendarProvider(
        path
    )

    current = restarted_provider.get_event(
        event_key
    )

    assert current.external_event_id == (
        original.external_event_id
    )

    assert current.revision == 2
    assert current.details != original.details

    with pytest.raises(CalendarConflictError):

        restarted_provider.create_event(
            event_key=event_key,
            operation_id=operation_id,
            details=DETAILS,
        )

    assert restarted_provider.get_event(
        event_key
    ) == current

    assert restarted_provider.count_events() == 1


def test_lookup_timeout_is_not_missing_event(
    calendar_context,
):

    provider, path, event_key, operation_id = (
        calendar_context
    )

    provider.create_event(
        event_key=event_key,
        operation_id=operation_id,
        details=DETAILS,
    )

    unavailable_provider = SimulatedCalendarProvider(
        path,
        lookup_timeout=True,
    )

    with pytest.raises(
        CalendarTimeoutError,
        match="Calendar lookup timed out",
    ):

        unavailable_provider.get_event(event_key)

    assert provider.count_events() == 1


def test_concurrent_identical_creations(
    calendar_context,
):

    provider, path, event_key, operation_id = (
        calendar_context
    )

    second_provider = SimulatedCalendarProvider(
        path
    )

    barrier = Barrier(2)

    def worker(calendar):

        barrier.wait(timeout=10)

        return calendar.create_event(
            event_key=event_key,
            operation_id=operation_id,
            details=DETAILS,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:

        first_future = executor.submit(
            worker,
            provider,
        )

        second_future = executor.submit(
            worker,
            second_provider,
        )

        first = first_future.result(timeout=30)
        second = second_future.result(timeout=30)

    assert first == second

    assert provider.count_events() == 1


def test_concurrent_competing_operations(
    calendar_context,
):

    provider, path, event_key, operation_id = (
        calendar_context
    )

    second_provider = SimulatedCalendarProvider(
        path
    )

    barrier = Barrier(2)

    def worker(calendar, request_id):

        barrier.wait(timeout=10)

        try:

            calendar.create_event(
                event_key=event_key,
                operation_id=request_id,
                details=DETAILS,
            )

            return "created"

        except CalendarConflictError:

            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:

        first_future = executor.submit(
            worker,
            provider,
            operation_id,
        )

        second_future = executor.submit(
            worker,
            second_provider,
            uuid4(),
        )

        outcomes = [
            first_future.result(timeout=30),
            second_future.result(timeout=30),
        ]

    assert sorted(outcomes) == [
        "conflict",
        "created",
    ]

    assert provider.count_events() == 1
