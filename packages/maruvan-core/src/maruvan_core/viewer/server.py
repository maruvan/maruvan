"""A small HTTP server for the browser on this computer: it listens on 127.0.0.1, only
reads, and answers byte ranges. The standard library is enough for one reader."""

from __future__ import annotations

import hmac
import re
import secrets
import socketserver
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO, Any, cast
from urllib.parse import unquote

from ..wacz import read_range

HOST = "127.0.0.1"
SECRET_BYTES = 32
IDLE_TIMEOUT = 60
"""Seconds an open connection may say nothing."""
RANGE = re.compile(r"bytes=(\d*)-(\d*)")


@dataclass(frozen=True)
class Request:
    path: str
    """After the secret, decoded, without the first slash."""
    query: str
    head: bool
    has_range: bool
    service_worker: bool
    """The browser asks for a script to register as a service worker."""


Body = str | Path | Callable[[int, int], Iterator[bytes]] | Callable[[IO[bytes]], None]


@dataclass(frozen=True)
class Answer:
    """What to send: a text, a file, a function that gives a range of ``size`` bytes, or,
    without ``size``, a function that writes the body to a stream."""

    body: Body
    mime: str = "text/html; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)
    size: int | None = None


class LocalServer(ThreadingHTTPServer):
    """An origin on a free port. Subclasses answer the paths under the secret."""

    daemon_threads = True
    block_on_close = False
    allow_reuse_address = False
    """On Windows two servers could share a reused port."""

    def __init__(self, port: int = 0, handler: type[LocalHandler] | None = None) -> None:
        self.running = False
        self.secret = secrets.token_urlsafe(SECRET_BYTES)
        super().__init__((HOST, port), handler or LocalHandler)

    def server_bind(self) -> None:
        # HTTPServer asks the DNS for the name of the address here, and nothing needs it
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = HOST, self.socket.getsockname()[1]

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A browser that closes a connection is nothing to report."""
        if not isinstance(sys.exc_info()[1], ConnectionError | TimeoutError):
            super().handle_error(request, client_address)

    @property
    def origin(self) -> str:
        return f"http://{HOST}:{self.server_port}"

    @property
    def base_url(self) -> str:
        return f"{self.origin}/{self.secret}/"

    @property
    def policy(self) -> str:
        """The ``Content-Security-Policy`` of every answer that has none of its own."""
        raise NotImplementedError

    def answer(self, request: Request) -> Answer | None:
        """The answer to a request, or None for 404."""
        raise NotImplementedError


class LocalHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = IDLE_TIMEOUT

    def version_string(self) -> str:
        return "Maruvan"

    def log_message(self, format: str, *args: object) -> None:
        """No access log: paths of the capture and the secret stay out of the terminal."""

    def do_HEAD(self) -> None:
        self._handle()

    def do_GET(self) -> None:
        self._handle()

    _started = False
    """True after the status line: an error can then only end the connection."""

    def _is_ours(self) -> bool:
        """Whether the request names this server and comes from its own pages; refused here
        when it does not (DNS rebinding, other pages of the browser)."""
        self._started = False  # one handler answers all requests of a connection
        server = cast(LocalServer, self.server)
        if self.headers.get_all("Host") != [server.origin.removeprefix("http://")]:
            self._error(421, "the Host header does not name this server")
            return False
        if any(origin != server.origin for origin in self.headers.get_all("Origin") or ()):
            self._error(403, "requests from other pages are not accepted")
            return False
        return True

    def _handle(self) -> None:
        if not self._is_ours():
            return
        server = cast(LocalServer, self.server)
        path, _, query = self.path.partition("?")
        secret, slash, rest = path.removeprefix("/").partition("/")
        if not slash or not hmac.compare_digest(secret.encode(), server.secret.encode()):
            self._error(404, "not found")
            return
        request = Request(
            unquote(rest),
            query,
            head=self.command == "HEAD",
            has_range="Range" in self.headers,
            service_worker="Service-Worker" in self.headers,
        )
        self._reply(lambda: server.answer(request))

    def _reply(self, make: Callable[[], Answer | None]) -> None:
        """Send the answer that ``make`` gives, 404 for None or a file that is gone."""
        try:
            answer = make()
            if answer is None:
                self._error(404, "not found")
            else:
                self._send(answer)
        except ConnectionError:
            raise
        except OSError as exc:
            # a file of the capture is gone: a disk that was unplugged, a capture in the trash
            if self._started:
                self.close_connection = True
            else:
                self._error(404, f"cannot read the capture: {exc.strerror or 'it changed'}")

    def _send(self, answer: Answer) -> None:
        body = answer.body
        size: int
        read: Callable[[int, int], Iterator[bytes]]
        if isinstance(body, str):
            data = body.encode()
            size, read = len(data), partial(_slice, data)
        elif isinstance(body, Path):
            size, read = body.stat().st_size, partial(read_range, body)
        elif answer.size is None:
            self._stream(cast(Callable[[IO[bytes]], None], body), answer)
            return
        else:
            size, read = answer.size, cast(Callable[[int, int], Iterator[bytes]], body)
        headers = {"Accept-Ranges": "bytes", **answer.headers}
        start, end, status = 0, size, 200
        found = RANGE.fullmatch(self.headers.get("Range", "").strip())
        if found and any(found.groups()):
            first, last = found.groups()
            if first:
                start, end = int(first), min(int(last) + 1, size) if last else size
            else:
                start = max(0, size - int(last))
            if start >= end:
                self._error(416, "no such range", {"Content-Range": f"bytes */{size}"})
                return
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end - 1}/{size}"
        self._head(status, answer.mime, {**headers, "Content-Length": str(end - start)})
        if self.command != "HEAD":
            for chunk in read(start, end):
                self.wfile.write(chunk)

    def _stream(self, write: Callable[[IO[bytes]], None], answer: Answer) -> None:
        headers = {**answer.headers, "Transfer-Encoding": "chunked"}
        self._head(200, answer.mime, headers)
        if self.command != "HEAD":
            chunks = _Chunks(self.wfile)
            write(cast(IO[bytes], chunks))
            chunks.end()

    def _error(self, status: int, message: str, headers: dict[str, str] | None = None) -> None:
        data = f"{message}\n".encode()
        self._head(
            status,
            "text/plain; charset=utf-8",
            {**(headers or {}), "Content-Length": str(len(data))},
        )
        if self.command != "HEAD":
            self.wfile.write(data)

    def _head(self, status: int, mime: str, headers: dict[str, str]) -> None:
        self._started = True
        self.send_response(status)
        common = {
            "Content-Type": mime,
            "Content-Security-Policy": cast(LocalServer, self.server).policy,
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Cache-Control": "no-store",
        }
        for name, value in {**common, **headers}.items():
            self.send_header(name, value)
        self.end_headers()


def _slice(data: bytes, start: int, end: int) -> Iterator[bytes]:
    yield data[start:end]


class _Chunks:
    """A stream without ``seek`` for a body whose length is not known (chunked encoding)."""

    def __init__(self, out: Any) -> None:
        self._out = out

    def write(self, data: bytes) -> int:
        if data:
            self._out.write(b"%x\r\n" % len(data) + data + b"\r\n")
        return len(data)

    def flush(self) -> None:
        self._out.flush()

    def end(self) -> None:
        self._out.write(b"0\r\n\r\n")
