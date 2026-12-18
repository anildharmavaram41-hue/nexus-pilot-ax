from typing import Literal

from pydantic import BaseModel, ConfigDict


class EventCandidate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    state: Literal[
        "candidate",
        "no_event",
        "ambiguous",
    ]

    title: str | None
    date_text: str | None
    time_text: str | None
    timezone_text: str | None
    evidence: str | None


class ExtractionResult(BaseModel):
    status: Literal[
        "evidence_matched",
        "needs_review",
        "no_event",
        "ambiguous",
    ]

    candidate: EventCandidate
    evidence_start: int | None = None
    evidence_end: int | None = None
    missing_fields: list[str]
