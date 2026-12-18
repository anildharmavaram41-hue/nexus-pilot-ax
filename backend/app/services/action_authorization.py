import hmac
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models import (
    ActionAuthorization,
    ActionProposal,
    Document,
    DocumentVersion,
    EventExtraction,
)
from backend.app.schemas.extraction import ExtractionResult
from backend.app.services.document_service import (
    calculate_content_hash,
)
from backend.app.services.extraction_service import (
    ExtractionError,
    verify_candidate,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    StaleSourceVersionError,
    calculate_proposal_hash,
)
from backend.app.services.action_update import (
    UpdateProposalError,
    build_update_payload,
    details_from_payload,
    load_previous_calendar_event,
    serialize_calendar_plan,
)


class ProposalNotFoundError(Exception):
    pass


class AuthorizationError(ValueError):
    pass


class AuthorizationConflictError(AuthorizationError):
    pass


class FingerprintMismatchError(AuthorizationError):
    pass


@dataclass(frozen=True)
class AuthorizationResult:
    authorization_id: UUID
    proposal_id: UUID
    proposal_sha256: str
    decision: str
    created: bool


@dataclass(frozen=True)
class ValidatedProposal:
    document_id: UUID
    document_version_id: UUID
    proposal: ActionProposal
    fingerprint: str


def reconstruct_proposal_payload(
    session: Session,
    *,
    proposal: ActionProposal,
    document_id: UUID,
    version: DocumentVersion,
    verified_result: ExtractionResult,
    now: datetime,
) -> dict:

    duration_source = proposal.payload.get(
        "duration_source"
    )

    if duration_source == "policy_default":

        duration = None

    elif duration_source == "explicit_request":

        duration = proposal.payload.get(
            "duration_minutes"
        )

        if type(duration) is not int:

            raise ActionIntegrityError(
                "Invalid explicit duration"
            )

    else:

        raise ActionIntegrityError(
            "Invalid duration source"
        )

    desired_payload = serialize_calendar_plan(
        verified_result,
        now=now,
        duration_minutes=duration,
    )

    action_type = proposal.payload.get(
        "action_type"
    )

    if action_type == "create_calendar_event":

        return desired_payload

    if action_type != "update_calendar_event":

        raise ActionIntegrityError(
            "Unsupported action type"
        )

    # Independently reconstruct the update target
    # using the previous confirmed execution.
    #
    # Never trust the target supplied inside the
    # stored proposal without verification.

    try:

        previous_execution, previous_event = (
            load_previous_calendar_event(
                session,
                document_id,
                version,
            )
        )

    except UpdateProposalError as exc:

        raise ActionIntegrityError(
            "Previous execution is not eligible "
            "for update authorization"
        ) from exc

    if (
        details_from_payload(desired_payload)
        == previous_event.details
    ):

        raise ActionIntegrityError(
            "Update proposal contains no event changes"
        )

    return build_update_payload(
        desired_payload,
        previous_execution,
        previous_event,
    )


