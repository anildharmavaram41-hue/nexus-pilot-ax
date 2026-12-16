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

from backend.app.models import (
    DocumentVersion,
    URLSourceSnapshot,
)

from backend.app.schemas.document import (
    IngestionResponse,
)

from backend.app.schemas.url_source import (
    URLDocumentCreate,
    URLSourceResponse,
)

from backend.app.services.document_service import (
    DocumentNotFoundError,
    InvalidDocumentError,
)

from backend.app.services.url_content import (
    URLContentError,
    URLContentLimitError,
    URLContentResult,
    extract_url_content,
)

from backend.app.services.url_fetch import (
    DownloadLimitError,
    RemoteFetchError,
    UnsafeURLError,
    UnsupportedContentError,
    URLFetchError,
    fetch_url,
    normalize_url,
)

from backend.app.services.url_persistence import (
    URLSourceConflictError,
    create_url_document,
    refresh_url_document,
)


router = APIRouter(
    tags=["URL Documents"],
)

DatabaseSession = Annotated[
    Session,
    Depends(get_session),
]


def retrieve_source(
    url: str,
) -> URLContentResult:

    try:

        normalized = normalize_url(url)

        fetched = fetch_url(
            normalized.url
        )

        return extract_url_content(
            fetched
        )

    except UnsafeURLError as exc:

        raise HTTPException(
            status_code=422,
            detail="URL is invalid or unsafe",
        ) from exc

    except (
        DownloadLimitError,
        URLContentLimitError,
    ) as exc:

        raise HTTPException(
            status_code=413,
            detail=str(exc),
        ) from exc

    except UnsupportedContentError as exc:

        raise HTTPException(
            status_code=415,
            detail=str(exc),
        ) from exc

    except URLContentError as exc:

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    except (
        RemoteFetchError,
        URLFetchError,
    ) as exc:

        raise HTTPException(
            status_code=502,
            detail="Unable to retrieve remote source",
        ) from exc


@router.post(
    "/documents/url",
    response_model=IngestionResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_url_document(
    payload: URLDocumentCreate,
    session: DatabaseSession,
):

    # Network retrieval takes place before starting
    # a database transaction.

    source = retrieve_source(
        payload.url
    )

    try:

        with session.begin():

            result = create_url_document(
                session,
                source,
            )

    except InvalidDocumentError as exc:

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    return result


def read_refresh_context(
    session: Session,
    document_id: UUID,
) -> tuple[UUID, str]:

    # Capture the latest version and its original URL
    # in a single query, then release the transaction.

    with session.begin():

        record = session.execute(
            select(
                DocumentVersion.id,
                URLSourceSnapshot.requested_url,
            )
            .outerjoin(
                URLSourceSnapshot,
                URLSourceSnapshot.document_version_id
                == DocumentVersion.id,
            )
            .where(
                DocumentVersion.document_id
                == document_id
            )
            .order_by(
                DocumentVersion.version_number.desc()
            )
            .limit(1)
        ).first()

        if record is None:

            raise HTTPException(
                status_code=404,
                detail="Document not found",
            )

        version_id, requested_url = record

        if requested_url is None:

            raise HTTPException(
                status_code=409,
                detail=(
                    "Document is not backed "
                    "by a URL source"
                ),
            )

    return version_id, requested_url


@router.post(
    "/documents/{document_id}/refresh",
    response_model=IngestionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {
            "model": IngestionResponse,
            "description": "Source unchanged",
        }
    },
)
def refresh_source_document(
    document_id: UUID,
    response: Response,
    session: DatabaseSession,
):

    expected_version_id, requested_url = (
        read_refresh_context(
            session,
            document_id,
        )
    )

    # No database transaction or document lock is
    # held while contacting the remote website.

    source = retrieve_source(
        requested_url
    )

    try:

        with session.begin():

            result = refresh_url_document(
                session,
                document_id,
                source,
                expected_version_id=(
                    expected_version_id
                ),
            )

    except DocumentNotFoundError as exc:

        raise HTTPException(
            status_code=404,
            detail="Document not found",
        ) from exc

    except URLSourceConflictError as exc:

        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except InvalidDocumentError as exc:

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    if result.status == "unchanged":

        response.status_code = (
            status.HTTP_200_OK
        )

    return result


@router.get(
    "/document-versions/{version_id}/source",
    response_model=URLSourceResponse,
)
def retrieve_url_source(
    version_id: UUID,
    session: DatabaseSession,
):

    snapshot = session.get(
        URLSourceSnapshot,
        version_id,
    )

    if snapshot is None:

        raise HTTPException(
            status_code=404,
            detail="URL source snapshot not found",
        )

    return snapshot
