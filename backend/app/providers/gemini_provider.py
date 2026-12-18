from google import genai
from google.genai import errors

from backend.app.schemas.extraction import EventCandidate
from backend.app.services.extraction_service import (
    ExtractionError,
    SYSTEM_INSTRUCTION,
)


class GeminiProvider:

    def __init__(
        self,
        client: genai.Client,
        model: str,
    ):
        self.client = client
        self.model = model

    def __call__(self, content: str) -> str:

        try:
            response = self.client.models.generate_content(
                model=self.model,
                contents=content,
                config={
                    "system_instruction": SYSTEM_INSTRUCTION,
                    "response_mime_type": "application/json",
                    "response_json_schema": (
                        EventCandidate.model_json_schema()
                    ),
                },
            )

        except errors.APIError as exc:
            raise ExtractionError(
                "Gemini API request failed"
            ) from exc

        if not response.text:
            raise ExtractionError(
                "Gemini returned an empty response"
            )

        return response.text
