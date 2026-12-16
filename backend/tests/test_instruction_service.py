import json
import os

from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from sqlalchemy import delete, select

from backend.app.database import (
    get_session_factory,
)

from backend.app.models import (
    ActionAuthorization,
    ActionExecution,
    ActionProposal,
    Document,
    DocumentVersion,
    EventExtraction,
)

from backend.app.services import (
    instruction_service as service,
)

from backend.app.services.action_authorization import (
    authorize_action,
)


NOW = datetime(
    2026, 12, 16, 12, 0,
    tzinfo=timezone.utc,
)

BASE_INSTRUCTION = (
    "Schedule a client meeting on "
    "December 28, 2026 at 11:00 AM "
    "Asia/Kolkata"
)

requires_db = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


def make_provider(
    instruction=BASE_INSTRUCTION,
    duration_text=None,
    **overrides,
):

    response = {
        "state": "candidate",
        "title": "client meeting",
        "date_text": "December 28, 2026",
        "time_text": "11:00 AM",
        "timezone_text": "Asia/Kolkata",
        "evidence": instruction,
        "duration_text": duration_text,
    }

    response.update(overrides)

    return Mock(
        return_value=json.dumps(response)
    )


def prepare(
    instruction=BASE_INSTRUCTION,
    provider=None,
    now=NOW,
):

    if provider is None:

        provider = make_provider(
            instruction
        )

    return service.prepare_instruction(
        instruction,
        provider,
        now=now,
    )


def test_default_duration():

    result = prepare()

    assert result.extraction.status == (
        "evidence_matched"
    )

    assert result.payload["title"] == (
        "client meeting"
    )

    assert result.payload["duration_minutes"] == 30

    assert result.payload["duration_source"] == (
        "policy_default"
    )

    assert result.payload["local_start"] == (
        "2026-12-28T11:00:00+05:30"
    )

    assert result.payload["utc_start"] == (
        "2026-12-28T05:30:00+00:00"
    )

    assert result.payload["requires_approval"] is True


@pytest.mark.parametrize(
    "duration_text,expected_minutes",
    [
        ("one hour", 60),
        ("45 minutes", 45),
        ("2 hours", 120),
        ("1 minute", 1),
        ("8 hours", 480),
    ],
)
def test_requested_duration(
    duration_text,
    expected_minutes,
):

    instruction = (
        BASE_INSTRUCTION
        + f" for {duration_text}"
    )

    provider = make_provider(
        instruction,
        duration_text=duration_text,
    )

    result = prepare(
        instruction,
        provider,
    )

    assert result.payload[
        "duration_minutes"
    ] == expected_minutes

    assert result.payload[
        "duration_source"
    ] == "explicit_request"

    provider.assert_called_once_with(
        instruction
    )


@pytest.mark.parametrize(
    "duration_text",
    [
        "0 minutes",
        "9 hours",
        "a while",
    ],
)
def test_invalid_duration_rejected(
    duration_text,
):

    instruction = (
        BASE_INSTRUCTION
        + f" for {duration_text}"
    )

    with pytest.raises(
        service.InstructionError
    ):

        prepare(
            instruction,
            make_provider(
                instruction,
                duration_text=duration_text,
            ),
        )


def test_unquoted_duration_rejected():

    provider = make_provider(
        duration_text="2 hours"
    )

    with pytest.raises(
        service.InstructionError,
        match="not supported by source evidence",
    ):

        prepare(
            provider=provider
        )


def test_missing_required_information():

    provider = make_provider(
        timezone_text=None
    )

    with pytest.raises(
        service.InstructionError,
        match="Please clarify",
    ):

        prepare(
            provider=provider
        )


@pytest.mark.parametrize(
    "state",
    [
        "no_event",
        "ambiguous",
    ],
)
def test_non_candidate_rejected(state):

    provider = make_provider(
        state=state,
        title=None,
        date_text=None,
        time_text=None,
        timezone_text=None,
        evidence=None,
    )

    with pytest.raises(
        service.InstructionError,
        match="Please clarify",
    ):

        prepare(
            provider=provider
        )


@pytest.mark.parametrize(
    "instruction",
    [
        "   ",
        "Invalid\x00instruction",
        "x" * 4001,
    ],
)
def test_invalid_instruction_rejected_before_ai(
    instruction,
):

    provider = Mock()

    with pytest.raises(
        service.InstructionError
    ):

        prepare(
            instruction,
            provider,
        )

    provider.assert_not_called()


@pytest.mark.parametrize(
    "raw_response",
    [
        "not JSON",
        "{}",
    ],
)
def test_invalid_ai_response(
    raw_response,
):

    provider = Mock(
        return_value=raw_response
    )

    with pytest.raises(
        service.InstructionError
    ):

        prepare(
            provider=provider
        )


