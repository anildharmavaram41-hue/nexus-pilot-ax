from datetime import datetime
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)


class URLDocumentCreate(BaseModel):

    model_config = ConfigDict(
        extra="forbid",
    )

    url: str = Field(
        min_length=1,
        max_length=4096,
    )


class URLSourceResponse(BaseModel):

    model_config = ConfigDict(
        from_attributes=True,
    )

    document_version_id: UUID
    requested_url: str
    final_url: str
    media_type: str
    page_count: int | None
    recorded_at: datetime
