import re
from dataclasses import dataclass
from datetime import (
    date,
    datetime,
    time,
    timedelta,
    timezone,
    tzinfo,
)
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.app.schemas.extraction import ExtractionResult


class NormalizationError(ValueError):
    pass


MONTHS = {
    name.lower(): number
    for number, name in enumerate(
        (
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ),
        start=1,
    )
}


@dataclass(frozen=True)
class NormalizedEvent:
    title: str
    timezone_name: str
    local_start: datetime
    utc_start: datetime


def parse_event_date(value: str) -> date:
    value = value.strip()

    try:
        # Explicit ISO date: 2026-12-22
        if re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
            value,
        ):
            return date.fromisoformat(value)

        # Explicit English date: December 22, 2026
        match = re.fullmatch(
            r"([A-Za-z]+) ([0-9]{1,2}), ([0-9]{4})",
            value,
        )

        if match:
            month_name, day, year = match.groups()

            month = MONTHS.get(month_name.lower())

            if month is not None:
                return date(
                    int(year),
                    month,
                    int(day),
                )

    except ValueError as exc:
        raise NormalizationError(
            "Invalid calendar date"
        ) from exc

    raise NormalizationError(
        "Unsupported or ambiguous date format"
    )


def parse_event_time(value: str) -> time:
    value = value.strip()

    # Explicit 12-hour format: 2:00 PM
    match = re.fullmatch(
        r"([0-9]{1,2}):([0-9]{2}) (AM|PM)",
        value,
        flags=re.IGNORECASE,
    )

    if match:
        hour_text, minute_text, period = match.groups()

        hour = int(hour_text)
        minute = int(minute_text)

        if not 1 <= hour <= 12 or not 0 <= minute <= 59:
            raise NormalizationError(
                "Invalid 12-hour time"
            )

        hour = hour % 12

        if period.upper() == "PM":
            hour += 12

        return time(hour, minute)

    # Explicit 24-hour format: 14:00
    match = re.fullmatch(
        r"([0-9]{2}):([0-9]{2})",
        value,
    )

    if match:
        hour, minute = map(int, match.groups())

        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise NormalizationError(
                "Invalid 24-hour time"
            )

        return time(hour, minute)

    raise NormalizationError(
        "Unsupported or ambiguous time format"
    )


def parse_event_timezone(value: str) -> tzinfo:
    value = value.strip()

    if value == "UTC":
        return timezone.utc

    # Explicit fixed offset: UTC+05:30
    match = re.fullmatch(
        r"UTC([+-])([0-9]{2}):([0-9]{2})",
        value,
    )

    if match:
        sign, hour_text, minute_text = match.groups()

        hours = int(hour_text)
        minutes = int(minute_text)

        if (
            hours > 14
            or minutes > 59
            or (hours == 14 and minutes != 0)
        ):
            raise NormalizationError(
                "Invalid UTC offset"
            )

        if sign == "-" and hours == 0 and minutes == 0:
            raise NormalizationError(
                "Unknown UTC offset"
            )

        offset = timedelta(
            hours=hours,
            minutes=minutes,
        )

        if sign == "-":
            offset = -offset

        return timezone(offset)

    # Require a named IANA timezone instead of
    # ambiguous abbreviations such as IST or EST.
    if "/" not in value:
        raise NormalizationError(
            "Unsupported or ambiguous timezone"
        )

    try:
        return ZoneInfo(value)

    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise NormalizationError(
            "Unknown IANA timezone"
        ) from exc


def resolve_local_datetime(
    local: datetime,
    zone: tzinfo,
) -> datetime:

    valid_candidates = {}

    # Test both possible daylight-saving folds.
    for fold in (0, 1):
        candidate = local.replace(
            tzinfo=zone,
            fold=fold,
        )

        utc_candidate = candidate.astimezone(
            timezone.utc
        )

        round_trip = utc_candidate.astimezone(zone)

        if round_trip.replace(tzinfo=None) == local:
            valid_candidates.setdefault(
                utc_candidate,
                candidate,
            )

    if not valid_candidates:
        raise NormalizationError(
            "Local time does not exist in this timezone"
        )

    if len(valid_candidates) > 1:
        raise NormalizationError(
            "Local time is ambiguous due to a timezone transition"
        )

    return next(iter(valid_candidates.values()))


def normalize_event(
    extraction: ExtractionResult,
) -> NormalizedEvent:

    if (
        extraction.status != "evidence_matched"
        or extraction.candidate.state != "candidate"
        or extraction.missing_fields
    ):
        raise NormalizationError(
            "Extraction requires review before normalization"
        )

    candidate = extraction.candidate

    if (
        not candidate.title
        or not candidate.date_text
        or not candidate.time_text
        or not candidate.timezone_text
    ):
        raise NormalizationError(
            "Required event information is missing"
        )

    event_date = parse_event_date(
        candidate.date_text
    )

    event_time = parse_event_time(
        candidate.time_text
    )

    zone = parse_event_timezone(
        candidate.timezone_text
    )

    naive_local = datetime.combine(
        event_date,
        event_time,
    )

    local_start = resolve_local_datetime(
        naive_local,
        zone,
    )

    return NormalizedEvent(
        title=candidate.title,
        timezone_name=candidate.timezone_text.strip(),
        local_start=local_start,
        utc_start=local_start.astimezone(timezone.utc),
    )
