from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from backend.app.schemas.extraction import ExtractionResult
from backend.app.services.event_normalization import (
    NormalizationError,
    normalize_event,
)


DEFAULT_EVENT_DURATION_MINUTES = 30
MAX_EVENT_DURATION_MINUTES = 480
PLANNER_VERSION = "1.0.0"


class ActionPlanningError(ValueError):
    pass


@dataclass(frozen=True)
class CalendarActionProposal:

    title: str

    timezone_name: str

    local_start: datetime
    local_end: datetime

    utc_start: datetime
    utc_end: datetime

    duration_minutes: int

    duration_source: Literal[
        "policy_default",
        "explicit_request",
    ]

    planner_version: str = PLANNER_VERSION

    action_type: Literal[
        "create_calendar_event"
    ] = "create_calendar_event"

    requires_approval: Literal[True] = True


def plan_calendar_action(
    extraction: ExtractionResult,
    *,
    now: datetime,
    duration_minutes: int | None = None,
) -> CalendarActionProposal:

    if now.tzinfo is None or now.utcoffset() is None:
        raise ActionPlanningError(
            "Reference datetime must be timezone-aware"
        )

    if duration_minutes is None:
        duration = DEFAULT_EVENT_DURATION_MINUTES

        duration_source = "policy_default"

    else:
        duration = duration_minutes

        duration_source = "explicit_request"

    if (
        type(duration) is not int
        or not 1 <= duration <= MAX_EVENT_DURATION_MINUTES
    ):
        raise ActionPlanningError(
            "Event duration must be an integer "
            "between 1 and 480 minutes"
        )

    try:
        event = normalize_event(extraction)

    except NormalizationError as exc:
        raise ActionPlanningError(
            f"Event cannot be planned: {exc}"
        ) from exc

    except OverflowError as exc:
        raise ActionPlanningError(
            "Event datetime is outside the supported range"
        ) from exc

    try:
        current_utc = now.astimezone(timezone.utc)

        if event.utc_start <= current_utc:
            raise ActionPlanningError(
                "Event must be scheduled in the future"
            )

        # Calculate elapsed duration in UTC to handle
        # daylight-saving transitions correctly.
        utc_end = event.utc_start + timedelta(
            minutes=duration
        )

        local_end = utc_end.astimezone(
            event.local_start.tzinfo
        )

    except OverflowError as exc:
        raise ActionPlanningError(
            "Event datetime is outside the supported range"
        ) from exc

    return CalendarActionProposal(
        title=event.title,
        timezone_name=event.timezone_name,
        local_start=event.local_start,
        local_end=local_end,
        utc_start=event.utc_start,
        utc_end=utc_end,
        duration_minutes=duration,
        duration_source=duration_source,
    )
