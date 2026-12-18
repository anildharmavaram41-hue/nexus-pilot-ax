from uuid import UUID

from pydantic import BaseModel

from backend.app.schemas.chat import ChatResult
from backend.app.schemas.url_source import (
    URLSourceResponse,
)


class ChatSource(BaseModel):

    document_id: UUID
    document_version_id: UUID
    version_number: int
    source_name: str
    source_sha256: str
    url_source: URLSourceResponse | None = None


class ChatResponse(BaseModel):

    source: ChatSource
    provider: str
    model_name: str
    pipeline_version: str
    result: ChatResult
