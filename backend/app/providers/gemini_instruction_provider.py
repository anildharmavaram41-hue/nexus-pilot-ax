from google import genai
from google.genai import errors

from backend.app.services.instruction_service import (
    InstructionCandidate,
    InstructionError,
    INSTRUCTION_SYSTEM_INSTRUCTION,
)


class GeminiInstructionError(InstructionError):
    pass


class GeminiInstructionProvider:

    def __init__(
        self,
        client: genai.Client,
        model: str,
    ):

        self.client = client
        self.model = model

    def __call__(self, instruction: str) -> str:

        try:

            response = (
                self.client.models.generate_content(
                    model=self.model,
                    contents=instruction,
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
            )

            text = response.text

        except errors.APIError as exc:

            raise GeminiInstructionError(
                "Gemini instruction request failed"
            ) from exc

        if (
            not isinstance(text, str)
            or not text.strip()
        ):

            raise GeminiInstructionError(
                "Gemini returned an empty "
                "or invalid instruction response"
            )

        return text
