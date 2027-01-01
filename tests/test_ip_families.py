"""A network whose IPv6 accepts connections and drops them: the request goes on over IPv4."""

from __future__ import annotations

import asyncio
import socket
import ssl
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpcore
import pytest
import trustme

from maruvan_core.errors import Unreachable
from maruvan_core.http import HttpSession, _EitherFamily

HOST = "both.example"
ANSWER = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"


@dataclass
class Site:
    """One port of this computer, over IPv6 and over IPv4."""

    port: int
    ipv6: list[str] = field(default_factory=list)
    """What happened to each connection over IPv6."""
    ipv4: list[str] = field(default_factory=list)


def same_port() -> tuple[socket.socket, socket.socket]:
    """Servers with one port over IPv6 and IPv4; a port free for one may be taken for the other."""
    for _ in range(50):
        try:
            six = socket.create_server(("::1", 0), family=socket.AF_INET6)
        except OSError:
            pytest.skip("this computer has no IPv6")
        try:
            return six, socket.create_server(("127.0.0.1", six.getsockname()[1]))
        except OSError:
            six.close()
    pytest.fail("no port is free over both IPv6 and IPv4")


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[Site]:
    """Over IPv6 each connection is taken and dropped, as some VPNs do; over IPv4 the site is."""
    six, four = same_port()
    found = Site(six.getsockname()[1])
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    trustme.CA().issue_cert(HOST).configure_cert(context)

    def drop() -> None:
        while True:
            try:
                connection, _ = six.accept()
            except OSError:
                return
            found.ipv6.append("dropped")
            connection.close()

    def serve() -> None:
        while True:
            try:
                connection, _ = four.accept()
            except OSError:
                return
            try:
                with context.wrap_socket(connection, server_side=True) as stream:
                    stream.recv(65536)
                    stream.sendall(ANSWER)
                    found.ipv4.append("answered")
            except OSError:
                found.ipv4.append("dropped")

    lookup = socket.getaddrinfo

    def both(host: Any, port: Any, family: int = 0, *args: Any, **kwargs: Any) -> list[Any]:
        if host not in (HOST, HOST.encode()):
            return lookup(host, port, family, *args, **kwargs)
        return [
            (kind, socket.SOCK_STREAM, 6, "", address)
            for kind, address in (
                (socket.AF_INET6, ("::1", port, 0, 0)),
                (socket.AF_INET, ("127.0.0.1", port)),
            )
            if family in (0, kind)
        ]

    monkeypatch.setattr(socket, "getaddrinfo", both)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    for work in (drop, serve):
        threading.Thread(target=work, daemon=True).start()
    try:
        yield found
    finally:
        six.close()
        four.close()


def fetch(url: str, times: int = 1, **options: Any) -> list[int]:
    async def run() -> list[int]:
        session = HttpSession(user_agent="test", retries=0, **options)
        try:
            return [(await session.fetch(url)).status for _ in range(times)]
        finally:
            await session.aclose()

    return asyncio.run(run())


def test_fr_net_13_a_request_goes_on_over_ipv4(site: Site) -> None:
    assert fetch(f"https://{HOST}:{site.port}/", times=2, verify=False) == [200, 200]
    assert site.ipv4 == ["answered", "answered"]
    assert site.ipv6 == ["dropped"]  # the second connection did not try it again


def test_fr_net_13_a_chosen_family_stays(site: Site) -> None:
    with pytest.raises(Unreachable):
        fetch(f"https://{HOST}:{site.port}/", verify=False, local_address="::")
    assert site.ipv4 == []


class Stream(httpcore.AsyncNetworkStream):
    """A connection to an address, whose TLS handshake ends as told."""

    def __init__(self, address: str, problem: Exception | None = None) -> None:
        self.address = address
        self.problem = problem
        self.closed = False

    def get_extra_info(self, info: str) -> Any:
        return (self.address, 443) if info == "server_addr" else None

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if self.problem is not None:
            raise httpcore.ConnectError(str(self.problem)) from self.problem
        return self

    async def aclose(self) -> None:
        self.closed = True


class Network(httpcore.AsyncNetworkBackend):
    """Gives its connections one after another."""

    def __init__(self, *streams: Stream) -> None:
        self.streams = list(streams)
        self.sources: list[str | None] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        self.sources.append(local_address)
        if not self.streams:
            raise httpcore.ConnectError("no IPv4 address")
        return self.streams.pop(0)


def shake(network: Network) -> str:
    """The address that the connection has after its handshake."""

    async def run() -> str:
        stream = await _EitherFamily(network).connect_tcp(HOST, 443)
        secure = await stream.start_tls(ssl.create_default_context(), HOST)
        return str(secure.get_extra_info("server_addr")[0])

    return asyncio.run(run())


RESET = ConnectionResetError(54, "Connection reset by peer")


def test_fr_net_13_only_a_broken_handshake_counts() -> None:
    assert shake(Network(Stream("2001:db8::1", RESET), Stream("192.0.2.1"))) == "192.0.2.1"
    wrong = ssl.SSLCertVerificationError(1, "certificate has expired")
    network = Network(Stream("2001:db8::1", wrong), Stream("192.0.2.1"))
    with pytest.raises(httpcore.ConnectError, match="expired"):
        shake(network)
    assert network.sources == [None]


def test_fr_net_13_the_first_failure_stays_when_ipv4_is_no_better() -> None:
    for others in ([], [Stream("192.0.2.1", ConnectionResetError("another one"))]):
        with pytest.raises(httpcore.ConnectError, match="reset by peer"):
            shake(Network(Stream("2001:db8::1", RESET), *others))


def test_a_name_cannot_lead_to_an_internal_address_over_ipv4() -> None:
    """A request that may not go inside checked the address of the first connection only."""
    inside = Stream("127.0.0.1")
    with pytest.raises(httpcore.ConnectError, match="reset by peer"):
        shake(Network(Stream("2001:db8::1", RESET), inside))
    assert inside.closed
    assert shake(Network(Stream("::1", RESET), Stream("127.0.0.1"))) == "127.0.0.1"
