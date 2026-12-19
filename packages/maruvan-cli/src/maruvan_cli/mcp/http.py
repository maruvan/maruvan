"""The local HTTP transport of ``maruvan mcp`` (FR-AGT-20, ADR-0028).

Streamable HTTP on a loopback address only, for clients that cannot start a process or
that should share one server, whose captures then outlive the client's session. Three
checks guard every request before the MCP SDK sees it:

- ``Host`` names this server (``127.0.0.1:PORT``, ``[::1]:PORT`` or ``localhost:PORT``):
  a page whose domain resolves to the loopback address (DNS rebinding) gets 421;
- ``Origin``, when a browser sends one, is the server's own: any other page gets 403;
- ``Authorization: Bearer TOKEN`` carries the token of this run: 401 otherwise.

The token is random on every start and lives in a file only the user can read (0600),
removed when the server stops. ``maruvan mcp --print-headers`` prints the header from that
file for the ``headersHelper`` of Claude Code, so a client config survives restarts.

This module imports the SDK lazily: ``--print-headers`` works without the ``mcp`` extra.
"""

from __future__ import annotations

import contextlib
import hmac
import ipaddress
import json
import os
import secrets
import signal
import socket
import threading
import warnings
from collections.abc import Awaitable, Callable, Generator, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import platformdirs

from maruvan_core.errors import ConflictError, MaruvanError, Unavailable, UsageError

if TYPE_CHECKING:
    from .server import ServerConfig

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 6786
"""M-R-V-N on a phone keypad."""
MCP_PATH = "/mcp"
TOKEN_BYTES = 32
GRACEFUL_SHUTDOWN = 5
"""Seconds open connections get to finish when the server stops; the captures are
cancelled after that, each with its own grace (ADR-0028)."""

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


@dataclass(frozen=True)
class Endpoint:
    """Where a running server listens and where its token is."""

    host: str
    port: int
    token_file: Path

    @property
    def url(self) -> str:
        return f"http://{_netloc(self.host, self.port)}{MCP_PATH}"


def loopback_host(host: str) -> str:
    """The address to bind: a loopback IP literal, never a name or another interface."""
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        address = None
    if address is None or not address.is_loopback:
        raise UsageError(
            f"--host {host!r}: the HTTP transport listens only on a loopback address such as "
            "127.0.0.1 or ::1 (FR-AGT-20)"
        )
    return str(address)


def token_path(port: int, token_file: Path | None = None) -> Path:
    """The token file of the server on ``port``: ``--token-file`` or the user runtime folder."""
    if token_file is not None:
        return token_file.expanduser().resolve()
    with warnings.catch_warnings():
        # platformdirs warns when XDG_RUNTIME_DIR is unset and takes a safe fallback
        warnings.simplefilter("ignore")
        folder = platformdirs.user_runtime_path("maruvan", appauthor=False)
    return folder / f"mcp-http-{port}.token"


def headers(port: int, token_file: Path | None = None) -> dict[str, str]:
    """The ``Authorization`` header of the running server, for a client's headers helper."""
    path = token_path(port, token_file)
    try:
        token = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise Unavailable(
            f"no MCP server over HTTP on port {port}: {path} is missing; start it with "
            f"maruvan mcp --transport http --port {port}"
        ) from None
    except OSError as exc:
        raise Unavailable(f"cannot read {path}: {exc.strerror or exc}") from None
    if not token:
        raise Unavailable(f"{path} holds no token; restart the server")
    return {"Authorization": f"Bearer {token}"}


def serve_http(
    config: ServerConfig,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    token_file: Path | None = None,
    on_ready: Callable[[Endpoint], None] | None = None,
) -> None:
    """Listen on ``host:port`` until SIGINT or SIGTERM, then cancel the captures and stop."""
    import anyio

    host = loopback_host(host)
    sock = _bind(host, port)
    port = sock.getsockname()[1]
    token = secrets.token_urlsafe(TOKEN_BYTES)
    endpoint = Endpoint(host, port, token_path(port, token_file))
    try:
        _write_token(endpoint.token_file, token)
        try:
            app = build_app(config, endpoint, token)
            if on_ready is not None:
                on_ready(endpoint)
            anyio.run(_serve, app, sock)
        finally:
            _remove_token(endpoint.token_file, token)
    finally:
        sock.close()


