"""The way to the network for a program that Maruvan runs, under the bandwidth limit
(FR-NET-07, ADR-0069).

yt-dlp, wparc, a browser and a crawler in a container open connections of their own, and most of
them know no limit. While the user has one, they get a proxy of this process instead: the
:class:`Gate` passes the bytes on as they are and counts what comes by :mod:`.bandwidth`. It does
not look into TLS, and keeps nothing.

A program that goes straight to the sites gets :meth:`Gate.way` ``None``, a proxy that speaks
HTTP and SOCKS5 on one port. One that has a proxy already, that of the project or of the
computer, gets a port that leads to this proxy, with the same account.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import logging
import secrets
import socket
import ssl
import struct
import sys
import urllib.request
from collections.abc import Mapping, MutableMapping
from contextlib import suppress
from types import TracebackType
from typing import Any, Self
from urllib.parse import unquote, urlsplit

from .addresses import is_internal
from .bandwidth import Bandwidth, shared
from .netconfig import host_overrides, local_address, request_timeout

log = logging.getLogger(__name__)

USER = "maruvan"
LISTEN = "127.0.0.1"
HEAD_LIMIT = 64 * 1024
DIRECT = "__noproxy__"
"""The word of yt-dlp for a scheme that has no proxy."""
PORTS = {"http": 80, "https": 443}
SOCKS_PORT = 1080

Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class Refused(Exception):
    """The gate opens no connection there: the address is of the user's network."""


