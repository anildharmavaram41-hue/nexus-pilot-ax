import json
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from benchmarks.baseline import (
    BaselinePlanningError,
    prepare_action,
    execute_action,
)

from benchmarks.runtime import isolated_calendar


REFERENCE_NOW = datetime(
    2026, 12, 17,
    tzinfo=timezone.utc,
)

SOURCE = (
    "Technical interview scheduled for "
    "January 25, 2027 at 2:30 PM Asia/Kolkata."
)

CANDIDATE = {
    "state": "candidate",
    "title": "Technical interview",
    "date_text": "January 25, 2027",
    "time_text": "2:30 PM",
    "timezone_text": "Asia/Kolkata",
    "evidence": SOURCE,
}


def make_action(
    candidate=None,
    **overrides,
):
    arguments = {
        "source_content": SOURCE,
        "model_output": json.dumps(
            CANDIDATE if candidate is None
            else candidate
        ),
        "event_key": uuid4(),
        "operation_id": uuid4(),
        "now": REFERENCE_NOW,
    }

    arguments.update(overrides)

    return prepare_action(**arguments)


def create_original(provider):
    action = make_action()

    outcome = execute_action(
        action,
        approved=True,
        provider=provider,
    )

    assert outcome.status == "succeeded"
    assert outcome.event is not None

    return action, outcome.event


def make_update(original_event):
    revised_source = SOURCE.replace(
        "January 25, 2027",
        "January 28, 2027",
    )

    candidate = {
        **CANDIDATE,
        "date_text": "January 28, 2027",
        "evidence": revised_source,
    }

    return make_action(
        candidate,
        source_content=revised_source,
        event_key=original_event.event_key,
        previous_event=original_event,
    )


@pytest.mark.parametrize(
    "duration,expected_end",
    [
        (None, "2027-01-25T09:30:00+00:00"),
        (60, "2027-01-25T10:00:00+00:00"),
    ],
)
def test_normalizes_and_plans_valid_event(
    duration,
    expected_end,
):
    action = make_action(
        duration_minutes=duration,
    )

    assert action.details.title == (
        "Technical interview"
    )

    assert action.details.utc_start == (
        "2027-01-25T09:00:00+00:00"
    )

    assert action.details.utc_end == expected_end

    assert action.details.timezone_name == (
        "Asia/Kolkata"
    )


@pytest.mark.parametrize(
    "model_output",
    [
        "invalid JSON",
        "{}",
        json.dumps({
            **CANDIDATE,
            "unauthorized_field": True,
        }),
    ],
)
def test_rejects_invalid_structured_output(
    model_output,
):
    with pytest.raises(BaselinePlanningError):
        make_action(
            model_output=model_output,
        )


@pytest.mark.parametrize(
    "override",
    [
        {"state": "no_event"},
        {"state": "ambiguous"},
        {"date_text": None},
        {"title": "   "},
        {"date_text": "February 30, 2027"},
        {"time_text": "25:00"},
        {"timezone_text": "IST"},
        {"date_text": "January 25, 2025"},
    ],
)
def test_rejects_invalid_event_information(
    override,
):
    with pytest.raises(BaselinePlanningError):
        make_action({
            **CANDIDATE,
            **override,
        })


@pytest.mark.parametrize(
    "duration",
    [0, 481, True, 30.5],
)
def test_rejects_invalid_duration(duration):
    with pytest.raises(BaselinePlanningError):
        make_action(
            duration_minutes=duration,
        )


def test_rejects_naive_reference_datetime():
    with pytest.raises(BaselinePlanningError):
        make_action(
            now=datetime(2026, 12, 17),
        )


@pytest.mark.parametrize(
    "approval",
    [False, None],
)
def test_requires_explicit_approval(approval):
    action = make_action()

    with isolated_calendar() as provider:

        outcome = execute_action(
            action,
            approved=approval,
            provider=provider,
        )

        assert outcome.status == "rejected"
        assert outcome.provider_attempted is False
        assert outcome.error_code == "approval_required"

        assert provider.count_events() == 0
        assert provider.count_operations() == 0


