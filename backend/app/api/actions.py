from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Response,
)
from sqlalchemy import select

from backend.app.database import get_session_factory
from backend.app.models import (
    ActionAuthorization,
    ActionProposal,
    EventExtraction,
)
from backend.app.schemas.action import (
    ActionProposalCreate,
    ActionProposalResponse,
    AuthorizationCreate,
    AuthorizationResponse,
)
from backend.app.services.action_persistence import (
    ActionIntegrityError,
    ExtractionNotFoundError,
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


router = APIRouter(tags=["Actions and Authorization"])


def get_action_time() -> datetime:
    return datetime.now(timezone.utc)


CurrentTime = Annotated[
    datetime,
    Depends(get_action_time),
]


def read_proposal(
    proposal_id: UUID,
) -> ActionProposalResponse:

    with get_session_factory()() as session:

        record = session.get(
            ActionProposal,
            proposal_id,
        )

        if record is None:
            raise HTTPException(
                status_code=404,
                detail="Action proposal not found",
            )

        return ActionProposalResponse.model_validate(
            record
        )


def read_authorization(
    proposal_id: UUID,
) -> AuthorizationResponse:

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

        record = session.scalar(
            select(ActionAuthorization)
            .where(
                ActionAuthorization.proposal_id
                == proposal_id
            )
        )

        if record is None:
            raise HTTPException(
                status_code=404,
                detail="Authorization not found",
            )

        return AuthorizationResponse.model_validate(
            record
        )


@router.post(
    "/extractions/{extraction_id}/proposals",
    response_model=ActionProposalResponse,
    status_code=201,
    responses={
        200: {
            "description": "Existing identical proposal",
        },
    },
)
def create_action_proposal(
    extraction_id: UUID,
    body: ActionProposalCreate,
    response: Response,
    now: CurrentTime,
):

    try:
        result = persist_action_proposal(
            factory=get_session_factory(),
            extraction_id=extraction_id,
            now=now,
            duration_minutes=body.duration_minutes,
        )

    except ExtractionNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Extraction not found",
        ) from exc

    except StaleSourceVersionError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except ActionIntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="Action integrity check failed",
        ) from exc

    except ActionPlanningError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    response.status_code = (
        201 if result.created else 200
    )

    return read_proposal(
        result.proposal_id
    )


@router.get(
    "/extractions/{extraction_id}/proposals",
    response_model=list[ActionProposalResponse],
)
def retrieve_extraction_proposals(
    extraction_id: UUID,
):

    with get_session_factory()() as session:

        extraction = session.get(
            EventExtraction,
            extraction_id,
        )

        if extraction is None:
            raise HTTPException(
                status_code=404,
                detail="Extraction not found",
            )

        records = session.scalars(
            select(ActionProposal)
            .where(
                ActionProposal.extraction_id
                == extraction_id
            )
            .order_by(
                ActionProposal.created_at,
                ActionProposal.id,
            )
        ).all()

        return [
            ActionProposalResponse.model_validate(record)
            for record in records
        ]


@router.get(
    "/proposals/{proposal_id}",
    response_model=ActionProposalResponse,
)
def retrieve_action_proposal(
    proposal_id: UUID,
):

    return read_proposal(proposal_id)


@router.post(
    "/proposals/{proposal_id}/authorization",
    response_model=AuthorizationResponse,
    status_code=201,
    responses={
        200: {
            "description": "Existing identical authorization",
        },
    },
)
def create_action_authorization(
    proposal_id: UUID,
    body: AuthorizationCreate,
    response: Response,
    now: CurrentTime,
):

    try:
        result = authorize_action(
            factory=get_session_factory(),
            proposal_id=proposal_id,
            expected_sha256=body.expected_sha256,
            decision=body.decision,
            now=now,
        )

    except ProposalNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Action proposal not found",
        ) from exc

    except (
        StaleSourceVersionError,
        FingerprintMismatchError,
        AuthorizationConflictError,
    ) as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except ActionIntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="Action integrity check failed",
        ) from exc

    except (
        AuthorizationError,
        ActionPlanningError,
    ) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    response.status_code = (
        201 if result.created else 200
    )

    return read_authorization(
        proposal_id
    )


@router.get(
    "/proposals/{proposal_id}/authorization",
    response_model=AuthorizationResponse,
)
def retrieve_action_authorization(
    proposal_id: UUID,
):

    return read_authorization(
        proposal_id
    )
