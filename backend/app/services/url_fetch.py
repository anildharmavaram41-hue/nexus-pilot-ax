import http.client
import ipaddress
import re
import socket
import ssl
import time

from contextlib import closing
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit, urlunsplit


MAX_URL_LENGTH = 4096
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 3
SOCKET_TIMEOUT = 8.0
FETCH_TIME_BUDGET = 25.0

ALLOWED_MEDIA_TYPES = {
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "application/pdf",
}

REDIRECT_STATUSES = {
    301, 302, 303, 307, 308,
}


class URLFetchError(ValueError):
    pass


class UnsafeURLError(URLFetchError):
    pass


class DownloadLimitError(URLFetchError):
    pass


class UnsupportedContentError(URLFetchError):
    pass


class RemoteFetchError(URLFetchError):
    pass


@dataclass(frozen=True)
class URLTarget:
    url: str
    hostname: str
    request_target: str


@dataclass(frozen=True)
class RemoteResponse:
    status: int
    location: str | None = None
    content_type: str | None = None
    body: bytes = b""


@dataclass(frozen=True)
class FetchedURL:
    requested_url: str
    final_url: str
    content_type: str
    body: bytes


def validate_url_text(value: str) -> None:

    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_URL_LENGTH
    ):
        raise UnsafeURLError(
            "Invalid URL length"
        )

    if any(
        character.isspace()
        or ord(character) < 32
        or ord(character) == 127
        for character in value
    ):
        raise UnsafeURLError(
            "URL contains invalid characters"
        )

    if "\\" in value:
        raise UnsafeURLError(
            "Backslashes are not allowed in URLs"
        )


def normalize_url(value: str) -> URLTarget:

    validate_url_text(value)

    try:
        parts = urlsplit(value)

        hostname = parts.hostname
        port = parts.port

    except ValueError as exc:
        raise UnsafeURLError(
            "Malformed URL"
        ) from exc

    if parts.scheme.lower() != "https":
        raise UnsafeURLError(
            "Only HTTPS URLs are supported"
        )

    if (
        parts.username is not None
        or parts.password is not None
    ):
        raise UnsafeURLError(
            "Embedded credentials are not allowed"
        )

    if port not in (None, 443):
        raise UnsafeURLError(
            "Only HTTPS port 443 is supported"
        )

    if not hostname or parts.netloc.endswith(":"):
        raise UnsafeURLError(
            "Invalid hostname"
        )

    try:
        hostname = (
            hostname.rstrip(".")
            .encode("idna")
            .decode("ascii")
            .lower()
        )

    except UnicodeError as exc:
        raise UnsafeURLError(
            "Invalid hostname encoding"
        ) from exc

    labels = hostname.split(".")

    if (
        len(hostname) > 253
        or len(labels) < 2
        or not any(
            character.isalpha()
            for character in labels[-1]
        )
        or any(
            not re.fullmatch(
                r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",
                label,
            )
            for label in labels
        )
    ):
        raise UnsafeURLError(
            "A valid public domain name is required"
        )

    if hostname.endswith(
        (".localhost", ".local", ".internal", ".onion")
    ):
        raise UnsafeURLError(
            "Private or special-use domains are not supported"
        )

    path = quote(
        parts.path or "/",
        safe="/%:@!$&'()*+,;=-._~",
    )

    query = quote(
        parts.query,
        safe="/?%:@!$&'()*+,;=-._~",
    )

    normalized = urlunsplit(
        (
            "https",
            hostname,
            path,
            query,
            "",
        )
    )

    validate_url_text(normalized)

    request_target = path

    if query:
        request_target += "?" + query

    return URLTarget(
        url=normalized,
        hostname=hostname,
        request_target=request_target,
    )


def require_public_ipv4(value: str) -> str:

    try:
        address = ipaddress.IPv4Address(value)

    except ipaddress.AddressValueError as exc:
        raise UnsafeURLError(
            "Only validated IPv4 connections are supported"
        ) from exc

    if (
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or address in ipaddress.IPv4Network("192.0.0.0/24")
        or address in ipaddress.IPv4Network("192.88.99.0/24")
    ):
        raise UnsafeURLError(
            "Non-public network addresses are not allowed"
        )

    return str(address)


def resolve_public_ipv4(hostname: str) -> str:

    try:
        records = socket.getaddrinfo(
            hostname + ".",
            443,
            family=socket.AF_INET,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )

    except OSError as exc:
        raise RemoteFetchError(
            "Unable to resolve website"
        ) from exc

    if not records:
        raise RemoteFetchError(
            "No usable website address found"
        )

    # Validate every IPv4 address returned.
    # Reject mixed public and private results.

    addresses = [
        require_public_ipv4(record[4][0])
        for record in records
    ]

    return addresses[0]


def remaining_time(deadline: float) -> float:

    remaining = deadline - time.monotonic()

    if remaining <= 0:
        raise RemoteFetchError(
            "Website retrieval time budget exceeded"
        )

    return min(
        SOCKET_TIMEOUT,
        remaining,
    )


