import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Barrier
from uuid import uuid4

import pytest

from backend.app.providers.calendar_provider import (
    CalendarConflictError,
    CalendarEventDetails,
    CalendarTimeoutError,
    SimulatedCalendarProvider,
)


ORIGINAL_DETAILS = CalendarEventDetails(
    title="technical interview",
    utc_start="2026-12-22T08:30:00+00:00",
    utc_end="2026-12-22T09:00:00+00:00",
    timezone_name="Asia/Kolkata",
)


REVISED_DETAILS = CalendarEventDetails(
    title="technical interview",
    utc_start="2026-12-24T09:30:00+00:00",
    utc_end="2026-12-24T10:00:00+00:00",
    timezone_name="Asia/Kolkata",
)


@pytest.fixture
def update_context(tmp_path):

    path = tmp_path / "calendar_updates.sqlite3"

    provider = SimulatedCalendarProvider(
        path
    )

    original = provider.create_event(
        event_key=uuid4(),
        operation_id=uuid4(),
        details=ORIGINAL_DETAILS,
    )

    return provider, path, original


def update(
    provider,
    original,
    operation_id,
    details=REVISED_DETAILS,
):

    return provider.update_event(
        event_key=original.event_key,
        operation_id=operation_id,
        external_event_id=(
            original.external_event_id
        ),
        expected_revision=original.revision,
        details=details,
    )


def test_conditional_update_preserves_event_identity(
    update_context,
):

    provider, _, original = update_context

    operation_id = uuid4()

    revised = update(
        provider,
        original,
        operation_id,
    )

    assert revised.external_event_id == (
        original.external_event_id
    )

    assert revised.event_key == (
        original.event_key
    )

    assert revised.operation_id == operation_id
    assert revised.details == REVISED_DETAILS
    assert revised.revision == 2

    assert provider.count_events() == 1

    assert provider.count_operations() == 2


def test_identical_update_is_idempotent(
    update_context,
):

    provider, _, original = update_context

    operation_id = uuid4()

    first = update(
        provider,
        original,
        operation_id,
    )

    second = update(
        provider,
        original,
        operation_id,
    )

    assert first == second
    assert second.revision == 2

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_update_survives_provider_restart(
    update_context,
):

    provider, path, original = update_context

    operation_id = uuid4()

    revised = update(
        provider,
        original,
        operation_id,
    )

    restarted = SimulatedCalendarProvider(
        path
    )

    assert restarted.get_event(
        original.event_key
    ) == revised

    assert update(
        restarted,
        original,
        operation_id,
    ) == revised

    assert restarted.count_operations() == 2


def test_timeout_before_update_preserves_original(
    update_context,
):

    provider, path, original = update_context

    failing = SimulatedCalendarProvider(
        path,
        failure_mode="timeout_before_update",
    )

    with pytest.raises(CalendarTimeoutError):

        update(
            failing,
            original,
            uuid4(),
        )

    assert provider.get_event(
        original.event_key
    ) == original

    assert provider.count_events() == 1
    assert provider.count_operations() == 1


def test_timeout_after_update_preserves_result(
    update_context,
):

    provider, path, original = update_context

    operation_id = uuid4()

    failing = SimulatedCalendarProvider(
        path,
        failure_mode="timeout_after_update",
    )

    with pytest.raises(CalendarTimeoutError):

        update(
            failing,
            original,
            operation_id,
        )

    restarted = SimulatedCalendarProvider(
        path
    )

    recovered = restarted.get_event(
        original.event_key
    )

    assert recovered.operation_id == (
        operation_id
    )

    assert recovered.details == REVISED_DETAILS
    assert recovered.revision == 2

    replayed = update(
        restarted,
        original,
        operation_id,
    )

    assert replayed == recovered

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_external_edit_blocks_stale_update(
    update_context,
):

    provider, _, original = update_context

    external = provider.simulate_external_edit(
        original.event_key,
        replace(
            ORIGINAL_DETAILS,
            title="Externally edited interview",
        ),
    )

    with pytest.raises(CalendarConflictError):

        update(
            provider,
            original,
            uuid4(),
        )

    assert provider.get_event(
        original.event_key
    ) == external

    assert provider.count_operations() == 1


def test_wrong_external_event_id_rejected(
    update_context,
):

    provider, _, original = update_context

    with pytest.raises(CalendarConflictError):

        provider.update_event(
            event_key=original.event_key,
            operation_id=uuid4(),
            external_event_id=str(uuid4()),
            expected_revision=1,
            details=REVISED_DETAILS,
        )

    assert provider.get_event(
        original.event_key
    ) == original


def test_update_operation_cannot_change_payload(
    update_context,
):

    provider, _, original = update_context

    operation_id = uuid4()

    revised = update(
        provider,
        original,
        operation_id,
    )

    changed = replace(
        REVISED_DETAILS,
        title="Different interview",
    )

    with pytest.raises(CalendarConflictError):

        update(
            provider,
            original,
            operation_id,
            details=changed,
        )

    assert provider.get_event(
        original.event_key
    ) == revised

    assert provider.count_operations() == 2


