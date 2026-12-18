from datetime import datetime, timezone

import pytest

from backend.app.schemas.extraction import EventCandidate
from backend.app.services.extraction_service import (
    verify_candidate,
)
from backend.app.services.event_normalization import (
    NormalizationError,
    normalize_event,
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


def test_normalize_interview():
    result = normalize_event(
        make_extraction()
    )

    assert result.title == "technical interview"

    assert result.timezone_name == "Asia/Kolkata"

    assert result.local_start.isoformat() == (
        "2026-12-22T14:00:00+05:30"
    )

    assert result.utc_start == datetime(
        2026,
        12,
        22,
        8,
        30,
        tzinfo=timezone.utc,
    )


@pytest.mark.parametrize(
    "date_text,time_text,timezone_text,expected",
    [
        (
            "2026-12-22",
            "14:00",
            "UTC",
            "2026-12-22T14:00:00+00:00",
        ),
        (
            "December 22, 2026",
            "12:00 AM",
            "UTC",
            "2026-12-22T00:00:00+00:00",
        ),
        (
            "December 22, 2026",
            "12:00 PM",
            "UTC",
            "2026-12-22T12:00:00+00:00",
        ),
        (
            "2026-12-22",
            "14:00",
            "UTC+05:30",
            "2026-12-22T08:30:00+00:00",
        ),
        (
            "2026-12-22",
            "22:00",
            "UTC-04:00",
            "2026-12-23T02:00:00+00:00",
        ),
    ],
)
def test_supported_formats(
    date_text,
    time_text,
    timezone_text,
    expected,
):
    extraction = make_extraction(
        date_text=date_text,
        time_text=time_text,
        timezone_text=timezone_text,
    )

    result = normalize_event(extraction)

    assert result.utc_start.isoformat() == expected


@pytest.mark.parametrize(
    "date_text",
    [
        "03/04/2027",
        "Tomorrow",
        "February 30, 2027",
        "December 22",
    ],
)
def test_invalid_or_ambiguous_dates(date_text):
    extraction = make_extraction(
        date_text=date_text
    )

    with pytest.raises(NormalizationError):
        normalize_event(extraction)


@pytest.mark.parametrize(
    "time_text",
    [
        "24:00",
        "13:00 PM",
        "2:60 PM",
        "2 PM",
    ],
)
def test_invalid_or_unsupported_times(time_text):
    extraction = make_extraction(
        time_text=time_text
    )

    with pytest.raises(NormalizationError):
        normalize_event(extraction)


@pytest.mark.parametrize(
    "timezone_text",
    [
        "IST",
        "EST",
        "Mars/Olympus",
        "UTC+14:30",
    ],
)
def test_invalid_or_ambiguous_timezones(
    timezone_text,
):
    extraction = make_extraction(
        timezone_text=timezone_text
    )

    with pytest.raises(NormalizationError):
        normalize_event(extraction)


def test_nonexistent_daylight_saving_time():
    extraction = make_extraction(
        date_text="March 8, 2026",
        time_text="2:30 AM",
        timezone_text="America/New_York",
    )

    with pytest.raises(
        NormalizationError,
        match="does not exist",
    ):
        normalize_event(extraction)


def test_ambiguous_daylight_saving_time():
    extraction = make_extraction(
        date_text="November 1, 2026",
        time_text="1:30 AM",
        timezone_text="America/New_York",
    )

    with pytest.raises(
        NormalizationError,
        match="ambiguous",
    ):
        normalize_event(extraction)


def test_missing_timezone_requires_review():
    extraction = make_extraction(
        timezone_text=None
    )

    with pytest.raises(
        NormalizationError,
        match="requires review",
    ):
        normalize_event(extraction)


@pytest.mark.parametrize(
    "state",
    ["no_event", "ambiguous"],
)
def test_non_candidate_extraction_rejected(state):
    candidate = EventCandidate(
        state=state,
        title=None,
        date_text=None,
        time_text=None,
        timezone_text=None,
        evidence=None,
    )

    extraction = verify_candidate(
        "Synthetic source document",
        candidate,
    )

    with pytest.raises(
        NormalizationError,
        match="requires review",
    ):
        normalize_event(extraction)
