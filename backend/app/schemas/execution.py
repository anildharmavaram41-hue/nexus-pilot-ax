from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


ExecutionStatus = Literal[
    "queued",
    "dispatching",
    "uncertain",
    "reconciling",
    "succeeded",
    "failed",
    "canceled",
    "needs_review",
]

ActionType = Literal[
    "create_calendar_event",
    "update_calendar_event",
]


class ExecutionResponse(BaseModel):

    model_config = ConfigDict(
        from_attributes=True
    )

    id: UUID
    proposal_id: UUID
    authorization_id: UUID
    document_version_id: UUID
    proposal_sha256: str
    calendar_event_key: UUID

    action_type: ActionType
    status: ExecutionStatus
    attempt_count: int

    external_event_id: str | None
    last_error_code: str | None
    lease_expires_at: datetime | None

    created_at: datetime
    updated_at: datetime


class ExecutionOperationResponse(BaseModel):

    execution_id: UUID
    status: ExecutionStatus

    lookup_attempted: bool = False
    dispatch_attempted: bool = False
    outcome_recorded: bool
