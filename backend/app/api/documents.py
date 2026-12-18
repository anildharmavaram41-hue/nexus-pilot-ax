from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Response,
    status,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.database import get_session
from backend.app.models import Document, DocumentVersion
from backend.app.schemas.document import (
    DocumentCreate,
    DocumentResponse,
    DocumentVersionCreate,
    DocumentVersionDetail,
    DocumentVersionResponse,
    IngestionResponse,
)
from backend.app.services.document_service import (
    DocumentNotFoundError,
    InvalidDocumentError,
    add_document_version,
    calculate_content_hash,
    create_document,
)


router = APIRouter(
    prefix="/documents",
    tags=["Documents"],
)

DatabaseSession = Annotated[
    Session,
    Depends(get_session),
]


def require_document(
    session: Session,
    document_id: UUID,
) -> Document:
    document = session.get(
        Document,
        document_id,
    )

    if document is None:
        raise HTTPException(
            status_code=404,
            detail="Document not found",
        )

    return document


@router.post(
    "",
    response_model=IngestionResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_document(
    payload: DocumentCreate,
    session: DatabaseSession,
):
    try:
        with session.begin():
            result = create_document(
                session,
                payload.source_name,
                payload.content,
            )

    except InvalidDocumentError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    return result


@router.post(
    "/{document_id}/versions",
    response_model=IngestionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {
            "model": IngestionResponse,
            "description": "Content unchanged",
        }
    },
)
def submit_document_version(
    document_id: UUID,
    payload: DocumentVersionCreate,
    response: Response,
    session: DatabaseSession,
):
    try:
        with session.begin():
            result = add_document_version(
                session,
                document_id,
                payload.content,
            )

    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Document not found",
        ) from exc

    except InvalidDocumentError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    if result.status == "unchanged":
        response.status_code = status.HTTP_200_OK

    return result


@router.get(
    "/{document_id}",
    response_model=DocumentResponse,
)
def retrieve_document(
    document_id: UUID,
    session: DatabaseSession,
):
    return require_document(
        session,
        document_id,
    )


@router.get(
    "/{document_id}/versions",
    response_model=list[DocumentVersionResponse],
)
def retrieve_document_versions(
    document_id: UUID,
    session: DatabaseSession,
):
    require_document(
        session,
        document_id,
    )

    versions = session.scalars(
        select(DocumentVersion)
        .where(
            DocumentVersion.document_id == document_id
        )
        .order_by(DocumentVersion.version_number)
    ).all()

    return versions


@router.get(
    "/{document_id}/versions/latest",
    response_model=DocumentVersionDetail,
)
def retrieve_latest_document_version(
    document_id: UUID,
    session: DatabaseSession,
):
    require_document(
        session,
        document_id,
    )

    version = session.scalars(
        select(DocumentVersion)
        .where(
            DocumentVersion.document_id == document_id
        )
        .order_by(
            DocumentVersion.version_number.desc()
        )
        .limit(1)
    ).first()

    if version is None:
        raise HTTPException(
            status_code=404,
            detail="Document version not found",
        )

    return version


@router.get(
    "/{document_id}/versions/{version_id}",
    response_model=DocumentVersionDetail,
)
def retrieve_document_version(
    document_id: UUID,
    version_id: UUID,
    session: DatabaseSession,
):
    version = session.get(
        DocumentVersion,
        version_id,
    )

    if (
        version is None
        or version.document_id != document_id
    ):
        raise HTTPException(
            status_code=404,
            detail="Document version not found",
        )

    if (
        calculate_content_hash(version.content)
        != version.content_sha256
    ):
        raise HTTPException(
            status_code=409,
            detail="Stored source integrity check failed",
        )

    return version
