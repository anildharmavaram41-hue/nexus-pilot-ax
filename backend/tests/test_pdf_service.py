from io import BytesIO

import pytest
from pypdf import PdfWriter
from pypdf.generic import (
    ContentStream,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)

from backend.app.services.pdf_service import (
    InvalidPDFError,
    PDFLimitExceededError,
    extract_pdf_text,
)


def build_pdf(
    page_texts,
    encrypted=False,
):
    writer = PdfWriter()

    for page_text in page_texts:
        page = writer.add_blank_page(
            width=612,
            height=792,
        )

        if page_text:
            page[NameObject("/Resources")] = (
                DictionaryObject({
                    NameObject("/Font"): DictionaryObject({
                        NameObject("/F1"): DictionaryObject({
                            NameObject("/Type"): NameObject("/Font"),
                            NameObject("/Subtype"): NameObject("/Type1"),
                            NameObject("/BaseFont"): NameObject("/Helvetica"),
                        })
                    })
                })
            )

            stream = DecodedStreamObject()

            stream.set_data(
                (
                    "BT /F1 12 Tf 72 720 Td "
                    f"({page_text}) Tj ET"
                ).encode("ascii")
            )

            page.replace_contents(
                ContentStream(stream, writer)
            )

    if encrypted:
        writer.encrypt(
            "test-password",
            algorithm="RC4-128",
        )

    output = BytesIO()
    writer.write(output)

    return output.getvalue()


def test_extract_valid_pdf():
    pdf_bytes = build_pdf([
        "Interview on December 20",
    ])

    result = extract_pdf_text(pdf_bytes)

    assert result.page_count == 1
    assert "Interview on December 20" in result.content


def test_extract_multiple_pages():
    pdf_bytes = build_pdf([
        "Interview invitation",
        "Bring identification",
    ])

    result = extract_pdf_text(pdf_bytes)

    assert result.page_count == 2
    assert len(result.pages) == 2
    assert "Interview invitation" in result.pages[0]
    assert "Bring identification" in result.pages[1]
    assert "\f" in result.content


def test_empty_pdf_rejected():
    with pytest.raises(
        InvalidPDFError,
        match="cannot be empty",
    ):
        extract_pdf_text(b"")


def test_non_pdf_file_rejected():
    with pytest.raises(
        InvalidPDFError,
        match="Invalid PDF file signature",
    ):
        extract_pdf_text(b"Not a PDF file")


def test_corrupted_pdf_rejected():
    with pytest.raises(
        InvalidPDFError,
    ):
        extract_pdf_text(
            b"%PDF-1.7\nCorrupted file"
        )


def test_encrypted_pdf_rejected():
    pdf_bytes = build_pdf(
        ["Private document"],
        encrypted=True,
    )

    with pytest.raises(
        InvalidPDFError,
        match="Encrypted PDFs",
    ):
        extract_pdf_text(pdf_bytes)


def test_blank_pdf_rejected():
    pdf_bytes = build_pdf([""])

    with pytest.raises(
        InvalidPDFError,
        match="No extractable text",
    ):
        extract_pdf_text(pdf_bytes)


def test_file_size_limit(monkeypatch):
    pdf_bytes = build_pdf([
        "Interview invitation",
    ])

    monkeypatch.setattr(
        "backend.app.services.pdf_service.MAX_PDF_BYTES",
        10,
    )

    with pytest.raises(
        PDFLimitExceededError,
        match="size limit",
    ):
        extract_pdf_text(pdf_bytes)


def test_page_count_limit(monkeypatch):
    pdf_bytes = build_pdf([
        "Page one",
        "Page two",
    ])

    monkeypatch.setattr(
        "backend.app.services.pdf_service.MAX_PDF_PAGES",
        1,
    )

    with pytest.raises(
        PDFLimitExceededError,
        match="page limit",
    ):
        extract_pdf_text(pdf_bytes)


def test_extracted_text_limit(monkeypatch):
    pdf_bytes = build_pdf([
        "Interview invitation",
    ])

    monkeypatch.setattr(
        "backend.app.services.pdf_service.MAX_EXTRACTED_CHARACTERS",
        5,
    )

    with pytest.raises(
        PDFLimitExceededError,
        match="text exceeds",
    ):
        extract_pdf_text(pdf_bytes)
