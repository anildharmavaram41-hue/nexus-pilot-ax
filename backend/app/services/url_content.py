import codecs

from dataclasses import dataclass
from email.message import Message
from html.parser import HTMLParser

from backend.app.services.pdf_service import (
    InvalidPDFError,
    PDFLimitExceededError,
    extract_pdf_text,
)
from backend.app.services.url_fetch import (
    FetchedURL,
    MAX_DOWNLOAD_BYTES,
)


MAX_EXTRACTED_CHARACTERS = 1_000_000

SUPPORTED_ENCODINGS = {
    "utf-8",
    "utf-8-sig",
    "ascii",
    "iso8859-1",
    "cp1252",
}

IGNORED_TAGS = {
    "head",
    "script",
    "style",
    "template",
    "noscript",
    "iframe",
    "svg",
    "canvas",
    "object",
}

BLOCK_TAGS = {
    "address",
    "article",
    "aside",
    "blockquote",
    "br",
    "dd",
    "div",
    "dl",
    "dt",
    "fieldset",
    "figcaption",
    "figure",
    "footer",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "ul",
}


class URLContentError(ValueError):
    pass


class URLContentLimitError(URLContentError):
    pass


@dataclass(frozen=True)
class URLContentResult:
    requested_url: str
    final_url: str
    media_type: str
    content: str
    page_count: int | None = None


class ReadableHTMLParser(HTMLParser):

    def __init__(self):

        super().__init__(
            convert_charrefs=True
        )

        self.fragments: list[str] = []
        self.ignored_stack: list[str] = []

    def handle_starttag(
        self,
        tag,
        attrs,
    ):

        if tag in IGNORED_TAGS:

            self.ignored_stack.append(tag)
            return

        if self.ignored_stack:
            return

        if tag in BLOCK_TAGS:
            self.fragments.append("\n")

    def handle_endtag(self, tag):

        if self.ignored_stack:

            if tag == self.ignored_stack[-1]:
                self.ignored_stack.pop()

            return

        if tag in BLOCK_TAGS:
            self.fragments.append("\n")

    def handle_startendtag(
        self,
        tag,
        attrs,
    ):

        if self.ignored_stack:
            return

        if tag in BLOCK_TAGS:
            self.fragments.append("\n")

    def handle_data(self, data):

        if not self.ignored_stack:
            self.fragments.append(data)

    def get_text(self) -> str:

        raw_text = "".join(
            self.fragments
        )

        lines = []

        for line in raw_text.splitlines():

            normalized = " ".join(
                line.split()
            )

            if normalized:
                lines.append(normalized)

        return "\n".join(lines)


def decode_text(
    body: bytes,
    content_type: str,
) -> str:

    message = Message()

    message["Content-Type"] = (
        content_type
    )

    charset = (
        message.get_content_charset()
        or "utf-8"
    )

    try:

        encoding = codecs.lookup(
            charset
        ).name

    except LookupError as exc:

        raise URLContentError(
            "Unknown website text encoding"
        ) from exc

    if encoding not in SUPPORTED_ENCODINGS:

        raise URLContentError(
            "Website text encoding is not supported"
        )

    if (
        encoding == "utf-8"
        and body.startswith(
            codecs.BOM_UTF8
        )
    ):
        encoding = "utf-8-sig"

    try:

        text = body.decode(
            encoding,
            errors="strict",
        )

    except UnicodeDecodeError as exc:

        raise URLContentError(
            "Website text could not be decoded"
        ) from exc

    if "\x00" in text:

        raise URLContentError(
            "Website contains invalid text characters"
        )

    return text


def validate_extracted_content(
    content: str,
) -> str:

    content = content.strip()

    if not content:

        raise URLContentError(
            "No readable text found"
        )

    if "\x00" in content:

        raise URLContentError(
            "Extracted content contains invalid characters"
        )

    if len(content) > MAX_EXTRACTED_CHARACTERS:

        raise URLContentLimitError(
            "Extracted text exceeds the character limit"
        )

    return content


def extract_url_content(
    fetched: FetchedURL,
) -> URLContentResult:

    if not fetched.body:

        raise URLContentError(
            "Remote content cannot be empty"
        )

    if len(fetched.body) > MAX_DOWNLOAD_BYTES:

        raise URLContentLimitError(
            "Remote content exceeds the download limit"
        )

    media_type = (
        fetched.content_type.split(";", 1)[0]
        .strip()
        .lower()
    )

    page_count = None

    if media_type == "application/pdf":

        try:

            pdf = extract_pdf_text(
                fetched.body
            )

            content = pdf.content

            page_count = pdf.page_count

        except PDFLimitExceededError as exc:

            raise URLContentLimitError(
                str(exc)
            ) from exc

        except InvalidPDFError as exc:

            raise URLContentError(
                str(exc)
            ) from exc

    elif media_type in (
        "text/html",
        "application/xhtml+xml",
    ):

        html = decode_text(
            fetched.body,
            fetched.content_type,
        )

        parser = ReadableHTMLParser()

        try:

            parser.feed(html)
            parser.close()

            content = parser.get_text()

        except (ValueError, AssertionError) as exc:

            raise URLContentError(
                "Website markup could not be parsed"
            ) from exc

    elif media_type == "text/plain":

        content = decode_text(
            fetched.body,
            fetched.content_type,
        )

        content = (
            content.replace("\r\n", "\n")
            .replace("\r", "\n")
        )

    else:

        raise URLContentError(
            "Unsupported remote content type"
        )

    content = validate_extracted_content(
        content
    )

    return URLContentResult(
        requested_url=fetched.requested_url,
        final_url=fetched.final_url,
        media_type=media_type,
        content=content,
        page_count=page_count,
    )
