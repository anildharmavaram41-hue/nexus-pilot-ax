import os
import sqlite3

from contextlib import contextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Response,
)
from sqlalchemy import select

from backend.app.api.actions import (
    CurrentTime,
    read_proposal,
)
from backend.app.database import get_session_factory
from backend.app.models import (
    ActionExecution,
    ActionProposal,
)
from backend.app.providers.calendar_provider import (
    CalendarProviderError,
    SimulatedCalendarProvider,
)
from backend.app.schemas.action import (
    ActionProposalCreate,
    ActionProposalResponse,
)
from backend.app.schemas.execution import (
    ExecutionResponse,
    ExecutionOperationResponse,
)
from backend.app.services.action_authorization import (
    AuthorizationError,
    ProposalNotFoundError,
)
from backend.app.services.action_execution import (
    ExecutionError,
    enqueue_execution,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    ExtractionNotFoundError,
    StaleSourceVersionError,
)
from backend.app.services.action_planning import (
    ActionPlanningError,
)
from backend.app.services.action_update import (
    UpdateProposalError,
    persist_update_proposal,
)
from backend.app.services.update_execution import (
    enqueue_update_execution,
)
from backend.app.services.execution_worker import (
    CREATE_ACTION,
    UPDATE_ACTION,
    Clock,
    ExecutionNotFoundError,
    dispatch_execution,
    dispatch_update_execution,
    utc_now,
)
from backend.app.services.execution_reconciliation import (
    reconcile_execution,
    reconcile_update_execution,
)
from backend.app.services.execution_retry import (
    retry_execution,
    retry_update_execution,
)


router = APIRouter(
    tags=["Executions and Recovery"]
)


def get_calendar_provider() -> SimulatedCalendarProvider:

    configured_path = os.getenv(
        "NEXUSPILOT_CALENDAR_DB"
    )

    if not configured_path:

        raise HTTPException(
            status_code=503,
            detail=(
                "Calendar simulator is not configured"
            ),
        )

    path = Path(
        configured_path
    ).expanduser()

    if not path.is_absolute():

        raise HTTPException(
            status_code=503,
            detail=(
                "Calendar database requires "
                "an absolute path"
            ),
        )

    try:

        return SimulatedCalendarProvider(
            path
        )

    except (
        OSError,
        sqlite3.Error,
    ) as exc:

        raise HTTPException(
            status_code=503,
            detail="Calendar simulator unavailable",
        ) from exc


def get_execution_clock() -> Clock:

    # Return a callable, not a frozen timestamp.
    # Worker leases must use the current time
    # throughout the operation.

    return utc_now


Provider = Annotated[
    SimulatedCalendarProvider,
    Depends(get_calendar_provider),
]

ExecutionClock = Annotated[
    Clock,
    Depends(get_execution_clock),
]


@contextmanager
def translate_service_errors():

    try:

        yield

    except (
        ProposalNotFoundError,
        ExtractionNotFoundError,
        ExecutionNotFoundError,
    ) as exc:

        raise HTTPException(
            status_code=404,
            detail=str(exc),
        ) from exc

    except ActionIntegrityError as exc:

        raise HTTPException(
            status_code=409,
            detail="Action integrity check failed",
        ) from exc

    except (
        StaleSourceVersionError,
        UpdateProposalError,
        ExecutionError,
        AuthorizationError,
    ) as exc:

        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except ActionPlanningError as exc:

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    except (
        CalendarProviderError,
        sqlite3.Error,
        OSError,
    ) as exc:

        raise HTTPException(
            status_code=503,
            detail="Calendar simulator unavailable",
        ) from exc


def get_action_type(
    proposal: ActionProposal,
) -> str:

    action_type = proposal.payload.get(
        "action_type"
    )

    if action_type not in (
        CREATE_ACTION,
        UPDATE_ACTION,
    ):

        raise HTTPException(
            status_code=409,
            detail="Unsupported action type",
        )

    return action_type


def read_proposal_action(
    proposal_id: UUID,
) -> str:

    with get_session_factory()() as session:

        proposal = session.get(
            ActionProposal,
            proposal_id,
        )

        if proposal is None:

            raise HTTPException(
                status_code=404,
                detail="Action proposal not found",
            )

        return get_action_type(
            proposal
        )


def read_execution_action(
    execution_id: UUID,
) -> str:

    with get_session_factory()() as session:

        proposal = session.scalar(
            select(ActionProposal)
            .join(
                ActionExecution,
                ActionExecution.proposal_id
                == ActionProposal.id,
            )
            .where(
                ActionExecution.id == execution_id
            )
        )

        if proposal is None:

            raise HTTPException(
                status_code=404,
                detail="Execution not found",
            )

        return get_action_type(
            proposal
        )