def test_ambiguous_timezone_rejected():

    instruction = BASE_INSTRUCTION.replace(
        "Asia/Kolkata",
        "IST",
    )

    provider = make_provider(
        instruction,
        timezone_text="IST",
    )

    with pytest.raises(
        service.InstructionError,
        match="timezone",
    ):

        prepare(
            instruction,
            provider,
        )


def test_past_event_rejected():

    past_reference = datetime(
        2026, 12, 29,
        tzinfo=timezone.utc,
    )

    with pytest.raises(
        service.InstructionError,
        match="future",
    ):

        prepare(
            now=past_reference
        )


def test_invalid_instruction_creates_no_records():

    factory = Mock()

    provider = make_provider(
        date_text=None
    )

    with pytest.raises(
        service.InstructionError
    ):

        service.persist_instruction_proposal(
            factory,
            BASE_INSTRUCTION,
            provider,
            provider_name="gemini",
            model_name="test-model",
            now=NOW,
        )

    factory.begin.assert_not_called()


@requires_db
def test_persist_instruction_and_authorize():

    factory = get_session_factory()

    instruction = (
        BASE_INSTRUCTION + " for one hour"
    )

    result = (
        service.persist_instruction_proposal(
            factory,
            instruction,
            make_provider(
                instruction,
                duration_text="one hour",
            ),
            provider_name="gemini",
            model_name="test-model",
            now=NOW,
        )
    )

    try:

        with factory() as session:

            document = session.get(
                Document,
                result.document_id,
            )

            version = session.get(
                DocumentVersion,
                result.version_id,
            )

            extraction = session.get(
                EventExtraction,
                result.extraction_id,
            )

            proposal = session.get(
                ActionProposal,
                result.proposal_id,
            )

            assert document.source_name == (
                "User instructions"
            )

            assert version.content == instruction

            assert version.version_number == 1

            assert extraction.document_version_id == (
                version.id
            )

            assert extraction.source_sha256 == (
                version.content_sha256
            )

            assert extraction.pipeline_version == (
                service.INSTRUCTION_PIPELINE_VERSION
            )

            assert proposal.status == (
                "pending_approval"
            )

            assert proposal.payload[
                "duration_minutes"
            ] == 60

            assert proposal.proposal_sha256 == (
                result.proposal_sha256
            )

            authorization = session.scalar(
                select(ActionAuthorization)
                .where(
                    ActionAuthorization.proposal_id
                    == proposal.id
                )
            )

            execution = session.scalar(
                select(ActionExecution)
                .where(
                    ActionExecution.proposal_id
                    == proposal.id
                )
            )

            assert authorization is None
            assert execution is None

        # Verify compatibility with the actual
        # existing authorization engine.

        approved = authorize_action(
            factory=factory,
            proposal_id=result.proposal_id,
            expected_sha256=(
                result.proposal_sha256
            ),
            decision="approved",
            now=NOW,
        )

        assert approved.decision == "approved"
        assert approved.created is True

        with factory() as session:

            proposal = session.get(
                ActionProposal,
                result.proposal_id,
            )

            assert proposal.status == "approved"

    finally:

        with factory.begin() as session:

            session.execute(
                delete(ActionAuthorization)
                .where(
                    ActionAuthorization.proposal_id
                    == result.proposal_id
                )
            )

            session.execute(
                delete(ActionProposal)
                .where(
                    ActionProposal.id
                    == result.proposal_id
                )
            )

            session.execute(
                delete(EventExtraction)
                .where(
                    EventExtraction.id
                    == result.extraction_id
                )
            )

            session.execute(
                delete(DocumentVersion)
                .where(
                    DocumentVersion.id
                    == result.version_id
                )
            )

            session.execute(
                delete(Document)
                .where(
                    Document.id
                    == result.document_id
                )
            )


@requires_db
def test_proposal_failure_rolls_back_everything(
    monkeypatch,
):

    factory = get_session_factory()

    created = []

    original_create = service.create_document

    def capture_document(*args, **kwargs):

        result = original_create(
            *args,
            **kwargs,
        )

        created.append(result)

        return result

    def fail_fingerprint(**kwargs):

        raise RuntimeError(
            "Simulated proposal failure"
        )

    monkeypatch.setattr(
        service,
        "create_document",
        capture_document,
    )

    monkeypatch.setattr(
        service,
        "calculate_proposal_hash",
        fail_fingerprint,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated proposal failure",
    ):

        service.persist_instruction_proposal(
            factory,
            BASE_INSTRUCTION,
            make_provider(),
            provider_name="gemini",
            model_name="test-model",
            now=NOW,
        )

    assert len(created) == 1

    original = created[0]

    with factory() as session:

        assert session.get(
            Document,
            original.document_id,
        ) is None

        assert session.get(
            DocumentVersion,
            original.version_id,
        ) is None

        extraction = session.scalar(
            select(EventExtraction)
            .where(
                EventExtraction.document_version_id
                == original.version_id
            )
        )

        assert extraction is None
