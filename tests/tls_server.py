"""Local HTTPS sites for tests: with any certificate, and with connections that break off."""

from __future__ import annotations

import socket
import ssl
import struct
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal

import trustme

PAGES = {
    "/": b"<html><head><title>Old ministry</title></head>"
    b"<body><a href='/about.html'>About</a></body></html>",
    "/about.html": b"<html><head><title>About</title></head><body>About us</body></html>",
}
Drop = Literal["eof", "reset"]


class SiteHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = PAGES.get(self.path.split("?")[0])
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, format: str, *args: object) -> None:
        pass


class HttpsSite(ThreadingHTTPServer):
    """A site that breaks off its first ``drops`` connections inside the TLS handshake."""

    daemon_threads = True

    def __init__(self, cert: trustme.LeafCert, *, drops: int = 0, how: Drop = "eof") -> None:
        super().__init__(("127.0.0.1", 0), SiteHandler)
        self.context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        cert.configure_cert(self.context)
        self.drops = drops
        self.how = how
        self.connections = 0
        self.url = f"https://127.0.0.1:{self.server_address[1]}"

    def get_request(self) -> tuple[Any, Any]:
        connection, address = super().get_request()
        self.connections += 1
        if self.connections > self.drops:
            return self.context.wrap_socket(connection, server_side=True), address
        connection.recv(65536)  # the greeting of the client
        if self.how == "reset":
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        connection.close()
        raise ConnectionAbortedError("dropped by the test")  # the server goes on with the next


@contextmanager
def https_server(
    cert: trustme.LeafCert, *, drops: int = 0, how: Drop = "eof"
) -> Iterator[HttpsSite]:
    server = HttpsSite(cert, drops=drops, how=how)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def https_site(cert: trustme.LeafCert) -> Iterator[str]:
    with https_server(cert) as server:
        yield server.url
