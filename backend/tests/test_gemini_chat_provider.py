import json

from unittest.mock import Mock

import pytest

from google.genai import errors

from backend.app.schemas.chat import (
    ChatCandidate,
    ChatRequest,
)

from backend.app.providers.gemini_chat_provider import (
    GeminiChatError,
    GeminiChatProvider,
)

from backend.app.services.chat_service import (
    CHAT_SYSTEM_INSTRUCTION,
    ChatEvidenceError,
    answer_chat,
)


MODEL = "gemini-3.5-flash-lite"

SOURCE = (
    "Your technical interview is scheduled for "
    "December 24, 2026 at 3:00 PM Asia/Kolkata."
)

EVIDENCE = (
    "December 24, 2026 at 3:00 PM Asia/Kolkata."
)


def make_response(
    *,
    state="answered",
    answer="December 24, 2026 at 3:00 PM IST.",
    evidence=None,
):

    if evidence is None:
        evidence = [EVIDENCE]

    return json.dumps(
        {
            "state": state,
            "answer": answer,
            "evidence": evidence,
        }
    )


def make_provider(response_text):

    client = Mock()

    client.models.generate_content.return_value.text = (
        response_text
    )

    provider = GeminiChatProvider(
        client=client,
        model=MODEL,
    )

    return client, provider


def test_gemini_chat_request_configuration():

    raw_response = make_response()

    client, provider = make_provider(
        raw_response
    )

    context = json.dumps(
        {
            "source_content": SOURCE,
            "conversation_history": [],
            "user_message": "When is my interview?",
        }
    )

    result = provider(context)

    assert result == raw_response

    client.models.generate_content.assert_called_once_with(
        model=MODEL,
        contents=context,
        config={
            "system_instruction": (
                CHAT_SYSTEM_INSTRUCTION
            ),
            "response_mime_type": (
                "application/json"
            ),
            "response_json_schema": (
                ChatCandidate.model_json_schema()
            ),
        },
    )


def test_provider_integrates_with_chat_service():

    client, provider = make_provider(
        make_response()
    )

    result = answer_chat(
        source_content=SOURCE,
        request=ChatRequest(
            message="When is my interview?"
        ),
        provider=provider,
    )

    assert result.state == "answered"

    assert result.answer == (
        "December 24, 2026 at 3:00 PM IST."
    )

    assert len(result.evidence) == 1

    evidence = result.evidence[0]

    assert SOURCE[
        evidence.start:evidence.end
    ] == EVIDENCE

    client.models.generate_content.assert_called_once()


def test_gemini_api_failure_is_translated():

    client, provider = make_provider(None)

    client.models.generate_content.side_effect = (
        errors.APIError(
            503,
            {
                "error": {
                    "code": 503,
                    "message": "Service unavailable",
                    "status": "UNAVAILABLE",
                }
            },
        )
    )

    with pytest.raises(
        GeminiChatError,
        match="Gemini conversational request failed",
    ):

        provider("Test context")


@pytest.mark.parametrize(
    "response_text",
    [
        None,
        "",
        "   ",
    ],
)
def test_empty_provider_response_rejected(
    response_text,
):

    _, provider = make_provider(
        response_text
    )

    with pytest.raises(
        GeminiChatError,
        match="empty or invalid",
    ):

        provider("Test context")


def test_provider_cannot_bypass_evidence_validation():

    _, provider = make_provider(
        make_response(
            answer="Your interview is on December 31.",
            evidence=["December 31, 2026"],
        )
    )

    with pytest.raises(
        ChatEvidenceError,
        match="Evidence does not exist",
    ):

        answer_chat(
            source_content=SOURCE,
            request=ChatRequest(
                message="When is my interview?"
            ),
            provider=provider,
        )


def test_insufficient_information_response():

    _, provider = make_provider(
        make_response(
            state="insufficient_information",
            answer=(
                "The source does not specify "
                "the interview location."
            ),
            evidence=[],
        )
    )

    result = answer_chat(
        source_content=SOURCE,
        request=ChatRequest(
            message="Where is my interview?"
        ),
        provider=provider,
    )

    assert result.state == (
        "insufficient_information"
    )

    assert result.evidence == []
