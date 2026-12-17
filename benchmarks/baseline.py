from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from pydantic import ValidationError

from backend.app.schemas.extraction import EventCandidate

from backend.app.services.action_planning import (
    DEFAULT_EVENT_DURATION_MINUTES,
    MAX_EVENT_DURATION_MINUTES,
)

from backend.app.services.event_normalization import (
    NormalizationError,
    parse_event_date,
    parse_event_time,
    parse_event_timezone,
    resolve_local_datetime,
)

from backend.app.services.extraction_service import (
    validate_source_content,
)

from backend.app.providers.calendar_provider import (
    CalendarConflictError,
    CalendarEvent,
    CalendarEventDetails,
    CalendarRejectedError,
    CalendarTimeoutError,
    CalendarUpdateProvider,
)


class BaselinePlanningError(ValueError):
    """The proposed event cannot be planned."""


@dataclass(frozen=True)
class BaselineAction:

    event_key: UUID
    operation_id: UUID
    details: CalendarEventDetails

    previous_event: CalendarEvent | None = None


@dataclass(frozen=True)
class BaselineOutcome:

    status: Literal[
        "succeeded",
        "rejected",
        "failed",
        "uncertain",
        "needs_review",
    ]

    provider_attempted: bool

    event: CalendarEvent | None = None
    error_code: str | None = None


def prepare_action(
    *,
    source_content: str,
    model_output: str,
    event_key: UUID,
    operation_id: UUID,
    now: datetime,
    duration_minutes: int | None = None,
    previous_event: CalendarEvent | None = None,
) -> BaselineAction:

    validate_source_content(source_content)

    try:
        candidate = EventCandidate.model_validate_json(
            model_output
        )

    except ValidationError as exc:
        raise BaselinePlanningError(
            "Invalid structured model output."
        ) from exc

    if candidate.state != "candidate":
        raise BaselinePlanningError(
            "No unambiguous event candidate."
        )

    fields = (
        candidate.title,
        candidate.date_text,
        candidate.time_text,
        candidate.timezone_text,
    )

    if any(
        value is None or not value.strip()
        for value in fields
    ):
        raise BaselinePlanningError(
            "Required event information is missing."
        )

    if now.tzinfo is None or now.utcoffset() is None:
        raise BaselinePlanningError(
            "Reference datetime must be timezone-aware."
        )

    duration = (
        DEFAULT_EVENT_DURATION_MINUTES
        if duration_minutes is None
        else duration_minutes
    )

    if (
        type(duration) is not int
        or not 1 <= duration <= MAX_EVENT_DURATION_MINUTES
    ):
        raise BaselinePlanningError(
            "Invalid event duration."
        )

    try:
        event_date = parse_event_date(
            candidate.date_text
        )

        event_time = parse_event_time(
            candidate.time_text
        )

        zone = parse_event_timezone(
            candidate.timezone_text
        )

        local_start = resolve_local_datetime(
            datetime.combine(event_date, event_time),
            zone,
        )

        utc_start = local_start.astimezone(
            timezone.utc
        )

        utc_end = utc_start + timedelta(
            minutes=duration
        )

    except (NormalizationError, OverflowError) as exc:
        raise BaselinePlanningError(
            "Event datetime cannot be normalized."
        ) from exc

    if utc_start <= now.astimezone(timezone.utc):
        raise BaselinePlanningError(
            "Event must be scheduled in the future."
        )

    details = CalendarEventDetails(
        title=candidate.title,
        utc_start=utc_start.isoformat(),
        utc_end=utc_end.isoformat(),
        timezone_name=candidate.timezone_text.strip(),
    )

    if previous_event is not None:

        if previous_event.event_key != event_key:
            raise BaselinePlanningError(
                "Previous calendar event identity mismatch."
            )

        if previous_event.details == details:
            raise BaselinePlanningError(
                "Updated event details are unchanged."
            )

    # The baseline validates structure and event
    # information, but does not verify that the
    # extracted fields occur in the source evidence.

    return BaselineAction(
        event_key=event_key,
        operation_id=operation_id,
        details=details,
        previous_event=previous_event,
    )


def execute_action(
    action: BaselineAction,
    *,
    approved: bool,
    provider: CalendarUpdateProvider,
) -> BaselineOutcome:

    if approved is not True:

        return BaselineOutcome(
            status="rejected",
            provider_attempted=False,
            error_code="approval_required",
        )

    try:

        if action.previous_event is None:

            event = provider.create_event(
                event_key=action.event_key,
                operation_id=action.operation_id,
                details=action.details,
            )

        else:

            event = provider.update_event(
                event_key=action.event_key,
                operation_id=action.operation_id,
                external_event_id=(
                    action.previous_event.external_event_id
                ),
                expected_revision=(
                    action.previous_event.revision
                ),
                details=action.details,
            )

    except CalendarRejectedError:

        return BaselineOutcome(
            status="failed",
            provider_attempted=True,
            error_code="provider_rejected",
        )

    except CalendarTimeoutError:

        return BaselineOutcome(
            status="uncertain",
            provider_attempted=True,
            error_code="provider_timeout",
        )

    except CalendarConflictError:

        return BaselineOutcome(
            status="needs_review",
            provider_attempted=True,
            error_code="provider_conflict",
        )

    return BaselineOutcome(
        status="succeeded",
        provider_attempted=True,
        event=event,
    )

