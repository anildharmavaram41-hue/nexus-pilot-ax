import os

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
)

from google import genai

from backend.app.api.actions import (
    read_proposal,
)

from backend.app.database import (
    get_session_factory,
)

from backend.app.providers.gemini_instruction_provider import (
    GeminiInstructionError,
    GeminiInstructionProvider,
)

from backend.app.schemas.instruction import (
    InstructionRequest,
    InstructionResponse,
)

from backend.app.services.instruction_service import (
    InstructionError,
    persist_instruction_proposal,
    validate_instruction,
)


router = APIRouter(
    tags=["Natural Language Instructions"],
)


@dataclass(frozen=True)
class InstructionProviderConfig:

    generate: Callable[[str], str]
    provider_name: str
    model_name: str


def get_instruction_time() -> datetime:

    return datetime.now(
        timezone.utc
    )


def get_instruction_provider() -> InstructionProviderConfig:

    api_key = os.getenv(
        "GEMINI_API_KEY",
        "",
    ).strip()

    model_name = os.getenv(
        "GEMINI_MODEL",
        "",
    ).strip()

    if not api_key or not model_name:

        raise HTTPException(
            status_code=503,
            detail="AI provider is not configured",
        )

    def generate(instruction: str) -> str:

        try:

            client = genai.Client(
                api_key=api_key
            )

            try:

                provider = GeminiInstructionProvider(
                    client=client,
                    model=model_name,
                )

                return provider(
                    instruction
                )

            finally:

                client.close()

        except Exception as exc:

            raise GeminiInstructionError(
                "AI instruction request failed"
            ) from exc

    return InstructionProviderConfig(
        generate=generate,
        provider_name="gemini",
        model_name=model_name,
    )


InstructionProvider = Annotated[
    InstructionProviderConfig,
    Depends(get_instruction_provider),
]


InstructionTime = Annotated[
    datetime,
    Depends(get_instruction_time),
]


@router.post(
    "/instructions/proposals",
    response_model=InstructionResponse,
    status_code=201,
)
def create_instruction_proposal(
    body: InstructionRequest,
    provider: InstructionProvider,
    now: InstructionTime,
):

    try:

        validate_instruction(
            body.instruction
        )

        result = persist_instruction_proposal(
            factory=get_session_factory(),
            instruction=body.instruction,
            provider=provider.generate,
            provider_name=provider.provider_name,
            model_name=provider.model_name,
            now=now,
        )

    except GeminiInstructionError as exc:

        raise HTTPException(
            status_code=502,
            detail="AI instruction request failed",
        ) from exc

    except InstructionError as exc:

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    return InstructionResponse(
        document_id=result.document_id,
        version_id=result.version_id,
        extraction_id=result.extraction_id,
        proposal=read_proposal(
            result.proposal_id
        ),
    )
