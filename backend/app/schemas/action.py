from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ActionProposalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duration_minutes: int | None = Field(
        default=None,
        strict=True,
        ge=1,
        le=480,
    )


class ActionProposalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    extraction_id: UUID
    proposal_sha256: str
    payload: dict[str, Any]

    status: Literal[
        "pending_approval",
        "approved",
        "rejected",
        "superseded",
    ]

    created_at: datetime


class AuthorizationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        min_length=64,
        max_length=64,
    )

    decision: Literal["approved", "rejected"]


class AuthorizationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    proposal_id: UUID
    proposal_sha256: str
    decision: Literal["approved", "rejected"]
    created_at: datetime
