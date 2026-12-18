from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class DocumentCreate(BaseModel):
    source_name: str = Field(
        min_length=1,
        max_length=255,
    )

    content: str = Field(
        min_length=1,
        max_length=1_000_000,
    )


class DocumentVersionCreate(BaseModel):
    content: str = Field(
        min_length=1,
        max_length=1_000_000,
    )


class IngestionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    document_id: UUID
    version_id: UUID
    version_number: int
    content_sha256: str
    status: Literal["created", "updated", "unchanged"]


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    source_name: str
    created_at: datetime


class DocumentVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    version_number: int
    content_sha256: str
    created_at: datetime


class DocumentVersionDetail(DocumentVersionResponse):
    content: str