def serialize_execution(
    record: ActionExecution,
    proposal: ActionProposal,
) -> ExecutionResponse:

    return ExecutionResponse(
        id=record.id,
        proposal_id=record.proposal_id,
        authorization_id=record.authorization_id,
        document_version_id=(
            record.document_version_id
        ),
        proposal_sha256=record.proposal_sha256,
        calendar_event_key=(
            record.calendar_event_key
        ),
        action_type=get_action_type(proposal),
        status=record.status,
        attempt_count=record.attempt_count,
        external_event_id=record.external_event_id,
        last_error_code=record.last_error_code,
        lease_expires_at=record.lease_expires_at,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def read_execution(
    execution_id: UUID,
) -> ExecutionResponse:

    with get_session_factory()() as session:

        binding = session.execute(
            select(
                ActionExecution,
                ActionProposal,
            )
            .join(
                ActionProposal,
                ActionExecution.proposal_id
                == ActionProposal.id,
            )
            .where(
                ActionExecution.id == execution_id
            )
        ).one_or_none()

        if binding is None:

            raise HTTPException(
                status_code=404,
                detail="Execution not found",
            )

        record, proposal = binding

        return serialize_execution(
            record,
            proposal,
        )


@router.post(
    "/extractions/{extraction_id}/update-proposals",
    response_model=ActionProposalResponse,
    status_code=201,
    responses={
        200: {"description": "Existing update proposal"},
        404: {"description": "Extraction not found"},
        409: {"description": "Update conflict"},
        503: {"description": "Calendar unavailable"},
    },
)
def create_update_proposal(
    extraction_id: UUID,
    body: ActionProposalCreate,
    response: Response,
    now: CurrentTime,
    provider: Provider,
):

    with translate_service_errors():

        result = persist_update_proposal(
            factory=get_session_factory(),
            extraction_id=extraction_id,
            provider=provider,
            now=now,
            duration_minutes=body.duration_minutes,
        )

    response.status_code = (
        201 if result.created else 200
    )

    return read_proposal(
        result.proposal_id
    )


@router.post(
    "/proposals/{proposal_id}/executions",
    response_model=ExecutionResponse,
    status_code=201,
    responses={
        200: {"description": "Existing execution"},
        404: {"description": "Proposal not found"},
        409: {"description": "Execution conflict"},
        422: {"description": "Invalid action"},
    },
)
def create_execution(
    proposal_id: UUID,
    response: Response,
    now: CurrentTime,
):

    action_type = read_proposal_action(
        proposal_id
    )

    enqueue = (
        enqueue_update_execution
        if action_type == UPDATE_ACTION
        else enqueue_execution
    )

    with translate_service_errors():

        result = enqueue(
            factory=get_session_factory(),
            proposal_id=proposal_id,
            now=now,
        )

    response.status_code = (
        201 if result.created else 200
    )

    return read_execution(
        result.execution_id
    )


@router.get(
    "/proposals/{proposal_id}/executions",
    response_model=list[ExecutionResponse],
)
def retrieve_proposal_executions(
    proposal_id: UUID,
):

    with get_session_factory()() as session:

        proposal = session.get(
            ActionProposal,
            proposal_id,
        )

        if proposal is None:

            raise HTTPException(
                status_code=404,
                detail="Action proposal not found",
            )

        records = session.scalars(
            select(ActionExecution)
            .where(
                ActionExecution.proposal_id
                == proposal_id
            )
            .order_by(
                ActionExecution.created_at,
                ActionExecution.id,
            )
        ).all()

        return [
            serialize_execution(record, proposal)
            for record in records
        ]


@router.get(
    "/executions/{execution_id}",
    response_model=ExecutionResponse,
)
def retrieve_execution(
    execution_id: UUID,
):

    return read_execution(
        execution_id
    )


@router.post(
    "/executions/{execution_id}/dispatch",
    response_model=ExecutionOperationResponse,
)
def execute_approved_action(
    execution_id: UUID,
    provider: Provider,
    clock: ExecutionClock,
):

    action_type = read_execution_action(
        execution_id
    )

    dispatch = (
        dispatch_update_execution
        if action_type == UPDATE_ACTION
        else dispatch_execution
    )

    with translate_service_errors():

        result = dispatch(
            factory=get_session_factory(),
            execution_id=execution_id,
            provider=provider,
            clock=clock,
        )

    return ExecutionOperationResponse(
        execution_id=result.execution_id,
        status=result.status,
        dispatch_attempted=result.attempted,
        outcome_recorded=result.outcome_recorded,
    )


@router.post(
    "/executions/{execution_id}/reconcile",
    response_model=ExecutionOperationResponse,
)
def reconcile_action(
    execution_id: UUID,
    provider: Provider,
    clock: ExecutionClock,
):

    action_type = read_execution_action(
        execution_id
    )

    reconcile = (
        reconcile_update_execution
        if action_type == UPDATE_ACTION
        else reconcile_execution
    )

    with translate_service_errors():

        result = reconcile(
            factory=get_session_factory(),
            execution_id=execution_id,
            provider=provider,
            clock=clock,
        )

    return ExecutionOperationResponse(
        execution_id=result.execution_id,
        status=result.status,
        lookup_attempted=result.lookup_attempted,
        outcome_recorded=result.outcome_recorded,
    )


@router.post(
    "/executions/{execution_id}/retry",
    response_model=ExecutionOperationResponse,
)
def retry_action(
    execution_id: UUID,
    provider: Provider,
    clock: ExecutionClock,
):

    action_type = read_execution_action(
        execution_id
    )

    retry = (
        retry_update_execution
        if action_type == UPDATE_ACTION
        else retry_execution
    )

    with translate_service_errors():

        result = retry(
            factory=get_session_factory(),
            execution_id=execution_id,
            provider=provider,
            clock=clock,
        )

    return ExecutionOperationResponse(
        execution_id=result.execution_id,
        status=result.status,
        lookup_attempted=result.lookup_attempted,
        dispatch_attempted=result.dispatch_attempted,
        outcome_recorded=result.outcome_recorded,
    )