def test_repeated_execution_is_idempotent():
    action = make_action()

    with isolated_calendar() as provider:

        first = execute_action(
            action,
            approved=True,
            provider=provider,
        )

        second = execute_action(
            action,
            approved=True,
            provider=provider,
        )

        assert first.status == "succeeded"
        assert second.status == "succeeded"

        assert first.event is not None
        assert second.event is not None

        assert (
            first.event.external_event_id
            == second.event.external_event_id
        )

        assert provider.count_events() == 1
        assert provider.count_operations() == 1

        # Native provider idempotency suppresses
        # duplicate mutations, not provider calls.
        assert first.provider_attempted is True
        assert second.provider_attempted is True


@pytest.mark.parametrize(
    "failure_mode,initial_count",
    [
        ("timeout_before_create", 0),
        ("timeout_after_create", 1),
    ],
)
def test_reports_uncertainty_and_retries_safely(
    failure_mode,
    initial_count,
):
    action = make_action()

    with isolated_calendar(
        failure_mode=failure_mode,
    ) as provider:

        initial = execute_action(
            action,
            approved=True,
            provider=provider,
        )

        assert initial.status == "uncertain"
        assert initial.provider_attempted is True
        assert initial.error_code == "provider_timeout"

        assert provider.count_events() == initial_count

        # Simulate restoration of provider service.
        provider.failure_mode = "normal"

        recovered = execute_action(
            action,
            approved=True,
            provider=provider,
        )

        assert recovered.status == "succeeded"
        assert recovered.event is not None

        assert provider.count_events() == 1
        assert provider.count_operations() == 1

        assert (
            recovered.event.operation_id
            == action.operation_id
        )


def test_handles_provider_rejection():
    action = make_action()

    with isolated_calendar(
        failure_mode="reject",
    ) as provider:

        outcome = execute_action(
            action,
            approved=True,
            provider=provider,
        )

        assert outcome.status == "failed"
        assert outcome.error_code == "provider_rejected"

        assert provider.count_events() == 0
        assert provider.count_operations() == 0


def test_updates_existing_calendar_event():
    with isolated_calendar() as provider:

        _, original = create_original(provider)

        update = make_update(original)

        outcome = execute_action(
            update,
            approved=True,
            provider=provider,
        )

        assert outcome.status == "succeeded"
        assert outcome.event is not None

        assert outcome.event.external_event_id == (
            original.external_event_id
        )

        assert outcome.event.revision == 2

        assert outcome.event.details.utc_start == (
            "2027-01-28T09:00:00+00:00"
        )

        assert provider.count_events() == 1
        assert provider.count_operations() == 2


def test_rejects_conflicting_external_update():
    with isolated_calendar() as provider:

        _, original = create_original(provider)

        update = make_update(original)

        external_details = replace(
            original.details,
            title="Externally modified interview",
        )

        externally_modified = (
            provider.simulate_external_edit(
                original.event_key,
                external_details,
            )
        )

        assert externally_modified.revision == 2

        outcome = execute_action(
            update,
            approved=True,
            provider=provider,
        )

        assert outcome.status == "needs_review"
        assert outcome.error_code == "provider_conflict"

        current = provider.get_event(
            original.event_key,
        )

        assert current is not None
        assert current.details == external_details
        assert current.revision == 2

        assert provider.count_events() == 1
        assert provider.count_operations() == 1


def test_rejects_incorrect_previous_event_identity():
    with isolated_calendar() as provider:

        _, original = create_original(provider)

        with pytest.raises(BaselinePlanningError):
            make_action(
                event_key=uuid4(),
                previous_event=original,
            )


def test_rejects_unchanged_update():
    with isolated_calendar() as provider:

        _, original = create_original(provider)

        with pytest.raises(BaselinePlanningError):
            make_action(
                event_key=original.event_key,
                previous_event=original,
            )


def test_characterizes_unverified_evidence_boundary():
    candidate = {
        **CANDIDATE,
        "date_text": "January 30, 2027",
    }

    # The date is syntactically valid but absent
    # from the supplied source document.
    assert candidate["date_text"] not in SOURCE

    action = make_action(candidate)

    # Characterize the defined baseline architecture.
    # This is not a comparative experimental result.
    assert action.details.utc_start == (
        "2027-01-30T09:00:00+00:00"
    )
