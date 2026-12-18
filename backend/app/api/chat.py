import os

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
)

from google import genai
from sqlalchemy import select

from backend.app.database import (
    get_session_factory,
)

from backend.app.models import (
    Document,
    DocumentVersion,
    URLSourceSnapshot,
)

from backend.app.providers.gemini_chat_provider import (
    GeminiChatError,
    GeminiChatProvider,
)

from backend.app.schemas.chat import (
    ChatRequest,
)

from backend.app.schemas.chat_response import (
    ChatResponse,
    ChatSource,
)

from backend.app.schemas.url_source import (
    URLSourceResponse,
)

from backend.app.services.chat_service import (
    ChatError,
    answer_chat,
    validate_chat_input,
)

from backend.app.services.document_service import (
    calculate_content_hash,
)


CHAT_PIPELINE_VERSION = "1.0.0"


router = APIRouter(
    tags=["Conversational AI"],
)


@dataclass(frozen=True)
class ChatProviderConfig:

    generate: Callable[[str], str]
    provider_name: str
    model_name: str


def get_chat_provider() -> ChatProviderConfig:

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

    def generate(context: str) -> str:

        try:

            client = genai.Client(
                api_key=api_key
            )

            try:

                provider = GeminiChatProvider(
                    client=client,
                    model=model_name,
                )

                return provider(context)

            finally:

                client.close()

        except Exception as exc:

            # Keep provider internals and credentials
            # out of public HTTP responses.

            raise GeminiChatError(
                "AI conversational request failed"
            ) from exc

    return ChatProviderConfig(
        generate=generate,
        provider_name="gemini",
        model_name=model_name,
    )


ChatProvider = Annotated[
    ChatProviderConfig,
    Depends(get_chat_provider),
]


def read_chat_source(
    version_id: UUID,
) -> tuple[str, ChatSource]:

    factory = get_session_factory()

    with factory() as session:

        record = session.execute(
            select(
                DocumentVersion,
                Document,
                URLSourceSnapshot,
            )
            .join(
                Document,
                Document.id
                == DocumentVersion.document_id,
            )
            .outerjoin(
                URLSourceSnapshot,
                URLSourceSnapshot.document_version_id
                == DocumentVersion.id,
            )
            .where(
                DocumentVersion.id
                == version_id
            )
        ).one_or_none()

        if record is None:

            raise HTTPException(
                status_code=404,
                detail="Document version not found",
            )

        version, document, snapshot = record

        content = version.content

        if (
            calculate_content_hash(content)
            != version.content_sha256
        ):

            raise HTTPException(
                status_code=409,
                detail=(
                    "Source document integrity "
                    "check failed"
                ),
            )

        url_source = None

        if snapshot is not None:

            url_source = (
                URLSourceResponse.model_validate(
                    snapshot
                )
            )

        source = ChatSource(
            document_id=document.id,
            document_version_id=version.id,
            version_number=version.version_number,
            source_name=document.source_name,
            source_sha256=version.content_sha256,
            url_source=url_source,
        )

    # Return detached data after closing the session.

    return content, source


@router.post(
    "/document-versions/{version_id}/chat",
    response_model=ChatResponse,
)
def chat_with_document_version(
    version_id: UUID,
    request: ChatRequest,
    provider: ChatProvider,
):

    content, source = read_chat_source(
        version_id
    )

    try:

        validate_chat_input(
            content,
            request,
        )

    except ChatError as exc:

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    # AI inference is performed without an open
    # database transaction.

    try:

        result = answer_chat(
            source_content=content,
            request=request,
            provider=provider.generate,
        )

    except GeminiChatError as exc:

        raise HTTPException(
            status_code=502,
            detail="AI conversational request failed",
        ) from exc

    except ChatError as exc:

        raise HTTPException(
            status_code=502,
            detail=(
                "AI response failed "
                "conversational validation"
            ),
        ) from exc

    # Recheck the exact source snapshot after inference.
    # A newly created document version does not alter
    # the historical version explicitly requested.

    current_content, current_source = (
        read_chat_source(version_id)
    )

    if (
        current_content != content
        or current_source != source
    ):

        raise HTTPException(
            status_code=409,
            detail=(
                "Source changed during "
                "conversational inference"
            ),
        )

    return ChatResponse(
        source=source,
        provider=provider.provider_name,
        model_name=provider.model_name,
        pipeline_version=CHAT_PIPELINE_VERSION,
        result=result,
    )
