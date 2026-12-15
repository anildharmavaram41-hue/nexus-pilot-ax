from datetime import datetime, timedelta, timezone

import pytest

from backend.app.schemas.extraction import EventCandidate

from backend.app.services.extraction_service import (
    verify_candidate,
)

from backend.app.services.action_planning import (
    ActionPlanningError,
    DEFAULT_EVENT_DURATION_MINUTES,
    PLANNER_VERSION,
    plan_calendar_action,
)


REFERENCE_NOW = datetime(
    2026,
    12,
    15,
    12,
    0,
    tzinfo=timezone.utc,
)


def make_extraction(
    date_text="December 22, 2026",
    time_text="2:00 PM",
    timezone_text="Asia/Kolkata",
):
    title = "technical interview"

    parts = [
        title,
        date_text,
        time_text,
        timezone_text,
    ]

    source = " ".join(
        part for part in parts
        if part is not None
    )

    candidate = EventCandidate(
        state="candidate",
        title=title,
        date_text=date_text,
        time_text=time_text,
        timezone_text=timezone_text,
        evidence=source,
    )

    return verify_candidate(
        source,
        candidate,
    )


def test_default_calendar_action_proposal():

    proposal = plan_calendar_action(
        make_extraction(),
        now=REFERENCE_NOW,
    )

    assert proposal.action_type == (
        "create_calendar_event"
    )

    assert proposal.title == "technical interview"

    assert proposal.timezone_name == "Asia/Kolkata"

    assert proposal.local_start.isoformat() == (
        "2026-12-22T14:00:00+05:30"
    )

    assert proposal.local_end.isoformat() == (
        "2026-12-22T14:30:00+05:30"
    )

    assert proposal.utc_start.isoformat() == (
        "2026-12-22T08:30:00+00:00"
    )

    assert proposal.utc_end.isoformat() == (
        "2026-12-22T09:00:00+00:00"
    )

    assert proposal.duration_minutes == (
        DEFAULT_EVENT_DURATION_MINUTES
    )

    assert proposal.duration_source == (
        "policy_default"
    )

    assert proposal.requires_approval is True

    assert proposal.planner_version == (
        PLANNER_VERSION
    )


def test_explicit_duration():

    proposal = plan_calendar_action(
        make_extraction(),
        now=REFERENCE_NOW,
        duration_minutes=60,
    )

    assert proposal.duration_minutes == 60

    assert proposal.duration_source == (
        "explicit_request"
    )

    assert proposal.utc_end.isoformat() == (
        "2026-12-22T09:30:00+00:00"
    )

    assert proposal.requires_approval is True


@pytest.mark.parametrize(
    "now",
    [
        datetime(
            2026, 12, 22, 8, 31,
            tzinfo=timezone.utc,
        ),
        datetime(
            2026, 12, 22, 8, 30,
            tzinfo=timezone.utc,
        ),
    ],
)
def test_past_or_current_event_rejected(now):

    with pytest.raises(
        ActionPlanningError,
        match="must be scheduled in the future",
    ):
        plan_calendar_action(
            make_extraction(),
            now=now,
        )


@pytest.mark.parametrize(
    "duration",
    [0, -1, 481, True, 30.5],
)
def test_invalid_duration_rejected(duration):

    with pytest.raises(
        ActionPlanningError,
        match="Event duration must be an integer",
    ):
        plan_calendar_action(
            make_extraction(),
            now=REFERENCE_NOW,
            duration_minutes=duration,
        )


def test_naive_reference_datetime_rejected():

    naive_now = datetime(
        2026, 12, 15, 12, 0
    )

    with pytest.raises(
        ActionPlanningError,
        match="must be timezone-aware",
    ):
        plan_calendar_action(
            make_extraction(),
            now=naive_now,
        )


def test_ambiguous_timezone_rejected():

    extraction = make_extraction(
        timezone_text="IST"
    )

    with pytest.raises(
        ActionPlanningError,
        match="ambiguous timezone",
    ):
        plan_calendar_action(
            extraction,
            now=REFERENCE_NOW,
        )


def test_incomplete_extraction_rejected():

    extraction = make_extraction(
        timezone_text=None
    )

    with pytest.raises(
        ActionPlanningError,
        match="requires review",
    ):
        plan_calendar_action(
            extraction,
            now=REFERENCE_NOW,
        )


def test_duration_across_daylight_saving_transition():

    extraction = make_extraction(
        date_text="March 8, 2026",
        time_text="1:45 AM",
        timezone_text="America/New_York",
    )

    reference_now = datetime(
        2026, 3, 7, 12, 0,
        tzinfo=timezone.utc,
    )

    proposal = plan_calendar_action(
        extraction,
        now=reference_now,
        duration_minutes=30,
    )

    assert proposal.local_start.isoformat() == (
        "2026-03-08T01:45:00-05:00"
    )

    assert proposal.local_end.isoformat() == (
        "2026-03-08T03:15:00-04:00"
    )

    assert (
        proposal.utc_end - proposal.utc_start
    ) == timedelta(minutes=30)