def validate_locked_proposal(
    session: Session,
    proposal_id: UUID,
    *,
    now: datetime,
    expected_sha256: str | None = None,
) -> ValidatedProposal:

    # Caller owns the transaction.
    # Locks remain held until that transaction ends.

    binding = session.execute(
        select(
            DocumentVersion.document_id,
            DocumentVersion.id,
            EventExtraction.id,
        )
        .join(
            EventExtraction,
            EventExtraction.document_version_id
            == DocumentVersion.id,
        )
        .join(
            ActionProposal,
            ActionProposal.extraction_id
            == EventExtraction.id,
        )
        .where(ActionProposal.id == proposal_id)
    ).one_or_none()

    if binding is None:

        raise ProposalNotFoundError(
            "Action proposal not found"
        )

    document_id, version_id, extraction_id = binding

    # Preserve document-first lock ordering.

    locked_document = session.scalar(
        select(Document.id)
        .where(Document.id == document_id)
        .with_for_update()
    )

    if locked_document is None:

        raise ActionIntegrityError(
            "Source document no longer exists"
        )

    latest_version_id = session.scalar(
        select(DocumentVersion.id)
        .where(
            DocumentVersion.document_id
            == document_id
        )
        .order_by(
            DocumentVersion.version_number.desc()
        )
        .limit(1)
    )

    if latest_version_id != version_id:

        raise StaleSourceVersionError(
            "Proposal belongs to an outdated "
            "document version"
        )

    version = session.scalar(
        select(DocumentVersion)
        .where(DocumentVersion.id == version_id)
        .with_for_update()
    )

    extraction = session.scalar(
        select(EventExtraction)
        .where(EventExtraction.id == extraction_id)
        .with_for_update()
    )

    proposal = session.scalar(
        select(ActionProposal)
        .where(ActionProposal.id == proposal_id)
        .with_for_update()
    )

    if (
        version is None
        or extraction is None
        or proposal is None
        or version.document_id != document_id
        or extraction.document_version_id != version_id
        or proposal.extraction_id != extraction_id
    ):

        raise ActionIntegrityError(
            "Proposal source binding is inconsistent"
        )

    actual_hash = calculate_content_hash(
        version.content
    )

    if (
        actual_hash != version.content_sha256
        or actual_hash != extraction.source_sha256
    ):

        raise ActionIntegrityError(
            "Source content hash mismatch"
        )

    try:

        stored_result = ExtractionResult.model_validate(
            extraction.result
        )

        verified_result = verify_candidate(
            version.content,
            stored_result.candidate,
        )

    except (ValidationError, ExtractionError) as exc:

        raise ActionIntegrityError(
            "Stored extraction failed evidence validation"
        ) from exc

    if (
        verified_result.model_dump(mode="json")
        != extraction.result
    ):

        raise ActionIntegrityError(
            "Stored extraction metadata is inconsistent"
        )

    actual_fingerprint = calculate_proposal_hash(
        extraction_id=extraction_id,
        document_version_id=version_id,
        source_sha256=actual_hash,
        extraction_result=extraction.result,
        payload=proposal.payload,
    )

    if not hmac.compare_digest(
        actual_fingerprint,
        proposal.proposal_sha256,
    ):

        raise ActionIntegrityError(
            "Stored proposal fingerprint is inconsistent"
        )

    if (
        expected_sha256 is not None
        and not hmac.compare_digest(
            actual_fingerprint,
            expected_sha256,
        )
    ):

        raise FingerprintMismatchError(
            "Supplied proposal fingerprint does not match"
        )

    rebuilt_payload = reconstruct_proposal_payload(
        session,
        proposal=proposal,
        document_id=document_id,
        version=version,
        verified_result=verified_result,
        now=now,
    )

    # Compare canonical fingerprints as well as
    # payload values. This also detects differences
    # such as JSON true versus integer 1.

    rebuilt_fingerprint = calculate_proposal_hash(
        extraction_id=extraction_id,
        document_version_id=version_id,
        source_sha256=actual_hash,
        extraction_result=extraction.result,
        payload=rebuilt_payload,
    )

    if (
        rebuilt_payload != proposal.payload
        or not hmac.compare_digest(
            rebuilt_fingerprint,
            actual_fingerprint,
        )
    ):

        raise ActionIntegrityError(
            "Proposal payload failed reconstruction"
        )

    return ValidatedProposal(
        document_id=document_id,
        document_version_id=version_id,
        proposal=proposal,
        fingerprint=actual_fingerprint,
    )


def authorize_action(
    factory: sessionmaker[Session],
    proposal_id: UUID,
    expected_sha256: str,
    decision: Literal["approved", "rejected"],
    *,
    now: datetime,
) -> AuthorizationResult:

    if decision not in ("approved", "rejected"):

        raise AuthorizationError(
            "Invalid authorization decision"
        )

    if not re.fullmatch(
        r"[0-9a-f]{64}",
        expected_sha256,
    ):

        raise FingerprintMismatchError(
            "Invalid proposal fingerprint format"
        )

    with factory.begin() as session:

        validated = validate_locked_proposal(
            session,
            proposal_id,
            now=now,
            expected_sha256=expected_sha256,
        )

        proposal = validated.proposal
        fingerprint = validated.fingerprint

        existing = session.scalar(
            select(ActionAuthorization)
            .where(
                ActionAuthorization.proposal_id
                == proposal_id
            )
            .with_for_update()
        )

        if proposal.status == "superseded":

            raise AuthorizationConflictError(
                "Superseded proposals cannot be authorized"
            )

        if existing is not None:

            if (
                existing.proposal_sha256 != fingerprint
                or existing.decision != proposal.status
            ):

                raise ActionIntegrityError(
                    "Stored authorization is inconsistent"
                )

            if existing.decision != decision:

                raise AuthorizationConflictError(
                    "Proposal already has a different decision"
                )

            return AuthorizationResult(
                authorization_id=existing.id,
                proposal_id=proposal_id,
                proposal_sha256=fingerprint,
                decision=existing.decision,
                created=False,
            )

        if proposal.status != "pending_approval":

            raise AuthorizationConflictError(
                "Proposal is not awaiting authorization"
            )

        record = ActionAuthorization(
            proposal_id=proposal_id,
            proposal_sha256=fingerprint,
            decision=decision,
        )

        session.add(record)
        proposal.status = decision

        session.flush()

        return AuthorizationResult(
            authorization_id=record.id,
            proposal_id=proposal_id,
            proposal_sha256=fingerprint,
            decision=decision,
            created=True,
        )
