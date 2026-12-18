from dataclasses import dataclass
from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import PdfReadError


MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 100
MAX_EXTRACTED_CHARACTERS = 1_000_000


class InvalidPDFError(ValueError):
    pass


class PDFLimitExceededError(InvalidPDFError):
    pass


@dataclass(frozen=True)
class PDFExtractionResult:
    content: str
    page_count: int
    pages: tuple[str, ...]


def extract_pdf_text(
    file_bytes: bytes,
) -> PDFExtractionResult:

    if not file_bytes:
        raise InvalidPDFError(
            "PDF file cannot be empty"
        )

    if len(file_bytes) > MAX_PDF_BYTES:
        raise PDFLimitExceededError(
            "PDF exceeds the 10 MB size limit"
        )

    if not file_bytes.startswith(b"%PDF-"):
        raise InvalidPDFError(
            "Invalid PDF file signature"
        )

    try:
        reader = PdfReader(
            BytesIO(file_bytes),
            strict=True,
        )

        if reader.is_encrypted:
            raise InvalidPDFError(
                "Encrypted PDFs are not supported"
            )

        page_count = len(reader.pages)

        if page_count == 0:
            raise InvalidPDFError(
                "PDF contains no pages"
            )

        if page_count > MAX_PDF_PAGES:
            raise PDFLimitExceededError(
                "PDF exceeds the 100-page limit"
            )

        pages = []
        character_count = 0

        for page in reader.pages:
            page_text = (
                page.extract_text() or ""
            ).strip()

            if "\x00" in page_text:
                raise InvalidPDFError(
                    "PDF contains invalid text characters"
                )

            character_count += len(page_text)

            if pages:
                character_count += 3

            if character_count > MAX_EXTRACTED_CHARACTERS:
                raise PDFLimitExceededError(
                    "Extracted PDF text exceeds the limit"
                )

            pages.append(page_text)

        if not any(pages):
            raise InvalidPDFError(
                "No extractable text found. "
                "Scanned PDFs require OCR."
            )

        content = "\n\f\n".join(pages)

        return PDFExtractionResult(
            content=content,
            page_count=page_count,
            pages=tuple(pages),
        )

    except InvalidPDFError:
        raise

    except (PdfReadError, ValueError) as exc:
        raise InvalidPDFError(
            "PDF is corrupted or cannot be read"
        ) from exc
