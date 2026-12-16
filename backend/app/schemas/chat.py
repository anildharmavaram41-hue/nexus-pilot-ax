from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)


class ChatMessage(BaseModel):

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
    )

    role: Literal["user", "assistant"]

    content: str = Field(
        min_length=1,
        max_length=2000,
    )


class ChatRequest(BaseModel):

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    message: str = Field(
        min_length=1,
        max_length=4000,
    )

    history: list[ChatMessage] = Field(
        default_factory=list,
        max_length=12,
    )


class ChatCandidate(BaseModel):

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    state: Literal[
        "answered",
        "insufficient_information",
        "clarification_required",
    ]

    answer: str = Field(
        min_length=1,
        max_length=8000,
    )

    evidence: list[str] = Field(
        max_length=5,
    )


class ChatEvidence(BaseModel):

    model_config = ConfigDict(
        frozen=True,
    )

    quote: str
    start: int
    end: int


class ChatResult(BaseModel):

    state: Literal[
        "answered",
        "insufficient_information",
        "clarification_required",
    ]

    answer: str

    evidence: list[ChatEvidence]
