from typing import Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)

from backend.app.schemas.action import (
    ActionProposalResponse,
)


class InstructionRequest(BaseModel):

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    instruction: str = Field(
        min_length=1,
        max_length=4000,
    )


class InstructionResponse(BaseModel):

    source_type: Literal[
        "user_instruction"
    ] = "user_instruction"

    document_id: UUID
    version_id: UUID
    extraction_id: UUID

    proposal: ActionProposalResponse
