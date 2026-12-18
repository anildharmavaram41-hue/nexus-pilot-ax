from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models import ActionExecution

from backend.app.services.action_authorization import (
    validate_locked_proposal,
)
from backend.app.services.action_execution import (
    ExecutionConflictError,
    ExecutionQueueResult,
    require_approved_authorization,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
)


def enqueue_update_execution(
    factory: sessionmaker[Session],
    proposal_id: UUID,
    *,
    now: datetime,
) -> ExecutionQueueResult:

    with factory.begin() as session:

        # Independently reconstruct and validate
        # the current update proposal.
        #
        # The shared validator also verifies
        # the previous successful execution.

        validated = validate_locked_proposal(
            session,
            proposal_id,
            now=now,
        )

        proposal = validated.proposal

        # Creation and modification remain
        # explicitly separate execution pathways.

        if proposal.payload.get("action_type") != (
            "update_calendar_event"
        ):

            raise ExecutionConflictError(
                "Update execution requires an "
                "explicit calendar update proposal"
            )

        # Require fresh authorization bound
        # to this exact update fingerprint.

        authorization = require_approved_authorization(
            session,
            validated,
        )

        # A document version may have only one
        # durable execution record.
        #
        # The shared validator already holds
        # the parent document lock.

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
                    "Stored update execution "
                    "binding is inconsistent"
                )

            # Preserve the existing execution state.
            # Repeated requests must never reset
            # an existing operation to queued.

            return ExecutionQueueResult(
                execution_id=existing.id,
                proposal_id=proposal_id,
                status=existing.status,
                created=False,
            )

        # The new execution receives its own
        # independent operation ID.
        #
        # The logical calendar event key remains
        # the original document identity.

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
