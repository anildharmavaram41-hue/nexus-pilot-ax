from google import genai
from google.genai import errors

from backend.app.schemas.chat import ChatCandidate

from backend.app.services.chat_service import (
    ChatError,
    CHAT_SYSTEM_INSTRUCTION,
)


class GeminiChatError(ChatError):
    pass


class GeminiChatProvider:

    def __init__(
        self,
        client: genai.Client,
        model: str,
    ):

        self.client = client
        self.model = model

    def __call__(self, context: str) -> str:

        try:

            response = (
                self.client.models.generate_content(
                    model=self.model,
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
            )

            text = response.text

        except errors.APIError as exc:

            raise GeminiChatError(
                "Gemini conversational request failed"
            ) from exc

        if (
            not isinstance(text, str)
            or not text.strip()
        ):

            raise GeminiChatError(
                "Gemini returned an empty "
                "or invalid conversational response"
            )

        return text
