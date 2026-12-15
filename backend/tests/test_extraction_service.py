import json
from unittest.mock import Mock

import pytest

from backend.app.providers.gemini_provider import GeminiProvider
from backend.app.services.extraction_service import (
    EvidenceValidationError,
    ExtractionError,
    extract_event,
)


SOURCE = (
    "Your technical interview is scheduled for "
    "December 22, 2026 at 2:00 PM IST."
)


def candidate_payload(**overrides):
    payload = {
        "state": "candidate",
        "title": "technical interview",
        "date_text": "December 22, 2026",
        "time_text": "2:00 PM",
        "timezone_text": "IST",
        "evidence": SOURCE,
    }

    payload.update(overrides)

    return payload


def mock_provider(**overrides):
    return Mock(
        return_value=json.dumps(
            candidate_payload(**overrides)
        )
    )


def test_valid_event_extraction():
    provider = mock_provider()

    result = extract_event(SOURCE, provider)

    assert result.status == "evidence_matched"
    assert result.missing_fields == []
    assert result.evidence_start == 0
    assert result.evidence_end == len(SOURCE)

    provider.assert_called_once_with(SOURCE)


def test_missing_timezone_requires_review():
    provider = mock_provider(
        timezone_text=None
    )

    result = extract_event(SOURCE, provider)

    assert result.status == "needs_review"
    assert result.missing_fields == [
        "timezone_text"
    ]


def test_hallucinated_date_rejected():
    provider = mock_provider(
        date_text="December 25, 2026"
    )

    with pytest.raises(
        EvidenceValidationError,
        match="Unsupported extracted field",
    ):
        extract_event(SOURCE, provider)


def test_hallucinated_time_rejected():
    provider = mock_provider(
        time_text="5:00 PM"
    )

    with pytest.raises(
        EvidenceValidationError,
        match="Unsupported extracted field",
    ):
        extract_event(SOURCE, provider)


def test_fabricated_evidence_rejected():
    provider = mock_provider(
        evidence="The interview is confirmed."
    )

    with pytest.raises(
        EvidenceValidationError,
        match="Evidence does not exist",
    ):
        extract_event(SOURCE, provider)


def test_repeated_evidence_rejected():
    provider = mock_provider()

    content = SOURCE + "\n" + SOURCE

    with pytest.raises(
        EvidenceValidationError,
        match="Evidence location is ambiguous",
    ):
        extract_event(content, provider)


def test_invalid_json_rejected():
    provider = Mock(
        return_value="Invalid JSON response"
    )

    with pytest.raises(
        ExtractionError,
        match="invalid structured response",
    ):
        extract_event(SOURCE, provider)


def test_unexpected_output_field_rejected():
    provider = mock_provider(
        execute_immediately=True
    )

    with pytest.raises(
        ExtractionError,
        match="invalid structured response",
    ):
        extract_event(SOURCE, provider)


def test_no_event_response():
    provider = mock_provider(
        state="no_event",
        title=None,
        date_text=None,
        time_text=None,
        timezone_text=None,
        evidence=None,
    )

    result = extract_event(
        "Thank you for your application.",
        provider,
    )

    assert result.status == "no_event"


def test_inconsistent_ambiguous_response_rejected():
    provider = mock_provider(
        state="ambiguous"
    )

    with pytest.raises(
        EvidenceValidationError,
        match="Non-candidate response",
    ):
        extract_event(SOURCE, provider)


def test_empty_document_rejected_before_llm_call():
    provider = mock_provider()

    with pytest.raises(
        ExtractionError,
        match="cannot be empty",
    ):
        extract_event("   ", provider)

    provider.assert_not_called()


def test_oversized_document_rejected_before_llm_call():
    provider = mock_provider()

    with pytest.raises(
        ExtractionError,
        match="extraction limit",
    ):
        extract_event("a" * 50_001, provider)

    provider.assert_not_called()


def test_gemini_provider_adapter():
    client = Mock()

    client.models.generate_content.return_value.text = (
        json.dumps(candidate_payload())
    )

    provider = GeminiProvider(
        client=client,
        model="test-model",
    )

    result = extract_event(
        SOURCE,
        provider,
    )

    assert result.status == "evidence_matched"

    client.models.generate_content.assert_called_once()

    arguments = (
        client.models.generate_content.call_args.kwargs
    )

    assert arguments["model"] == "test-model"
    assert arguments["contents"] == SOURCE

    assert (
        arguments["config"]["response_mime_type"]
        == "application/json"
    )


def test_empty_gemini_response_rejected():
    client = Mock()

    client.models.generate_content.return_value.text = None

    provider = GeminiProvider(
        client=client,
        model="test-model",
    )

    with pytest.raises(
        ExtractionError,
        match="empty response",
    ):
        extract_event(SOURCE, provider)
