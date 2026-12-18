from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session

from backend.app.database import get_session
from backend.app.schemas.document import IngestionResponse
from backend.app.services.document_service import (
    DocumentNotFoundError,
    InvalidDocumentError,
    add_document_version,
    create_document,
)
from backend.app.services.pdf_service import (
    MAX_PDF_BYTES,
    InvalidPDFError,
    PDFLimitExceededError,
    extract_pdf_text,
)


router = APIRouter(
    prefix="/documents",
    tags=["PDF Documents"],
)

DatabaseSession = Annotated[
    Session,
    Depends(get_session),
]

PDFUpload = Annotated[
    UploadFile,
    File(description="Upload a text-based PDF document"),
]


def extract_uploaded_content(file: UploadFile) -> str:
    try:
        file_bytes = file.file.read(MAX_PDF_BYTES + 1)

        result = extract_pdf_text(file_bytes)

        return result.content

    except PDFLimitExceededError as exc:
        raise HTTPException(
            status_code=413,
            detail=str(exc),
        ) from exc

    except InvalidPDFError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc


@router.post(
    "/pdf",
    response_model=IngestionResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_pdf_document(
    file: PDFUpload,
    session: DatabaseSession,
):
    content = extract_uploaded_content(file)

    source_name = (
        file.filename or "document.pdf"
    ).replace("\\", "/").rsplit("/", 1)[-1]

    try:
        with session.begin():
            result = create_document(
                session,
                source_name,
                content,
            )

    except InvalidDocumentError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    return result


@router.post(
    "/{document_id}/versions/pdf",
    response_model=IngestionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {
            "model": IngestionResponse,
            "description": "PDF text unchanged",
        }
    },
)
def upload_pdf_document_version(
    document_id: UUID,
    file: PDFUpload,
    response: Response,
    session: DatabaseSession,
):
    content = extract_uploaded_content(file)

    try:
        with session.begin():
            result = add_document_version(
                session,
                document_id,
                content,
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