class Gate:
    """Ports of this computer that lead to the network under the limit. Used with ``async
    with``: without a limit it opens none, and :attr:`limited` is false.

    ``public``: the program works on a public site and runs elsewhere, so that the addresses of
    this computer and its network are not for it (FR-CRW-02). ``names`` are addresses of hosts
    that only the program knows. ``open_socks``: for a browser, which knows no password for
    SOCKS5; then only SOCKS5 is spoken, which a web page cannot do.
    """

    def __init__(
        self,
        network: Mapping[str, Any] | None = None,
        *,
        public: bool = False,
        names: Mapping[str, str] | None = None,
        open_socks: bool = False,
        bandwidth: Bandwidth | None = None,
    ) -> None:
        network = network or {}
        self.bandwidth = bandwidth or shared()
        self.limited = self.bandwidth.rate() is not None
        self.password = secrets.token_urlsafe(16)
        self._public = public
        self._names = {**(names or {}), **host_overrides(network)}
        self._fixed = frozenset(host_overrides(network))
        self._local = local_address(network)
        self._timeout = request_timeout(network).connect
        self._open_socks = open_socks
        self._servers: dict[str | None, asyncio.Server] = {}
        self._starting = asyncio.Lock()
        self._connections: set[asyncio.Task[None]] = set()
        self._addresses: dict[tuple[str, int], str] = {}
        self._failures: dict[tuple[str, int], str] = {}

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        servers, self._servers = self._servers, {}
        for server in servers.values():
            server.close()
        for task in list(self._connections):
            task.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)

    async def way(self, proxy: str | None, *, scheme: str = "http", host: str = LISTEN) -> str:
        """The proxy for a program that would use ``proxy``, or none. Without a proxy the
        ``scheme`` says how the program speaks to the gate: ``http`` or ``socks5``. ``host`` is
        the name of this computer where the program runs."""
        async with self._starting:
            server = self._servers.get(proxy)
            if server is None:
                server = await asyncio.start_server(
                    lambda reader, writer: self._accept(proxy, reader, writer),
                    LISTEN,
                    0,
                    limit=HEAD_LIMIT,
                )
                self._servers[proxy] = server
        port = server.sockets[0].getsockname()[1]
        if proxy is None:
            account = "" if self._open_socks else f"{USER}:{self.password}@"
            return f"{scheme}://{account}{host}:{port}"
        parts = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        account, at, _ = parts.netloc.rpartition("@")
        # the gate speaks TLS with the proxy: the certificate is not for this computer
        scheme = "http" if parts.scheme == "https" else parts.scheme
        return f"{scheme}://{account}{at}{host}:{port}"

    async def lead(self, env: MutableMapping[str, str]) -> None:
        """Change the proxies among the variables of a program, so that all it loads is counted.
        Without a limit they stay as they are."""
        if not self.limited:
            return
        found = {
            name: env.get(f"{name}_proxy") or env.get(f"{name.upper()}_PROXY")
            for name in ("http", "https", "all")
        }
        if not any(found.values()):
            # a program may read the settings of the system when it has no variables
            found = {name: urllib.request.getproxies().get(name) for name in found}
        proxied = False
        for name in ("http", "https", "all"):
            proxy = found[name] or found["all"]
            if proxy == DIRECT:
                proxy = None
            proxied = proxied or proxy is not None
            value = await self.way(proxy)
            env[f"{name}_proxy"] = env[f"{name.upper()}_PROXY"] = value
        if not proxied:
            # it says what goes past a proxy, and there was none to go past
            env.pop("no_proxy", None)
            env.pop("NO_PROXY", None)

    def address_of(self, url: str) -> str | None:
        """The address of the server that the gate last reached for the host of ``url``."""
        return self._addresses.get(_place(url))

    def failure_of(self, url: str) -> str | None:
        """Why the host of ``url`` was not reached, as a browser names it: a program behind a
        proxy knows only that the proxy did not get there."""
        return self._failures.get(_place(url))

    # --- a connection -----------------------------------------------------------------------

    async def _accept(
        self, proxy: str | None, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._connections.add(task)
        try:
            other = await (self._greet(reader, writer) if proxy is None else self._onward(proxy))
            if other is not None:
                await self._relay((reader, writer), other)
        except (OSError, EOFError, ValueError, asyncio.LimitOverrunError) as exc:
            log.debug("a connection through the gate ended: %r", exc)
        except asyncio.CancelledError:
            pass  # the gate closes: the program is gone
        finally:
            self._connections.discard(task)
            writer.close()

    async def _relay(self, near: Streams, far: Streams) -> None:
        up = asyncio.create_task(self._send(near[0], far[1]))
        try:
            await self._receive(far[0], near[1])
        except OSError:
            _break_off(near[1])
            raise
        finally:
            up.cancel()
            await asyncio.gather(up, return_exceptions=True)
            far[1].close()

    async def _send(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while data := await reader.read(HEAD_LIMIT):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()

    async def _receive(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while data := await reader.read(self.bandwidth.read_size()):
            writer.write(data)
            await writer.drain()
            await self.bandwidth.take(len(data))

    # --- where it leads ---------------------------------------------------------------------

    async def _onward(self, proxy: str) -> Streams:
        """A connection to the proxy of the user."""
        parts = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        port = parts.port or PORTS.get(parts.scheme, SOCKS_PORT)
        context = ssl.create_default_context() if parts.scheme == "https" else None
        async with asyncio.timeout(self._timeout):
            return await asyncio.open_connection(parts.hostname, port, ssl=context)

    async def _connect(self, host: str, port: int) -> Streams:
        """A connection to a site, as the project wants it."""
        name = host.strip("[]").rstrip(".").lower()
        place = (name, port)
        self._failures.pop(place, None)
        try:
            streams = await self._open(self._names.get(name, name), port)
        except OSError as exc:
            self._failures[place] = _named(exc)
            raise
        address = str(streams[1].get_extra_info("peername")[0])
        if self._public and name not in self._fixed and is_internal(address):
            streams[1].close()
            self._failures[place] = "ADDRESS_UNREACHABLE"
            raise Refused(f"{host} is at {address}, an address of the user's network")
        self._addresses[place] = address
        return streams

    async def _open(self, host: str, port: int) -> Streams:
        """IPv4 first: a VPN without a way out over IPv6 may take every connection there and
        drop it later (FR-NET-13)."""
        families = [socket.AF_INET, socket.AF_INET6]
        source: dict[str, Any] = {}
        if self._local is not None:
            families = [socket.AF_INET6 if ":" in self._local else socket.AF_INET]
            source = {"local_addr": (self._local, 0)}
        problem: OSError | None = None
        for family in families:
            try:
                async with asyncio.timeout(self._timeout):
                    return await asyncio.open_connection(host, port, family=family, **source)
            except OSError as exc:
                # a name without an address of this family says nothing about the other one
                if problem is None or isinstance(problem, socket.gaierror):
                    problem = exc
        assert problem is not None
        raise problem

    # --- the gate as a proxy ----------------------------------------------------------------

    async def _greet(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> Streams | None:
        first = await reader.readexactly(1)
        if first == b"\x05":
            return await self._socks(reader, writer)
        if self._open_socks:
            return None  # a page of the browser may have found the port
        return await self._http(first + await reader.readuntil(b"\r\n\r\n"), writer)

    async def _http(self, head: bytes, writer: asyncio.StreamWriter) -> Streams | None:
        """``CONNECT``, or one request with a whole address (RFC 9112, 3.2)."""
        line, *fields = head[:-4].decode("latin-1").split("\r\n")
        method, target, version = line.split(" ")
        values = {name.strip().lower(): value.strip() for name, _, value in _split(fields)}
        expected = base64.b64encode(f"{USER}:{self.password}".encode()).decode()
        given = values.get("proxy-authorization", "").removeprefix("Basic ")
        if not hmac.compare_digest(given.encode(), expected.encode()):
            writer.write(
                b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                b'Proxy-Authenticate: Basic realm="maruvan"\r\n'
                b"Content-Length: 0\r\nConnection: close\r\n\r\n"
            )
            await writer.drain()
            return None
        tunnel = method == "CONNECT"
        parts = urlsplit(f"//{target}" if tunnel else target)
        if parts.hostname is None or not (tunnel or parts.scheme == "http"):
            return None
        try:
            streams = await self._connect(parts.hostname, parts.port or (443 if tunnel else 80))
        except (OSError, Refused) as exc:
            log.debug("the gate does not reach %s: %r", parts.hostname, exc)
            if tunnel:
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
            # an answer to a plain request would look like one of the site
            return None
        if tunnel:
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            return streams
        path = parts._replace(scheme="", netloc="").geturl() or "/"
        if path.startswith("?"):
            path = f"/{path}"
        kept = [
            f"{name}:{value}"
            for name, _, value in _split(fields)
            if name.strip().lower() not in ("proxy-authorization", "proxy-connection", "connection")
        ]
        # one request for a connection: the next may be for another host
        request = "\r\n".join([f"{method} {path} {version}", *kept, "Connection: close", "", ""])
        streams[1].write(request.encode("latin-1"))
        return streams

    async def _socks(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> Streams | None:
        """SOCKS5 with a name and a password (RFC 1928, RFC 1929); the first byte is read."""
        methods = await reader.readexactly((await reader.readexactly(1))[0])
        wanted = 0 if self._open_socks else 2
        if wanted not in methods:
            writer.write(b"\x05\xff")
            await writer.drain()
            return None
        writer.write(bytes([5, wanted]))
        await writer.drain()
        if wanted == 2:
            await reader.readexactly(1)
            user = await reader.readexactly((await reader.readexactly(1))[0])
            password = await reader.readexactly((await reader.readexactly(1))[0])
            right = hmac.compare_digest(user + b":" + password, f"{USER}:{self.password}".encode())
            writer.write(b"\x01\x00" if right else b"\x01\x01")
            await writer.drain()
            if not right:
                return None
        _, command, _, kind = await reader.readexactly(4)
        if kind == 1:
            host = socket.inet_ntop(socket.AF_INET, await reader.readexactly(4))
        elif kind == 4:
            host = socket.inet_ntop(socket.AF_INET6, await reader.readexactly(16))
        else:
            host = (await reader.readexactly((await reader.readexactly(1))[0])).decode("latin-1")
        (port,) = struct.unpack("!H", await reader.readexactly(2))
        streams = None
        if command != 1:
            code = 7
        else:
            try:
                streams = await self._connect(host, port)
                code = 0
            except (OSError, Refused) as exc:
                log.debug("the gate does not reach %s: %r", host, exc)
                code = _socks_code(exc)
        writer.write(bytes([5, code, 0, 1]) + bytes(6))
        await writer.drain()
        return streams


def _break_off(writer: asyncio.StreamWriter) -> None:
    """Reset the connection of a program: it has to see that the answer was cut, for a plain end
    is the end of an answer without a length."""
    reset = struct.pack("HH" if sys.platform == "win32" else "ii", 1, 0)
    with suppress(OSError):
        writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, reset)
    writer.transport.abort()


def _split(fields: list[str]) -> list[tuple[str, str, str]]:
    return [field.partition(":") for field in fields]


def _place(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    return unquote(host), parts.port or PORTS.get(parts.scheme, 0)


def _named(exc: OSError) -> str:
    """What a browser without a proxy would call it: ``net::ERR_…``."""
    if isinstance(exc, socket.gaierror):
        return "NAME_NOT_RESOLVED"
    if isinstance(exc, TimeoutError):
        return "CONNECTION_TIMED_OUT"
    if isinstance(exc, ConnectionRefusedError):
        return "CONNECTION_REFUSED"
    if isinstance(exc, ConnectionError):
        return "CONNECTION_RESET"
    return "ADDRESS_UNREACHABLE"


def _socks_code(exc: BaseException) -> int:
    if isinstance(exc, Refused):
        return 2
    if isinstance(exc, TimeoutError):
        return 6
    return 5 if isinstance(exc, ConnectionRefusedError) else 4


__all__ = ["Gate"]
