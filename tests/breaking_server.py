"""A server in front of a fake one that breaks off some of its answers.

It gives the status and the headers as they are, sends half of the body and closes the
connection, as a server does that crashes, or a proxy that runs out of time.
"""

from __future__ import annotations

import http.client
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Literal
from urllib.parse import urlsplit

How = Literal["close", "stall", "gone"] | None
"""``close``: the connection ends; ``stall``: nothing more comes; ``gone``: the connection ends
and the server does not take another one."""

STALL = 1.0
"""Seconds of a ``stall``: longer than the read timeout of the tests that use it."""


def never(method: str, path: str) -> How:
    return None


@dataclass
class Front:
    """The server in front; ``breaks`` tells by the method and the path which answers break."""

    url: str
    breaks: Callable[[str, str], How] = never
    requests: list[tuple[str, str]] = field(default_factory=list)

    def asked(self, part: str) -> list[str]:
        return [path for _, path in self.requests if part in path]


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    front: Front
    upstream: str


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _serve(self) -> None:
        front = self.server.front
        front.requests.append((self.command, self.path))
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        upstream = http.client.HTTPConnection(self.server.upstream)
        upstream.request(self.command, self.path, sent or None, dict(self.headers.items()))
        answer = upstream.getresponse()
        body = answer.read()
        upstream.close()
        how = front.breaks(self.command, self.path)
        self.send_response(answer.status)
        for name, value in answer.getheaders():
            if name.lower() not in ("content-length", "connection", "date", "server"):
                self.send_header(name, value)
        # an answer without a body breaks off too
        self.send_header("Content-Length", str(len(body) + (how is not None)))
        self.end_headers()
        if how is None:
            self.wfile.write(body)
            return
        self.wfile.write(body[: len(body) // 2])
        self.wfile.flush()
        if how == "stall":
            time.sleep(STALL)
        elif how == "gone":  # before the connection ends: the next one is refused
            self.server.shutdown()
            self.server.server_close()
        self.close_connection = True

    do_GET = _serve
    do_HEAD = _serve
    do_POST = _serve
    do_PROPFIND = _serve


@contextmanager
def serve_front(upstream: str, port: int = 0) -> Iterator[Front]:
    """Run the server in front of ``upstream`` (``http://host:port``)."""
    server = _Server(("127.0.0.1", port), _Handler)
    server.upstream = urlsplit(upstream).netloc
    server.front = Front(f"http://127.0.0.1:{server.server_address[1]}")
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    try:
        yield server.front
    finally:
        server.shutdown()
        server.server_close()