def test_create_operation_cannot_be_reused_for_update(
    update_context,
):

    provider, _, original = update_context

    with pytest.raises(CalendarConflictError):

        update(
            provider,
            original,
            original.operation_id,
        )

    assert provider.get_event(
        original.event_key
    ) == original


def test_old_create_request_cannot_duplicate_updated_event(
    update_context,
):

    provider, _, original = update_context

    revised = update(
        provider,
        original,
        uuid4(),
    )

    with pytest.raises(CalendarConflictError):

        provider.create_event(
            event_key=original.event_key,
            operation_id=original.operation_id,
            details=ORIGINAL_DETAILS,
        )

    assert provider.get_event(
        original.event_key
    ) == revised

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_multiple_updates_preserve_operation_history(
    update_context,
):

    provider, _, original = update_context

    first_operation = uuid4()

    first = update(
        provider,
        original,
        first_operation,
    )

    final_details = replace(
        REVISED_DETAILS,
        title="Final interview schedule",
    )

    second = update(
        provider,
        first,
        uuid4(),
        details=final_details,
    )

    assert second.revision == 3

    assert second.external_event_id == (
        original.external_event_id
    )

    assert provider.count_events() == 1
    assert provider.count_operations() == 3

    # An obsolete operation must not overwrite
    # the latest event state.

    with pytest.raises(CalendarConflictError):

        update(
            provider,
            original,
            first_operation,
        )

    assert provider.get_event(
        original.event_key
    ) == second


def test_concurrent_identical_updates(
    update_context,
):

    provider, path, original = update_context

    second_provider = SimulatedCalendarProvider(
        path
    )

    operation_id = uuid4()

    barrier = Barrier(2)

    def worker(calendar):

        barrier.wait(timeout=10)

        return update(
            calendar,
            original,
            operation_id,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:

        first_future = pool.submit(
            worker,
            provider,
        )

        second_future = pool.submit(
            worker,
            second_provider,
        )

        first = first_future.result(timeout=30)
        second = second_future.result(timeout=30)

    assert first == second
    assert first.revision == 2

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


def test_concurrent_competing_updates(
    update_context,
):

    provider, path, original = update_context

    second_provider = SimulatedCalendarProvider(
        path
    )

    barrier = Barrier(2)

    def worker(calendar):

        barrier.wait(timeout=10)

        try:

            update(
                calendar,
                original,
                uuid4(),
            )

            return "updated"

        except CalendarConflictError:

            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:

        first_future = pool.submit(
            worker,
            provider,
        )

        second_future = pool.submit(
            worker,
            second_provider,
        )

        results = [
            first_future.result(timeout=30),
            second_future.result(timeout=30),
        ]

    assert sorted(results) == [
        "conflict",
        "updated",
    ]

    current = provider.get_event(
        original.event_key
    )

    assert current.revision == 2

    assert provider.count_events() == 1
    assert provider.count_operations() == 2


@pytest.mark.parametrize(
    "legacy_revision",
    [1, 2],
)
def test_legacy_calendar_database_upgrade(
    tmp_path,
    legacy_revision,
):

    path = tmp_path / "legacy_calendar.sqlite3"

    external_id = str(uuid4())
    event_key = uuid4()
    operation_id = uuid4()

    # Construct a database using the previous
    # provider schema, without operation history.

    with closing(
        sqlite3.connect(path)
    ) as connection:

        with connection:

            connection.execute(
                """
                CREATE TABLE calendar_events (
                    external_event_id TEXT PRIMARY KEY,
                    event_key TEXT NOT NULL UNIQUE,
                    operation_id TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    utc_start TEXT NOT NULL,
                    utc_end TEXT NOT NULL,
                    timezone_name TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,
                    CHECK (revision >= 1)
                )
                """
            )

            connection.execute(
                """
                INSERT INTO calendar_events
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    external_id,
                    str(event_key),
                    str(operation_id),
                    ORIGINAL_DETAILS.title,
                    ORIGINAL_DETAILS.utc_start,
                    ORIGINAL_DETAILS.utc_end,
                    ORIGINAL_DETAILS.timezone_name,
                    legacy_revision,
                ),
            )

    provider = SimulatedCalendarProvider(
        path
    )

    original = provider.get_event(
        event_key
    )

    assert original.external_event_id == external_id
    assert original.revision == legacy_revision

    assert provider.count_operations() == 1

    if legacy_revision == 1:

        replayed = provider.create_event(
            event_key=event_key,
            operation_id=operation_id,
            details=ORIGINAL_DETAILS,
        )

        assert replayed == original

    else:

        # A legacy event with later revisions
        # cannot be verified as its initial result.

        with pytest.raises(CalendarConflictError):

            provider.create_event(
                event_key=event_key,
                operation_id=operation_id,
                details=ORIGINAL_DETAILS,
            )

    revised = update(
        provider,
        original,
        uuid4(),
    )

    assert revised.revision == (
        legacy_revision + 1
    )

    assert revised.external_event_id == external_id

    assert provider.count_events() == 1
    assert provider.count_operations() == 2