def build_app(config: ServerConfig, endpoint: Endpoint, token: str) -> ASGIApp:
    """The ASGI app of the server behind the checks of Host, Origin and the token."""
    from mcp.server.transport_security import TransportSecuritySettings

    from .server import build_server

    hosts = _allowed_hosts(endpoint.host, endpoint.port)
    origins = [f"http://{h}" for h in hosts]
    app = build_server(config).streamable_http_app(
        streamable_http_path=MCP_PATH,
        host=endpoint.host,
        # the SDK checks the same once more, with exact ports instead of its wildcards
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=origins,
        ),
    )
    return LocalOnly(app, hosts=set(hosts), origins=set(origins), token=token)


class LocalOnly:
    """ASGI middleware: the request must name this server and carry the token of this run."""

    def __init__(self, app: ASGIApp, *, hosts: set[str], origins: set[str], token: str) -> None:
        self.app = app
        self.hosts = {h.lower() for h in hosts}
        self.origins = {o.lower() for o in origins}
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":  # starts the server and stops it
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":  # a WebSocket: MCP has none here
            await send({"type": "websocket.close", "code": 1008})
            return
        found: dict[bytes, list[bytes]] = {}
        for key, value in scope.get("headers", []):
            found.setdefault(bytes(key).lower(), []).append(bytes(value))
        host = found.get(b"host", [])
        if len(host) != 1 or host[0].decode("latin-1").lower() not in self.hosts:
            await _reply(send, 421, "the Host header does not name this server")
            return
        origin = found.get(b"origin", [])
        if origin and (len(origin) != 1 or origin[0].decode("latin-1").lower() not in self.origins):
            await _reply(send, 403, "requests from web pages are not accepted")
            return
        authorization = found.get(b"authorization", [])
        if len(authorization) != 1 or not hmac.compare_digest(authorization[0], self.expected):
            await _reply(
                send,
                401,
                "a bearer token is needed: see maruvan mcp --print-headers",
                [(b"www-authenticate", b'Bearer realm="maruvan"')],
            )
            return
        await self.app(scope, receive, send)


async def _reply(
    send: Send, status: int, message: str, extra: list[tuple[bytes, bytes]] | None = None
) -> None:
    body = json.dumps({"error": message}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                *(extra or []),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _serve(app: ASGIApp, sock: socket.socket) -> None:
    import uvicorn

    class Server(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self) -> Generator[None, None, None]:
            """Stop on SIGINT and SIGTERM like uvicorn, without raising the signal again
            afterwards: the CLI would report a stopped server as an interrupted capture."""
            if threading.current_thread() is not threading.main_thread():
                yield
                return
            names = ["SIGINT", "SIGTERM", "SIGBREAK"]
            handled = [getattr(signal, n) for n in names if hasattr(signal, n)]
            original = {sig: signal.signal(sig, self.handle_exit) for sig in handled}
            try:
                yield
            finally:
                for sig, handler in original.items():
                    signal.signal(sig, handler)

    server = Server(
        uvicorn.Config(
            app,
            log_level="warning",
            access_log=False,
            server_header=False,
            lifespan="on",
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN,
        )
    )
    await server.serve(sockets=[sock])


def _bind(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    if os.name != "nt":
        # a restart reuses the port at once; Windows would let two servers share it
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        sock.listen(128)
    except OSError as exc:
        sock.close()
        raise ConflictError(
            f"cannot listen on {_netloc(host, port)}: {exc.strerror or exc}; another server "
            "may use the port: choose another with --port"
        ) from exc
    sock.setblocking(False)
    return sock


def _write_token(path: Path, token: str) -> None:
    """Write the token readable by the user only: a new 0600 file moved into place."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        raise MaruvanError(
            f"cannot write the token file {path}: {exc.strerror or exc}; choose another "
            "with --token-file"
        ) from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(token + "\n")
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _remove_token(path: Path, token: str) -> None:
    """Remove the token file, unless another server has written its own there since."""
    with contextlib.suppress(OSError):
        if path.read_text(encoding="utf-8").strip() == token:
            path.unlink()


def _allowed_hosts(host: str, port: int) -> list[str]:
    hosts = [_netloc(host, port), f"localhost:{port}"]
    return list(dict.fromkeys(hosts))


def _netloc(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
