import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from google import genai
from sqlalchemy import select

from backend.app.database import get_session_factory
from backend.app.models import DocumentVersion, EventExtraction
from backend.app.providers.gemini_provider import GeminiProvider
from backend.app.schemas.extraction_record import (
    ExtractionRecordResponse,
)
from backend.app.services.extraction_persistence import (
    SourceIntegrityError,
    SourceVersionNotFoundError,
    persist_event_extraction,
)
from backend.app.services.extraction_service import (
    ExtractionError,
)


router = APIRouter(
    tags=["AI Extractions"],
)


class ProviderCallError(Exception):
    pass


@dataclass(frozen=True)
class ProviderConfig:
    generate: Callable[[str], str]
    provider_name: str
    model_name: str


def get_extraction_provider() -> ProviderConfig:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model_name = os.getenv("GEMINI_MODEL", "").strip()

    if not api_key or not model_name:
        raise HTTPException(
            status_code=503,
            detail="AI provider is not configured",
        )

    def generate(content: str) -> str:
        client = genai.Client(api_key=api_key)

        try:
            provider = GeminiProvider(
                client=client,
                model=model_name,
            )

            return provider(content)

        except ExtractionError as exc:
            raise ProviderCallError(
                "AI provider request failed"
            ) from exc

        finally:
            client.close()

    return ProviderConfig(
        generate=generate,
        provider_name="gemini",
        model_name=model_name,
    )


ExtractionProvider = Annotated[
    ProviderConfig,
    Depends(get_extraction_provider),
]


def read_extraction(
    extraction_id: UUID,
) -> ExtractionRecordResponse:

    factory = get_session_factory()

    with factory() as session:
        record = session.get(
            EventExtraction,
            extraction_id,
        )

        if record is None:
            raise HTTPException(
                status_code=404,
                detail="Extraction not found",
            )

        return ExtractionRecordResponse.model_validate(
            record
        )


@router.post(
    "/document-versions/{version_id}/extractions",
    response_model=ExtractionRecordResponse,
    status_code=201,
)
def create_extraction(
    version_id: UUID,
    provider: ExtractionProvider,
):
    try:
        extraction_id = persist_event_extraction(
            factory=get_session_factory(),
            document_version_id=version_id,
            provider=provider.generate,
            provider_name=provider.provider_name,
            model_name=provider.model_name,
        )

    except SourceVersionNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Document version not found",
        ) from exc

    except SourceIntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="Source document integrity check failed",
        ) from exc

    except ProviderCallError as exc:
        raise HTTPException(
            status_code=502,
            detail="AI provider request failed",
        ) from exc

    except ExtractionError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    return read_extraction(extraction_id)


@router.get(
    "/document-versions/{version_id}/extractions",
    response_model=list[ExtractionRecordResponse],
)
def retrieve_version_extractions(version_id: UUID):
    factory = get_session_factory()

    with factory() as session:
        version = session.get(
            DocumentVersion,
            version_id,
        )

        if version is None:
            raise HTTPException(
                status_code=404,
                detail="Document version not found",
            )

        records = session.scalars(
            select(EventExtraction)
            .where(
                EventExtraction.document_version_id
                == version_id
            )
            .order_by(
                EventExtraction.created_at,
                EventExtraction.id,
            )
        ).all()

        return [
            ExtractionRecordResponse.model_validate(record)
            for record in records
        ]


@router.get(
    "/extractions/{extraction_id}",
    response_model=ExtractionRecordResponse,
)
def retrieve_extraction(extraction_id: UUID):
    return read_extraction(extraction_id)
