import io
import socket
import time

import pytest

from backend.app.services import url_fetch as fetcher


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "file:///etc/passwd",
        "ftp://example.com/file",
        "https://localhost",
        "https://127.0.0.1",
        "https://[::1]",
        "https://169.254.169.254",
        "https://example.com:8080",
        "https://user:password@example.com",
        "https://example.com\\@localhost",
        "https://example.com/\ninvalid",
        "https://server.internal",
    ],
)
def test_unsafe_urls_rejected(url):

    with pytest.raises(
        fetcher.UnsafeURLError
    ):
        fetcher.normalize_url(url)


def test_valid_url_normalization():

    result = fetcher.normalize_url(
        "https://Example.COM:443/notice?id=42#details"
    )

    assert result.hostname == "example.com"

    assert result.url == (
        "https://example.com/notice?id=42"
    )

    assert result.request_target == (
        "/notice?id=42"
    )


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "224.0.0.1",
        "0.0.0.0",
        "192.0.0.9",
        "::1",
    ],
)
def test_non_public_addresses_rejected(address):

    with pytest.raises(
        fetcher.UnsafeURLError
    ):
        fetcher.require_public_ipv4(
            address
        )


def test_public_address_allowed():

    assert fetcher.require_public_ipv4(
        "8.8.8.8"
    ) == "8.8.8.8"


def dns_record(address):

    return (
        socket.AF_INET,
        socket.SOCK_STREAM,
        socket.IPPROTO_TCP,
        "",
        (address, 443),
    )


def test_mixed_dns_results_rejected(monkeypatch):

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            dns_record("8.8.8.8"),
            dns_record("127.0.0.1"),
        ],
    )

    with pytest.raises(
        fetcher.UnsafeURLError
    ):
        fetcher.resolve_public_ipv4(
            "example.com"
        )


def test_public_dns_resolution(monkeypatch):

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            dns_record("8.8.8.8")
        ],
    )

    assert fetcher.resolve_public_ipv4(
        "example.com"
    ) == "8.8.8.8"


def test_dns_failure_is_handled(monkeypatch):

    def fail(*args, **kwargs):
        raise socket.gaierror(
            "Simulated DNS failure"
        )

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        fail,
    )

    with pytest.raises(
        fetcher.RemoteFetchError
    ):
        fetcher.resolve_public_ipv4(
            "example.com"
        )


def test_connection_uses_pinned_address(monkeypatch):

    observed = {}

    class FakeSocket:

        def settimeout(self, timeout):
            observed["timeout"] = timeout

        def connect(self, address):
            observed["address"] = address

        def close(self):
            pass

    class FakeTLSContext:

        def wrap_socket(
            self,
            raw_socket,
            *,
            server_hostname,
        ):
            observed["tls_hostname"] = (
                server_hostname
            )

            return raw_socket

    connection = fetcher.PinnedHTTPSConnection(
        "example.com",
        "8.8.8.8",
        timeout=5,
    )

    connection.tls_context = (
        FakeTLSContext()
    )

    monkeypatch.setattr(
        socket,
        "socket",
        lambda *args: FakeSocket(),
    )

    try:
        connection.connect()

        assert observed["address"] == (
            "8.8.8.8",
            443,
        )

        assert observed["tls_hostname"] == (
            "example.com"
        )

    finally:
        connection.close()


def test_successful_webpage_fetch(monkeypatch):

    monkeypatch.setattr(
        fetcher,
        "resolve_public_ipv4",
        lambda hostname: "8.8.8.8",
    )

    monkeypatch.setattr(
        fetcher,
        "request_once",
        lambda *args: fetcher.RemoteResponse(
            status=200,
            content_type="text/html",
            body=b"<p>Interview notice</p>",
        ),
    )

    result = fetcher.fetch_url(
        "https://example.com/notice"
    )

    assert result.requested_url == (
        "https://example.com/notice"
    )

    assert result.final_url == (
        result.requested_url
    )

    assert result.body == (
        b"<p>Interview notice</p>"
    )


def test_relative_redirect_revalidated(monkeypatch):

    visited = []

    monkeypatch.setattr(
        fetcher,
        "resolve_public_ipv4",
        lambda hostname: "8.8.8.8",
    )

    def request(target, address, deadline):

        visited.append(target.url)

        if len(visited) == 1:

            return fetcher.RemoteResponse(
                status=302,
                location="/new-notice",
            )

        return fetcher.RemoteResponse(
            status=200,
            content_type="text/plain",
            body=b"Updated interview notice",
        )

    monkeypatch.setattr(
        fetcher,
        "request_once",
        request,
    )

    result = fetcher.fetch_url(
        "https://example.com/notice"
    )

    assert len(visited) == 2

    assert result.final_url == (
        "https://example.com/new-notice"
    )


