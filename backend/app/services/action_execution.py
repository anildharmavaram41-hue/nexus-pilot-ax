import hmac
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models import (
    ActionAuthorization,
    ActionExecution,
    DocumentVersion,
)
from backend.app.services.action_authorization import (
    ValidatedProposal,
    validate_locked_proposal,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
)


class ExecutionError(ValueError):
    pass


class ExecutionAuthorizationError(ExecutionError):
    pass


class ExecutionConflictError(ExecutionError):
    pass


@dataclass(frozen=True)
class ExecutionQueueResult:
    execution_id: UUID
    proposal_id: UUID
    status: str
    created: bool


def require_approved_authorization(
    session: Session,
    validated: ValidatedProposal,
) -> ActionAuthorization:

    proposal = validated.proposal

    if proposal.status != "approved":
        raise ExecutionAuthorizationError(
            "Action proposal is not approved"
        )

    authorization = session.scalar(
        select(ActionAuthorization)
        .where(
            ActionAuthorization.proposal_id
            == proposal.id
        )
        .with_for_update()
    )

    if authorization is None:
        raise ExecutionAuthorizationError(
            "Human authorization record is missing"
        )

    if authorization.decision != "approved":
        raise ExecutionAuthorizationError(
            "Human authorization is not approved"
        )

    if not hmac.compare_digest(
        authorization.proposal_sha256,
        validated.fingerprint,
    ):
        raise ActionIntegrityError(
            "Authorization fingerprint is inconsistent"
        )

    return authorization


def enqueue_execution(
    factory: sessionmaker[Session],
    proposal_id: UUID,
    *,
    now: datetime,
) -> ExecutionQueueResult:

    with factory.begin() as session:

        validated = validate_locked_proposal(
            session,
            proposal_id,
            now=now,
        )

        authorization = require_approved_authorization(
            session,
            validated,
        )

        # Check for an execution already associated
        # with this exact document version.
        existing = session.scalar(
            select(ActionExecution)
            .where(
                ActionExecution.document_version_id
                == validated.document_version_id
            )
            .with_for_update()
        )

        if existing is not None:

            if existing.proposal_id != proposal_id:
                raise ExecutionConflictError(
                    "Another proposal already has an "
                    "execution for this document version"
                )

            if (
                existing.authorization_id
                != authorization.id
                or existing.proposal_sha256
                != validated.fingerprint
                or existing.calendar_event_key
                != validated.document_id
            ):
                raise ActionIntegrityError(
                    "Stored execution binding is inconsistent"
                )

            # Never reset the existing execution state
            # merely because the request was repeated.
            return ExecutionQueueResult(
                execution_id=existing.id,
                proposal_id=proposal_id,
                status=existing.status,
                created=False,
            )

        # Conservatively prevent a second create operation
        # for a document with previous execution history.
        # Explicit calendar update planning will be added
        # in a subsequent implementation.
        previous_execution_id = session.scalar(
            select(ActionExecution.id)
            .join(
                DocumentVersion,
                ActionExecution.document_version_id
                == DocumentVersion.id,
            )
            .where(
                DocumentVersion.document_id
                == validated.document_id
            )
            .limit(1)
        )

        if previous_execution_id is not None:
            raise ExecutionConflictError(
                "Previous execution exists for this document; "
                "reconciliation or update planning is required"
            )

        record = ActionExecution(
            proposal_id=proposal_id,
            authorization_id=authorization.id,
            document_version_id=(
                validated.document_version_id
            ),
            proposal_sha256=validated.fingerprint,
            calendar_event_key=validated.document_id,
            status="queued",
            attempt_count=0,
        )

        session.add(record)
        session.flush()

        return ExecutionQueueResult(
            execution_id=record.id,
            proposal_id=proposal_id,
            status=record.status,
            created=True,
        )
