"""A small local HTTP server for strategy tests."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FILE_BODY = bytes(range(256)) * 800  # 204 800 bytes
BIG_BODY = b"x" * 2_000_000
REPORT_NAME = "отчёт 2024.pdf"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    flaky_hits = 0

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/file.bin":
            self._send(
                200,
                FILE_BODY,
                {
                    "Content-Type": "application/pdf",
                    "Content-Disposition": (
                        "attachment; filename*=UTF-8''%D0%BE%D1%82%D1%87%D1%91%D1%82%202024.pdf"
                    ),
                    "Last-Modified": "Wed, 01 May 2024 10:00:00 GMT",
                    "Set-Cookie": "session=supersecret",
                },
            )
        elif path == "/redirect":
            self._send(302, b"", {"Location": "/file.bin"})
        elif path == "/plain/data.csv":
            self._send(200, b"a,b\n1,2\n", {"Content-Type": "text/csv"})
        elif path == "/big.bin":
            self._send(200, BIG_BODY, {"Content-Type": "application/octet-stream"})
        elif path == "/missing":
            self._send(404, b"not found", {"Content-Type": "text/plain"})
        elif path == "/denied":
            self._send(403, b"forbidden", {"Content-Type": "text/plain"})
        elif path == "/flaky":
            Handler.flaky_hits += 1
            if Handler.flaky_hits == 1:
                self._send(503, b"busy", {"Retry-After": "0"})
            else:
                self._send(200, b"ok now", {"Content-Type": "text/plain"})
        else:
            self._send(404, b"", {})


@contextmanager
def serve() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
