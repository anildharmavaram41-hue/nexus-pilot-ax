import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from sqlalchemy import select

from backend.app.database import get_session_factory
from backend.app.models import ActionProposal
from backend.app.providers.calendar_provider import (
    CalendarTimeoutError,
    SimulatedCalendarProvider,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    StaleSourceVersionError,
)
from backend.app.services.action_update import (
    UpdateProposalError,
    persist_update_proposal,
)
from backend.app.services.extraction_persistence import (
    persist_event_extraction,
)

from backend.tests.test_action_authorization import (
    REFERENCE_NOW,
    authorization_context,
    get_state,
    make_provider,
    revise_document,
)
from backend.tests.test_action_execution import (
    execution_context,
)
from backend.tests.test_execution_worker import (
    dispatch,
    worker_context,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


def extract_revised_document(document):

    revision = revise_document(document)

    return persist_event_extraction(
        factory=get_session_factory(),
        document_version_id=revision.version_id,
        provider=make_provider(
            date_text="December 24, 2026"
        ),
        provider_name="gemini",
        model_name="test-model",
    )


@pytest.fixture
def update_proposal_context(worker_context):

    document, original, execution_id, provider, path = (
        worker_context
    )

    result = dispatch(
        execution_id,
        provider,
    )

    assert result.status == "succeeded"

    original_event = provider.get_event(
        document.document_id
    )

    assert original_event is not None

    extraction_id = extract_revised_document(
        document
    )

    return (
        document,
        original,
        execution_id,
        provider,
        path,
        original_event,
        extraction_id,
    )


def propose(extraction_id, provider):

    return persist_update_proposal(
        factory=get_session_factory(),
        extraction_id=extraction_id,
        provider=provider,
        now=REFERENCE_NOW,
    )


def get_proposals(extraction_id):

    with get_session_factory()() as session:

        return session.scalars(
            select(ActionProposal)
            .where(
                ActionProposal.extraction_id
                == extraction_id
            )
        ).all()


def test_update_proposal_binds_existing_event(
    update_proposal_context,
):

    (
        document,
        original,
        execution_id,
        provider,
        _,
        original_event,
        extraction_id,
    ) = update_proposal_context

    result = propose(
        extraction_id,
        provider,
    )

    records = get_proposals(
        extraction_id
    )

    assert len(records) == 1

    record = records[0]
    payload = record.payload
    target = payload["update_target"]

    assert result.created is True

    assert record.id == result.proposal_id

    assert record.status == "pending_approval"

    assert payload["action_type"] == (
        "update_calendar_event"
    )

    assert payload["utc_start"] == (
        "2026-12-24T08:30:00+00:00"
    )

    assert target["previous_execution_id"] == (
        str(execution_id)
    )

    assert target[
        "previous_document_version_id"
    ] == str(document.version_id)

    assert target["calendar_event_key"] == (
        str(document.document_id)
    )

    assert target["external_event_id"] == (
        original_event.external_event_id
    )

    assert target["expected_revision"] == 1

    assert target["previous_details"][
        "utc_start"
    ] == "2026-12-22T08:30:00+00:00"

    assert result.proposal_sha256 != (
        original.proposal_sha256
    )

    status, authorizations = get_state(
        result.proposal_id
    )

    assert status == "pending_approval"
    assert authorizations == []

    assert provider.get_event(
        document.document_id
    ) == original_event

    assert provider.count_events() == 1
    assert provider.count_operations() == 1


def test_repeated_update_proposal_is_idempotent(
    update_proposal_context,
):

    (
        _, _, _, provider, _, _, extraction_id,
    ) = update_proposal_context

    first = propose(
        extraction_id,
        provider,
    )

    second = propose(
        extraction_id,
        provider,
    )

    assert first.created is True
    assert second.created is False

    assert first.proposal_id == second.proposal_id

    assert first.proposal_sha256 == (
        second.proposal_sha256
    )

    assert len(
        get_proposals(extraction_id)
    ) == 1

    assert provider.count_operations() == 1


def test_unconfirmed_previous_execution_blocks_update(
    worker_context,
):

    document, _, _, provider, _ = (
        worker_context
    )

    # Execution remains queued, not succeeded.

    extraction_id = extract_revised_document(
        document
    )

    with pytest.raises(
        UpdateProposalError,
        match="not confirmed successful",
    ):

        propose(
            extraction_id,
            provider,
        )

    assert get_proposals(extraction_id) == []
    assert provider.count_events() == 0


def test_external_edit_blocks_update_proposal(
    update_proposal_context,
):

    (
        document,
        _,
        _,
        provider,
        _,
        original_event,
        extraction_id,
    ) = update_proposal_context

    edited = provider.simulate_external_edit(
        document.document_id,
        replace(
            original_event.details,
            title="Externally modified interview",
        ),
    )

    with pytest.raises(
        UpdateProposalError,
        match="differs",
    ):

        propose(
            extraction_id,
            provider,
        )

    assert get_proposals(extraction_id) == []

    assert provider.get_event(
        document.document_id
    ) == edited


def test_missing_external_event_blocks_update(
    update_proposal_context,
    tmp_path,
):

    (
        _, _, _, provider, _, _, extraction_id,
    ) = update_proposal_context

    empty_provider = SimulatedCalendarProvider(
        tmp_path / "empty_calendar.sqlite3"
    )

    with pytest.raises(
        UpdateProposalError,
        match="event is missing",
    ):

        propose(
            extraction_id,
            empty_provider,
        )

    assert get_proposals(extraction_id) == []

    assert provider.count_events() == 1
    assert empty_provider.count_events() == 0


def test_lookup_timeout_prevents_update_proposal(
    update_proposal_context,
):

    (
        _, _, _, provider, path, _, extraction_id,
    ) = update_proposal_context

    unavailable = SimulatedCalendarProvider(
        path,
        lookup_timeout=True,
    )

    with pytest.raises(CalendarTimeoutError):

        propose(
            extraction_id,
            unavailable,
        )

    assert get_proposals(extraction_id) == []

    assert provider.count_operations() == 1


def test_stale_extraction_cannot_plan_update(
    update_proposal_context,
):

    (
        document,
        _,
        _,
        provider,
        _,
        _,
        extraction_id,
    ) = update_proposal_context

    revise_document(
        document,
        content=(
            "Your technical interview is scheduled "
            "for December 26, 2026 at 2:00 PM "
            "Asia/Kolkata."
        ),
    )

    with pytest.raises(StaleSourceVersionError):

        propose(
            extraction_id,
            provider,
        )

    assert get_proposals(extraction_id) == []
    assert provider.count_operations() == 1


def test_revision_during_lookup_blocks_proposal(
    update_proposal_context,
):

    (
        document,
        _,
        _,
        provider,
        path,
        _,
        extraction_id,
    ) = update_proposal_context

    class RevisingProvider(
        SimulatedCalendarProvider
    ):

        def get_event(self, event_key):

            event = super().get_event(
                event_key
            )

            revise_document(
                document,
                content=(
                    "Your technical interview is scheduled "
                    "for December 26, 2026 at 2:00 PM "
                    "Asia/Kolkata."
                ),
            )

            return event

    revising = RevisingProvider(
        path
    )

    with pytest.raises(StaleSourceVersionError):

        propose(
            extraction_id,
            revising,
        )

    assert get_proposals(extraction_id) == []

    assert provider.count_operations() == 1


def test_modified_previous_payload_blocks_update(
    update_proposal_context,
):

    (
        _,
        original,
        _,
        provider,
        _,
        _,
        extraction_id,
    ) = update_proposal_context

    with get_session_factory().begin() as session:

        proposal = session.get(
            ActionProposal,
            original.proposal_id,
        )

        proposal.payload = {
            **proposal.payload,
            "title": "Tampered interview",
        }

    with pytest.raises(
        ActionIntegrityError,
        match="fingerprint mismatch",
    ):

        propose(
            extraction_id,
            provider,
        )

    assert get_proposals(extraction_id) == []

    assert provider.count_operations() == 1


def test_concurrent_identical_update_proposals(
    update_proposal_context,
):

    (
        _, _, _, provider, _, _, extraction_id,
    ) = update_proposal_context

    barrier = Barrier(2)

    def worker():

        barrier.wait(timeout=10)

        return propose(
            extraction_id,
            provider,
        )

    with ThreadPoolExecutor(
        max_workers=2
    ) as pool:

        first_future = pool.submit(worker)

        second_future = pool.submit(worker)

        first = first_future.result(
            timeout=30
        )

        second = second_future.result(
            timeout=30
        )

    assert first.proposal_id == second.proposal_id

    assert sorted(
        [first.created, second.created]
    ) == [False, True]

    assert len(
        get_proposals(extraction_id)
    ) == 1

    assert provider.count_events() == 1

    assert provider.count_operations() == 1


def test_unchanged_event_does_not_require_update(
    worker_context,
):

    document, _, execution_id, provider, _ = (
        worker_context
    )

    result = dispatch(
        execution_id,
        provider,
    )

    assert result.status == "succeeded"

    # Document content changes but the actual
    # interview information remains identical.

    revision = revise_document(
        document,
        content=(
            "Reminder: Your technical interview is "
            "scheduled for December 22, 2026 "
            "at 2:00 PM Asia/Kolkata."
        ),
    )

    extraction_id = persist_event_extraction(
        factory=get_session_factory(),
        document_version_id=revision.version_id,
        provider=make_provider(),
        provider_name="gemini",
        model_name="test-model",
    )

    with pytest.raises(
        UpdateProposalError,
        match="details are unchanged",
    ):

        propose(
            extraction_id,
            provider,
        )

    assert get_proposals(extraction_id) == []

    assert provider.count_events() == 1
    assert provider.count_operations() == 1