class PinnedHTTPSConnection(
    http.client.HTTPSConnection
):

    def __init__(
        self,
        hostname: str,
        address: str,
        timeout: float,
    ):

        self.pinned_address = (
            require_public_ipv4(address)
        )

        self.tls_context = (
            ssl.create_default_context()
        )

        super().__init__(
            hostname,
            port=443,
            timeout=timeout,
            context=self.tls_context,
        )

    def connect(self):

        # Connect directly to the validated address.
        # Do not resolve the hostname a second time.

        raw_socket = socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

        try:
            raw_socket.settimeout(
                self.timeout
            )

            raw_socket.connect(
                (self.pinned_address, 443)
            )

            # TLS validates the original domain name,
            # not just the numerical destination IP.

            self.sock = (
                self.tls_context.wrap_socket(
                    raw_socket,
                    server_hostname=self.host,
                )
            )

        except BaseException:
            raw_socket.close()
            raise


def read_bounded_body(
    response,
    deadline: float,
) -> bytes:

    declared_length = response.getheader(
        "Content-Length"
    )

    expected_length = None

    if declared_length is not None:

        if not re.fullmatch(
            r"[0-9]+",
            declared_length,
        ):
            raise RemoteFetchError(
                "Invalid content length"
            )

        try:
            expected_length = int(
                declared_length
            )

        except ValueError as exc:
            raise RemoteFetchError(
                "Invalid content length"
            ) from exc

        if expected_length > MAX_DOWNLOAD_BYTES:
            raise DownloadLimitError(
                "Remote content exceeds 10 MB"
            )

    transfer_encoding = response.getheader(
        "Transfer-Encoding",
        "",
    ).strip().lower()

    if transfer_encoding not in (
        "",
        "chunked",
    ):
        raise RemoteFetchError(
            "Unsupported transfer encoding"
        )

    if (
        transfer_encoding
        and expected_length is not None
    ):
        raise RemoteFetchError(
            "Ambiguous response length"
        )

    body = bytearray()

    while True:

        remaining_time(deadline)

        chunk = response.read1(
            min(
                65536,
                MAX_DOWNLOAD_BYTES - len(body) + 1,
            )
        )

        remaining_time(deadline)

        if not chunk:
            break

        body.extend(chunk)

        if len(body) > MAX_DOWNLOAD_BYTES:
            raise DownloadLimitError(
                "Remote content exceeds 10 MB"
            )

    if (
        expected_length is not None
        and len(body) != expected_length
    ):
        raise RemoteFetchError(
            "Incomplete website response"
        )

    if not body:
        raise RemoteFetchError(
            "Website returned no content"
        )

    return bytes(body)


def request_once(
    target: URLTarget,
    address: str,
    deadline: float,
) -> RemoteResponse:

    try:

        with closing(
            PinnedHTTPSConnection(
                target.hostname,
                address,
                remaining_time(deadline),
            )
        ) as connection:

            connection.request(
                "GET",
                target.request_target,
                headers={
                    "User-Agent": "NexusPilotAX/0.1",
                    "Accept": (
                        "text/html, "
                        "application/xhtml+xml, "
                        "text/plain, "
                        "application/pdf"
                    ),
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
            )

            with closing(
                connection.getresponse()
            ) as response:

                remaining_time(deadline)

                if response.status in REDIRECT_STATUSES:

                    return RemoteResponse(
                        status=response.status,
                        location=response.getheader(
                            "Location"
                        ),
                    )

                if response.status != 200:
                    raise RemoteFetchError(
                        f"Website returned HTTP {response.status}"
                    )

                content_type = response.getheader(
                    "Content-Type",
                    "",
                )

                media_type = (
                    content_type.split(";", 1)[0]
                    .strip()
                    .lower()
                )

                if media_type not in ALLOWED_MEDIA_TYPES:
                    raise UnsupportedContentError(
                        "Website content type is not supported"
                    )

                content_encoding = response.getheader(
                    "Content-Encoding",
                    "identity",
                ).strip().lower()

                if content_encoding not in (
                    "",
                    "identity",
                ):
                    raise UnsupportedContentError(
                        "Compressed responses are not supported"
                    )

                body = read_bounded_body(
                    response,
                    deadline,
                )

                return RemoteResponse(
                    status=200,
                    content_type=content_type,
                    body=body,
                )

    except URLFetchError:
        raise

    except (
        OSError,
        http.client.HTTPException,
        ValueError,
    ) as exc:

        raise RemoteFetchError(
            "Unable to retrieve website securely"
        ) from exc


def fetch_url(value: str) -> FetchedURL:

    target = normalize_url(value)

    requested_url = target.url

    deadline = (
        time.monotonic() + FETCH_TIME_BUDGET
    )

    visited = set()

    for redirect_count in range(
        MAX_REDIRECTS + 1
    ):

        remaining_time(deadline)

        if target.url in visited:
            raise RemoteFetchError(
                "Website redirect loop detected"
            )

        visited.add(target.url)

        address = resolve_public_ipv4(
            target.hostname
        )

        response = request_once(
            target,
            address,
            deadline,
        )

        if response.status in REDIRECT_STATUSES:

            if redirect_count >= MAX_REDIRECTS:
                raise RemoteFetchError(
                    "Too many website redirects"
                )

            if not response.location:
                raise RemoteFetchError(
                    "Website redirect has no destination"
                )

            validate_url_text(
                response.location
            )

            # Every redirect must pass URL and IP
            # validation again before connecting.

            target = normalize_url(
                urljoin(
                    target.url,
                    response.location,
                )
            )

            continue

        if response.status != 200:
            raise RemoteFetchError(
                "Unexpected website response"
            )

        return FetchedURL(
            requested_url=requested_url,
            final_url=target.url,
            content_type=response.content_type or "",
            body=response.body,
        )

    raise RemoteFetchError(
        "Website retrieval did not complete"
    )
