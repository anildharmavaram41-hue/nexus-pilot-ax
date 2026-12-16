from uuid import UUID

from fastapi import APIRouter, HTTPException

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)

from backend.app.api.actions import (
    CurrentTime,
    read_proposal,
)

from backend.app.database import (
    get_session_factory,
)

from backend.app.schemas.action import (
    ActionProposalResponse,
)

from backend.app.services.action_authorization import (
    FingerprintMismatchError,
    ProposalNotFoundError,
)

from backend.app.services.action_persistence import (
    ActionIntegrityError,
    StaleSourceVersionError,
)

from backend.app.services.action_planning import (
    ActionPlanningError,
)

from backend.app.services.action_refinement import (
    RefinementConflictError,
    RefinementError,
    refine_action_proposal,
)


router = APIRouter(
    tags=["Conversational Refinement"],
)


class RefinementRequest(BaseModel):

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    expected_sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        min_length=64,
        max_length=64,
    )

    message: str = Field(
        min_length=1,
        max_length=400,
    )


class RefinementResponse(BaseModel):

    superseded_proposal_id: UUID

    proposal: ActionProposalResponse


@router.post(
    "/proposals/{proposal_id}/refine",
    response_model=RefinementResponse,
    status_code=201,
)
def refine_proposal(
    proposal_id: UUID,
    body: RefinementRequest,
    now: CurrentTime,
):

    try:

        result = refine_action_proposal(
            factory=get_session_factory(),
            proposal_id=proposal_id,
            expected_sha256=(
                body.expected_sha256
            ),
            message=body.message,
            now=now,
        )

    except ProposalNotFoundError as exc:

        raise HTTPException(
            status_code=404,
            detail="Action proposal not found",
        ) from exc

    except (
        RefinementConflictError,
        FingerprintMismatchError,
        StaleSourceVersionError,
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
        RefinementError,
        ActionPlanningError,
    ) as exc:

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    return RefinementResponse(
        superseded_proposal_id=proposal_id,
        proposal=read_proposal(
            result.proposal_id
        ),
    )

