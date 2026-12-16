from unittest.mock import Mock

import pytest

from google.genai import errors

from backend.app.providers.gemini_instruction_provider import (
    GeminiInstructionError,
    GeminiInstructionProvider,
)

from backend.app.services.instruction_service import (
    InstructionCandidate,
    InstructionError,
    INSTRUCTION_SYSTEM_INSTRUCTION,
    prepare_instruction,
)

from backend.tests.test_instruction_service import (
    BASE_INSTRUCTION,
    NOW,
    make_provider,
)


MODEL = "gemini-3.5-flash-lite"


def create_provider(response_text):

    client = Mock()

    client.models.generate_content.return_value.text = (
        response_text
    )

    provider = GeminiInstructionProvider(
        client=client,
        model=MODEL,
    )

    return client, provider


def test_instruction_provider_configuration():

    raw_response = (
        make_provider().return_value
    )

    client, provider = create_provider(
        raw_response
    )

    assert provider(
        BASE_INSTRUCTION
    ) == raw_response

    client.models.generate_content.assert_called_once_with(
        model=MODEL,
        contents=BASE_INSTRUCTION,
        config={
            "system_instruction": (
                INSTRUCTION_SYSTEM_INSTRUCTION
            ),
            "response_mime_type": (
                "application/json"
            ),
            "response_json_schema": (
                InstructionCandidate.model_json_schema()
            ),
        },
    )


def test_provider_integrates_with_planner():

    instruction = (
        BASE_INSTRUCTION
        + " for one hour"
    )

    raw_response = make_provider(
        instruction,
        duration_text="one hour",
    ).return_value

    client, provider = create_provider(
        raw_response
    )

    result = prepare_instruction(
        instruction,
        provider,
        now=NOW,
    )

    assert result.payload[
        "duration_minutes"
    ] == 60

    assert result.payload[
        "requires_approval"
    ] is True

    client.models.generate_content.assert_called_once()


@pytest.mark.parametrize(
    "response_text",
    [
        None,
        "",
        "   ",
    ],
)
def test_empty_response_rejected(
    response_text,
):

    _, provider = create_provider(
        response_text
    )

    with pytest.raises(
        GeminiInstructionError,
        match="empty or invalid",
    ):

        provider(
            BASE_INSTRUCTION
        )


def test_provider_api_failure():

    client, provider = create_provider(
        None
    )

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
        GeminiInstructionError,
        match="Gemini instruction request failed",
    ):

        provider(
            BASE_INSTRUCTION
        )


def test_fabricated_duration_rejected():

    raw_response = make_provider(
        duration_text="2 hours",
    ).return_value

    _, provider = create_provider(
        raw_response
    )

    with pytest.raises(
        InstructionError,
        match="not supported by source evidence",
    ):

        prepare_instruction(
            BASE_INSTRUCTION,
            provider,
            now=NOW,
        )

