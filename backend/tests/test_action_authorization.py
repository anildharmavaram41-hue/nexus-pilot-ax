import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from backend.app.database import get_session_factory
from backend.app.models import (
    ActionAuthorization,
    ActionProposal,
    Document,
    DocumentVersion,
    EventExtraction,
)
from backend.app.services.document_service import (
    add_document_version,
    create_document,
)
from backend.app.services.extraction_persistence import (
    persist_event_extraction,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    StaleSourceVersionError,
    persist_action_proposal,
)
from backend.app.services.action_planning import (
    ActionPlanningError,
)
from backend.app.services.action_authorization import (
    AuthorizationError,
    AuthorizationConflictError,
    FingerprintMismatchError,
    ProposalNotFoundError,
    authorize_action,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


REFERENCE_NOW = datetime(
    2026, 12, 15, 12, 0,
    tzinfo=timezone.utc,
)

SOURCE = (
    "Your technical interview is scheduled for "
    "December 22, 2026 at 2:00 PM Asia/Kolkata."
)

UPDATED_SOURCE = SOURCE.replace(
    "December 22",
    "December 24",
)


def make_provider(
    date_text="December 22, 2026",
):

    evidence = SOURCE.replace(
        "December 22, 2026",
        date_text,
    )

    return Mock(
        return_value=json.dumps({
            "state": "candidate",
            "title": "technical interview",
            "date_text": date_text,
            "time_text": "2:00 PM",
            "timezone_text": "Asia/Kolkata",
            "evidence": evidence,
        })
    )


@pytest.fixture
def authorization_context():

    factory = get_session_factory()

    with factory.begin() as session:
        document = create_document(
            session,
            "authorization_test.txt",
            SOURCE,
        )

    try:
        extraction_id = persist_event_extraction(
            factory=factory,
            document_version_id=document.version_id,
            provider=make_provider(),
            provider_name="gemini",
            model_name="test-model",
        )

        proposal = persist_action_proposal(
            factory=factory,
            extraction_id=extraction_id,
            now=REFERENCE_NOW,
        )

        yield document, extraction_id, proposal

    finally:
        with factory.begin() as session:

            version_ids = select(
                DocumentVersion.id
            ).where(
                DocumentVersion.document_id
                == document.document_id
            )

            extraction_ids = select(
                EventExtraction.id
            ).where(
                EventExtraction.document_version_id.in_(
                    version_ids
                )
            )

            proposal_ids = select(
                ActionProposal.id
            ).where(
                ActionProposal.extraction_id.in_(
                    extraction_ids
                )
            )

            session.execute(
                delete(ActionAuthorization).where(
                    ActionAuthorization.proposal_id.in_(
                        proposal_ids
                    )
                )
            )

            session.execute(
                delete(ActionProposal).where(
                    ActionProposal.extraction_id.in_(
                        extraction_ids
                    )
                )
            )

            session.execute(
                delete(EventExtraction).where(
                    EventExtraction.document_version_id.in_(
                        version_ids
                    )
                )
            )

            session.execute(
                delete(DocumentVersion).where(
                    DocumentVersion.document_id
                    == document.document_id
                )
            )

            session.execute(
                delete(Document).where(
                    Document.id == document.document_id
                )
            )


def decide(
    proposal,
    decision="approved",
    expected_sha256=None,
    now=REFERENCE_NOW,
):

    fingerprint = (
        proposal.proposal_sha256
        if expected_sha256 is None
        else expected_sha256
    )

    return authorize_action(
        factory=get_session_factory(),
        proposal_id=proposal.proposal_id,
        expected_sha256=fingerprint,
        decision=decision,
        now=now,
    )


def get_state(proposal_id):

    with get_session_factory()() as session:

        proposal = session.get(
            ActionProposal,
            proposal_id,
        )

        records = session.scalars(
            select(ActionAuthorization).where(
                ActionAuthorization.proposal_id
                == proposal_id
            )
        ).all()

        return proposal.status, records


def assert_pending(proposal):

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "pending_approval"
    assert records == []


def revise_document(
    document,
    content=UPDATED_SOURCE,
):

    with get_session_factory().begin() as session:

        return add_document_version(
            session,
            document.document_id,
            content,
        )


def test_valid_approval(authorization_context):

    _, _, proposal = authorization_context

    result = decide(proposal)

    assert result.created is True
    assert result.decision == "approved"

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "approved"
    assert len(records) == 1
    assert records[0].id == result.authorization_id

    assert records[0].proposal_sha256 == (
        proposal.proposal_sha256
    )


def test_valid_rejection(authorization_context):

    _, _, proposal = authorization_context

    result = decide(
        proposal,
        decision="rejected",
    )

    status, records = get_state(
        proposal.proposal_id
    )

    assert result.created is True
    assert status == "rejected"
    assert len(records) == 1
    assert records[0].decision == "rejected"


def test_repeated_approval_is_idempotent(
    authorization_context,
):

    _, _, proposal = authorization_context

    first = decide(proposal)
    second = decide(proposal)

    assert first.created is True
    assert second.created is False

    assert first.authorization_id == (
        second.authorization_id
    )

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "approved"
    assert len(records) == 1


@pytest.mark.parametrize(
    "first_decision,second_decision",
    [
        ("approved", "rejected"),
        ("rejected", "approved"),
    ],
)
def test_conflicting_decision_rejected(
    authorization_context,
    first_decision,
    second_decision,
):

    _, _, proposal = authorization_context

    decide(proposal, decision=first_decision)

    with pytest.raises(AuthorizationConflictError):

        decide(
            proposal,
            decision=second_decision,
        )

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == first_decision
    assert len(records) == 1


def test_incorrect_fingerprint_rejected(
    authorization_context,
):

    _, _, proposal = authorization_context

    with pytest.raises(FingerprintMismatchError):

        decide(
            proposal,
            expected_sha256="0" * 64,
        )

    assert_pending(proposal)


def test_outdated_source_rejected(
    authorization_context,
):

    document, _, proposal = authorization_context

    revise_document(document)

    with pytest.raises(StaleSourceVersionError):
        decide(proposal)

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "superseded"
    assert records == []


def test_old_approval_cannot_be_reused(
    authorization_context,
):

    document, _, proposal = authorization_context

    original = decide(proposal)

    revise_document(document)

    with pytest.raises(StaleSourceVersionError):
        decide(proposal)

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "superseded"
    assert len(records) == 1

    assert records[0].id == (
        original.authorization_id
    )

    assert records[0].decision == "approved"


def test_modified_payload_rejected(
    authorization_context,
):

    _, _, proposal = authorization_context

    with get_session_factory().begin() as session:

        record = session.get(
            ActionProposal,
            proposal.proposal_id,
        )

        record.payload = {
            **record.payload,
            "duration_minutes": 90,
        }

    with pytest.raises(
        ActionIntegrityError,
        match="fingerprint is inconsistent",
    ):
        decide(proposal)

    assert_pending(proposal)


def test_source_hash_mismatch_rejected(
    authorization_context,
):

    document, _, proposal = authorization_context

    with get_session_factory().begin() as session:

        version = session.get(
            DocumentVersion,
            document.version_id,
        )

        version.content_sha256 = "0" * 64

    with pytest.raises(
        ActionIntegrityError,
        match="hash mismatch",
    ):
        decide(proposal)

    assert_pending(proposal)


def test_modified_evidence_rejected(
    authorization_context,
):

    _, extraction_id, proposal = authorization_context

    with get_session_factory().begin() as session:

        extraction = session.get(
            EventExtraction,
            extraction_id,
        )

        result = dict(extraction.result)
        candidate = dict(result["candidate"])

        candidate["date_text"] = (
            "December 30, 2026"
        )

        result["candidate"] = candidate
        extraction.result = result

    with pytest.raises(
        ActionIntegrityError,
        match="evidence validation",
    ):
        decide(proposal)

    assert_pending(proposal)


def test_expired_event_rejected(
    authorization_context,
):

    _, _, proposal = authorization_context

    expired_now = datetime(
        2026, 12, 23, 12, 0,
        tzinfo=timezone.utc,
    )

    with pytest.raises(
        ActionPlanningError,
        match="must be scheduled in the future",
    ):
        decide(proposal, now=expired_now)

    assert_pending(proposal)


def test_unknown_proposal_rejected():

    with pytest.raises(ProposalNotFoundError):

        authorize_action(
            factory=get_session_factory(),
            proposal_id=uuid4(),
            expected_sha256="0" * 64,
            decision="approved",
            now=REFERENCE_NOW,
        )


def test_invalid_decision_rejected(
    authorization_context,
):

    _, _, proposal = authorization_context

    with pytest.raises(
        AuthorizationError,
        match="Invalid authorization decision",
    ):
        decide(proposal, decision="execute")

    assert_pending(proposal)


def test_concurrent_identical_approvals(
    authorization_context,
):

    _, _, proposal = authorization_context

    barrier = Barrier(2)

    def worker():

        barrier.wait(timeout=10)
        return decide(proposal)

    with ThreadPoolExecutor(max_workers=2) as executor:

        first_future = executor.submit(worker)
        second_future = executor.submit(worker)

        first = first_future.result(timeout=30)
        second = second_future.result(timeout=30)

    assert first.authorization_id == (
        second.authorization_id
    )

    assert sorted(
        [first.created, second.created]
    ) == [False, True]

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "approved"
    assert len(records) == 1


def test_concurrent_conflicting_decisions(
    authorization_context,
):

    _, _, proposal = authorization_context

    barrier = Barrier(2)

    def worker(decision):

        barrier.wait(timeout=10)

        try:
            return decide(
                proposal,
                decision=decision,
            ).decision

        except AuthorizationConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:

        first = executor.submit(worker, "approved")
        second = executor.submit(worker, "rejected")

        outcomes = [
            first.result(timeout=30),
            second.result(timeout=30),
        ]

    assert outcomes.count("conflict") == 1

    status, records = get_state(
        proposal.proposal_id
    )

    assert len(records) == 1
    assert status == records[0].decision
    assert status in ("approved", "rejected")
    assert status in outcomes


# New supersession and revision reliability tests.


def test_identical_revision_preserves_approval(
    authorization_context,
):

    document, _, proposal = authorization_context

    original = decide(proposal)

    revision = revise_document(
        document,
        content=SOURCE,
    )

    assert revision.status == "unchanged"
    assert revision.version_id == document.version_id

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "approved"
    assert len(records) == 1

    assert records[0].id == (
        original.authorization_id
    )


def test_revision_preserves_rejected_proposal(
    authorization_context,
):

    document, _, proposal = authorization_context

    original = decide(
        proposal,
        decision="rejected",
    )

    revise_document(document)

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "rejected"
    assert len(records) == 1
    assert records[0].decision == "rejected"

    assert records[0].id == (
        original.authorization_id
    )


def test_revision_supersedes_all_open_proposals(
    authorization_context,
):

    document, extraction_id, first = (
        authorization_context
    )

    decide(first)

    second = persist_action_proposal(
        factory=get_session_factory(),
        extraction_id=extraction_id,
        now=REFERENCE_NOW,
        duration_minutes=60,
    )

    assert_pending(second)

    revision = revise_document(document)

    assert revision.version_number == 2

    first_status, first_records = get_state(
        first.proposal_id
    )

    second_status, second_records = get_state(
        second.proposal_id
    )

    assert first_status == "superseded"
    assert second_status == "superseded"

    assert len(first_records) == 1
    assert first_records[0].decision == "approved"
    assert second_records == []


def test_revision_rollback_preserves_approval(
    authorization_context,
):

    document, _, proposal = authorization_context

    original = decide(proposal)

    factory = get_session_factory()

    with pytest.raises(
        RuntimeError,
        match="forced rollback",
    ):

        with factory.begin() as session:

            revision = add_document_version(
                session,
                document.document_id,
                UPDATED_SOURCE,
            )

            assert revision.version_number == 2

            record = session.get(
                ActionProposal,
                proposal.proposal_id,
            )

            assert record.status == "superseded"

            raise RuntimeError("forced rollback")

    status, records = get_state(
        proposal.proposal_id
    )

    assert status == "approved"
    assert len(records) == 1

    assert records[0].id == (
        original.authorization_id
    )

    with factory() as session:

        versions = session.scalars(
            select(DocumentVersion).where(
                DocumentVersion.document_id
                == document.document_id
            )
        ).all()

        assert len(versions) == 1
        assert versions[0].id == document.version_id


def test_new_version_requires_fresh_authorization(
    authorization_context,
):

    document, _, original = authorization_context

    decide(original)

    revision = revise_document(document)

    factory = get_session_factory()

    new_extraction_id = persist_event_extraction(
        factory=factory,
        document_version_id=revision.version_id,
        provider=make_provider(
            date_text="December 24, 2026"
        ),
        provider_name="gemini",
        model_name="test-model",
    )

    new_proposal = persist_action_proposal(
        factory=factory,
        extraction_id=new_extraction_id,
        now=REFERENCE_NOW,
    )

    assert original.proposal_id != (
        new_proposal.proposal_id
    )

    assert original.proposal_sha256 != (
        new_proposal.proposal_sha256
    )

    assert_pending(new_proposal)

    with pytest.raises(FingerprintMismatchError):

        decide(
            new_proposal,
            expected_sha256=original.proposal_sha256,
        )

    fresh_decision = decide(new_proposal)

    assert fresh_decision.decision == "approved"
    assert fresh_decision.created is True

    old_status, old_records = get_state(
        original.proposal_id
    )

    new_status, new_records = get_state(
        new_proposal.proposal_id
    )

    assert old_status == "superseded"
    assert new_status == "approved"
    assert len(old_records) == 1
    assert len(new_records) == 1


def test_concurrent_revision_and_approval(
    authorization_context,
):

    document, _, proposal = authorization_context

    barrier = Barrier(2)

    def approval_worker():

        barrier.wait(timeout=10)

        try:
            decide(proposal)
            return "approved"

        except StaleSourceVersionError:
            return "stale"

    def revision_worker():

        barrier.wait(timeout=10)

        return revise_document(document)

    with ThreadPoolExecutor(max_workers=2) as executor:

        approval_future = executor.submit(
            approval_worker
        )

        revision_future = executor.submit(
            revision_worker
        )

        outcome = approval_future.result(timeout=30)
        revision = revision_future.result(timeout=30)

    assert revision.version_number == 2

    status, records = get_state(
        proposal.proposal_id
    )

    # Regardless of which transaction won the race,
    # the outdated proposal must finish superseded.
    assert status == "superseded"

    if outcome == "approved":
        assert len(records) == 1
        assert records[0].decision == "approved"

    else:
        assert outcome == "stale"
        assert records == []

    with pytest.raises(StaleSourceVersionError):
        decide(proposal)