def test_redirect_to_private_network_blocked(
    monkeypatch,
):

    connections = []

    def resolve(hostname):

        if hostname == "private.example.com":

            return fetcher.require_public_ipv4(
                "127.0.0.1"
            )

        return "8.8.8.8"

    def request(target, address, deadline):

        connections.append(target.hostname)

        return fetcher.RemoteResponse(
            status=302,
            location=(
                "https://private.example.com/notice"
            ),
        )

    monkeypatch.setattr(
        fetcher,
        "resolve_public_ipv4",
        resolve,
    )

    monkeypatch.setattr(
        fetcher,
        "request_once",
        request,
    )

    with pytest.raises(
        fetcher.UnsafeURLError
    ):
        fetcher.fetch_url(
            "https://example.com"
        )

    assert connections == [
        "example.com"
    ]


def test_redirect_loop_blocked(monkeypatch):

    monkeypatch.setattr(
        fetcher,
        "resolve_public_ipv4",
        lambda hostname: "8.8.8.8",
    )

    monkeypatch.setattr(
        fetcher,
        "request_once",
        lambda *args: fetcher.RemoteResponse(
            status=302,
            location="/",
        ),
    )

    with pytest.raises(
        fetcher.RemoteFetchError,
        match="redirect loop",
    ):
        fetcher.fetch_url(
            "https://example.com"
        )


def test_redirect_limit_enforced(monkeypatch):

    monkeypatch.setattr(
        fetcher,
        "resolve_public_ipv4",
        lambda hostname: "8.8.8.8",
    )

    calls = []

    def request(*args):

        calls.append(1)

        return fetcher.RemoteResponse(
            status=302,
            location=f"/redirect-{len(calls)}",
        )

    monkeypatch.setattr(
        fetcher,
        "request_once",
        request,
    )

    with pytest.raises(
        fetcher.RemoteFetchError,
        match="Too many",
    ):
        fetcher.fetch_url(
            "https://example.com"
        )

    assert len(calls) == (
        fetcher.MAX_REDIRECTS + 1
    )


class FakeResponse(io.BytesIO):

    def __init__(
        self,
        body,
        headers=None,
    ):

        super().__init__(body)

        self.headers = headers or {}

    def getheader(
        self,
        name,
        default=None,
    ):

        return self.headers.get(
            name,
            default,
        )


def test_bounded_download_succeeds():

    response = FakeResponse(
        b"hello",
        {"Content-Length": "5"},
    )

    assert fetcher.read_bounded_body(
        response,
        time.monotonic() + 10,
    ) == b"hello"


def test_declared_oversized_download_blocked(
    monkeypatch,
):

    monkeypatch.setattr(
        fetcher,
        "MAX_DOWNLOAD_BYTES",
        8,
    )

    response = FakeResponse(
        b"123456789",
        {"Content-Length": "9"},
    )

    with pytest.raises(
        fetcher.DownloadLimitError
    ):
        fetcher.read_bounded_body(
            response,
            time.monotonic() + 10,
        )


def test_streamed_oversized_download_blocked(
    monkeypatch,
):

    monkeypatch.setattr(
        fetcher,
        "MAX_DOWNLOAD_BYTES",
        8,
    )

    response = FakeResponse(
        b"123456789"
    )

    with pytest.raises(
        fetcher.DownloadLimitError
    ):
        fetcher.read_bounded_body(
            response,
            time.monotonic() + 10,
        )


def test_incomplete_download_rejected():

    response = FakeResponse(
        b"hello",
        {"Content-Length": "10"},
    )

    with pytest.raises(
        fetcher.RemoteFetchError,
        match="Incomplete",
    ):
        fetcher.read_bounded_body(
            response,
            time.monotonic() + 10,
        )


def test_empty_download_rejected():

    response = FakeResponse(b"")

    with pytest.raises(
        fetcher.RemoteFetchError,
        match="no content",
    ):
        fetcher.read_bounded_body(
            response,
            time.monotonic() + 10,
        )


def test_expired_time_budget_rejected():

    with pytest.raises(
        fetcher.RemoteFetchError,
        match="time budget",
    ):
        fetcher.remaining_time(
            time.monotonic() - 1
        )
