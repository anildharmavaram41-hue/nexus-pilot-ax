import codecs

import pytest

from backend.app.services import (
    url_content as extractor,
)

from backend.app.services.pdf_service import (
    PDFExtractionResult,
    PDFLimitExceededError,
)

from backend.app.services.url_fetch import (
    FetchedURL,
)


def make_source(
    body,
    content_type="text/html",
):

    return FetchedURL(
        requested_url=(
            "https://example.com/notice"
        ),
        final_url=(
            "https://example.com/current-notice"
        ),
        content_type=content_type,
        body=body,
    )


def test_html_block_structure():

    source = make_source(
        b"<h1>Interview</h1>"
        b"<p>December 24, 2026</p>"
        b"<p>3:00 PM Asia/Kolkata</p>"
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.content == (
        "Interview\n"
        "December 24, 2026\n"
        "3:00 PM Asia/Kolkata"
    )


def test_inline_text_preserved():

    source = make_source(
        b"<p>Technical <strong>interview</strong>"
        b" at <span>3:00 PM</span>.</p>"
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.content == (
        "Technical interview at 3:00 PM."
    )


def test_non_content_tags_removed():

    source = make_source(
        b"<html>"
        b"<head><title>Metadata</title></head>"
        b"<body>"
        b"<style>hidden style</style>"
        b"<script>irrelevant script</script>"
        b"<noscript>fallback content</noscript>"
        b"<p>Interview notice</p>"
        b"</body></html>"
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.content == (
        "Interview notice"
    )


def test_nested_ignored_elements():

    source = make_source(
        b"<template>"
        b"<div>hidden content</div>"
        b"<template>nested content</template>"
        b"</template>"
        b"<p>Admission deadline</p>"
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.content == (
        "Admission deadline"
    )


def test_comments_and_html_entities():

    source = make_source(
        b"<!-- hidden comment -->"
        b"<p>Research &amp; Development"
        b"&nbsp;Meeting</p>"
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.content == (
        "Research & Development Meeting"
    )


def test_self_closing_elements():

    source = make_source(
        b"<p>Interview<br/>"
        b"December 24</p>"
        b"<svg/>"
        b"<p>3:00 PM</p>"
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.content == (
        "Interview\nDecember 24\n3:00 PM"
    )


def test_xhtml_supported():

    source = make_source(
        b"<html><body>"
        b"<p>Client meeting</p>"
        b"</body></html>",
        "application/xhtml+xml",
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.media_type == (
        "application/xhtml+xml"
    )

    assert result.content == (
        "Client meeting"
    )


def test_plain_text_preserves_lines():

    source = make_source(
        b"Interview\r\nDecember 24\r\n3:00 PM",
        "text/plain",
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.content == (
        "Interview\nDecember 24\n3:00 PM"
    )


def test_source_provenance_preserved():

    source = make_source(
        b"Interview notice",
        "text/plain; charset=utf-8",
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.requested_url == (
        source.requested_url
    )

    assert result.final_url == (
        source.final_url
    )

    assert result.media_type == (
        "text/plain"
    )

    assert result.page_count is None


def test_utf8_byte_order_mark():

    source = make_source(
        codecs.BOM_UTF8 + b"Interview",
        "text/plain",
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.content == "Interview"


def test_windows_1252_decoding():

    source = make_source(
        b"Client\x92s meeting",
        "text/plain; charset=windows-1252",
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.content == (
        "Client\u2019s meeting"
    )


def test_latin1_decoding():

    source = make_source(
        b"R\xe9union",
        "text/plain; charset=iso-8859-1",
    )

    result = extractor.extract_url_content(
        source
    )

    assert result.content == (
        "R\u00e9union"
    )


def test_unknown_encoding_rejected():

    source = make_source(
        b"Interview",
        "text/plain; charset=unknown-encoding",
    )

    with pytest.raises(
        extractor.URLContentError,
        match="Unknown",
    ):

        extractor.extract_url_content(
            source
        )


def test_unsupported_encoding_rejected():

    source = make_source(
        b"Interview",
        "text/plain; charset=utf-7",
    )

    with pytest.raises(
        extractor.URLContentError,
        match="not supported",
    ):

        extractor.extract_url_content(
            source
        )


def test_invalid_utf8_rejected():

    source = make_source(
        b"\xff\xfe\xfd",
        "text/plain; charset=utf-8",
    )

    with pytest.raises(
        extractor.URLContentError,
        match="could not be decoded",
    ):

        extractor.extract_url_content(
            source
        )


def test_null_characters_rejected():

    source = make_source(
        b"Interview\x00notice",
        "text/plain",
    )

    with pytest.raises(
        extractor.URLContentError,
        match="invalid text characters",
    ):

        extractor.extract_url_content(
            source
        )


def test_unsupported_media_type():

    source = make_source(
        b"binary data",
        "application/octet-stream",
    )

    with pytest.raises(
        extractor.URLContentError,
        match="Unsupported remote content type",
    ):

        extractor.extract_url_content(
            source
        )


def test_empty_body_rejected():

    source = make_source(b"")

    with pytest.raises(
        extractor.URLContentError,
        match="cannot be empty",
    ):

        extractor.extract_url_content(
            source
        )


def test_no_readable_html_rejected():

    source = make_source(
        b"<html>"
        b"<script>ignored content</script>"
        b"<p> </p>"
        b"</html>"
    )

    with pytest.raises(
        extractor.URLContentError,
        match="No readable text",
    ):

        extractor.extract_url_content(
            source
        )


def test_extracted_character_limit(
    monkeypatch,
):

    monkeypatch.setattr(
        extractor,
        "MAX_EXTRACTED_CHARACTERS",
        5,
    )

    source = make_source(
        b"<p>123456</p>"
    )

    with pytest.raises(
        extractor.URLContentLimitError,
        match="character limit",
    ):

        extractor.extract_url_content(
            source
        )


def test_download_size_limit(
    monkeypatch,
):

    monkeypatch.setattr(
        extractor,
        "MAX_DOWNLOAD_BYTES",
        5,
    )

    source = make_source(
        b"123456",
        "text/plain",
    )

    with pytest.raises(
        extractor.URLContentLimitError,
        match="download limit",
    ):

        extractor.extract_url_content(
            source
        )


def test_remote_pdf_uses_existing_engine(
    monkeypatch,
):

    observed = []

    def fake_pdf_extraction(body):

        observed.append(body)

        return PDFExtractionResult(
            content="Interview notice",
            page_count=1,
            pages=("Interview notice",),
        )

    monkeypatch.setattr(
        extractor,
        "extract_pdf_text",
        fake_pdf_extraction,
    )

    source = make_source(
        b"%PDF-simulated-content",
        "application/pdf",
    )

    result = extractor.extract_url_content(
        source
    )

    assert observed == [source.body]

    assert result.content == (
        "Interview notice"
    )

    assert result.page_count == 1

    assert result.media_type == (
        "application/pdf"
    )

    assert result.final_url == (
        source.final_url
    )


def test_invalid_remote_pdf_rejected():

    source = make_source(
        b"Not a PDF",
        "application/pdf",
    )

    with pytest.raises(
        extractor.URLContentError,
        match="Invalid PDF",
    ):

        extractor.extract_url_content(
            source
        )


def test_remote_pdf_limit_translated(
    monkeypatch,
):

    def fail(body):

        raise PDFLimitExceededError(
            "PDF exceeds the page limit"
        )

    monkeypatch.setattr(
        extractor,
        "extract_pdf_text",
        fail,
    )

    source = make_source(
        b"%PDF-simulated-content",
        "application/pdf",
    )

    with pytest.raises(
        extractor.URLContentLimitError,
        match="PDF exceeds the page limit",
    ):

        extractor.extract_url_content(
            source
        )
