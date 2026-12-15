from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend.app.schemas.extraction import ExtractionResult


class ExtractionRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_version_id: UUID
    source_sha256: str
    provider: str
    model_name: str
    pipeline_version: str
    result: ExtractionResult
    created_at: datetime
