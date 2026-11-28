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
    external_port = 0  # a second server: another netloc for "external" requisites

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
        elif path == "/robots.txt":
            port = self.server.server_address[1]
            body = (
                "User-agent: *\nDisallow: /site/private/\n"
                f"Sitemap: http://127.0.0.1:{port}/sitemap.xml\n"
            )
            self._send(200, body.encode(), {"Content-Type": "text/plain"})
        elif path == "/sitemap.xml":
            port = self.server.server_address[1]
            body = (
                '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                f"<url><loc>http://127.0.0.1:{port}/site/</loc></url>"
                f"<url><loc>http://127.0.0.1:{port}/site/from-sitemap</loc></url></urlset>"
            )
            self._send(200, body.encode(), {"Content-Type": "application/xml"})
        elif path.startswith("/site/") or path.startswith("/ext/"):
            self._site(path)
        else:
            self._send(404, b"", {})

    def _html(self, body: str, status: int = 200) -> None:
        self._send(status, body.encode("utf-8"), {"Content-Type": "text/html; charset=utf-8"})

    def _site(self, path: str) -> None:
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        if path == "/site/":
            self._html(
                "<html lang='ru'><head><title>Test site</title>"
                "<link rel='stylesheet' href='style.css'>"
                f"<script src='http://127.0.0.1:{Handler.external_port}/ext/lib.js'></script>"
                "</head><body>"
                + "".join(f"<a href='page{i}'>Page {i}</a>" for i in range(1, 6))
                + "<a href='dup1'>d1</a><a href='dup2'>d2</a><a href='redirect'>r</a>"
                "<a href='missing'>m</a><a href='private/secret'>s</a>"
                "<a href='calendar?day=1'>c</a><a href='mailto:a@example.org'>mail</a>"
                "<a href='javascript:void(0)'>js</a><a href='#top'>top</a>"
                "<a href='http://example.invalid/'>external</a>"
                "<img src='img/logo.png' srcset='img/logo.png 1x, img/logo2.png 2x'>"
                "<img src='private/pixel.png'><p>Главная страница</p></body></html>"
            )
        elif path.startswith("/site/page"):
            n = int(path.removeprefix("/site/page"))
            nxt = f"<a href='page{n + 1}'>next</a>" if n < 5 else ""
            if n == 5:  # requisites on a host that refuses connections
                nxt += "".join(f"<img src='http://127.0.0.1:9/i{i}.png'>" for i in range(5))
            self._html(
                f"<html lang='ru'><head><title>Page {n}</title>"
                "<link rel='stylesheet' href='style.css'>"
                f"</head><body><p>Текст страницы {n}</p>{nxt}<a href='/site/'>home</a>"
                "<img src='img/logo.png'></body></html>"
            )
        elif path == "/site/style.css":
            css = 'body{background:url("img/bg.png")} @import "extra.css";'
            self._send(200, css.encode(), {"Content-Type": "text/css"})
        elif path == "/site/extra.css":
            self._send(200, b"p{color:red}", {"Content-Type": "text/css"})
        elif path.startswith("/site/img/") or path == "/site/private/pixel.png":
            self._send(200, b"\x89PNG" + path.encode(), {"Content-Type": "image/png"})
        elif path in ("/site/dup1", "/site/dup2"):
            self._html("<html><head><title>Same</title></head><body>Same content</body></html>")
        elif path == "/site/redirect":
            self._send(301, b"", {"Location": "/site/page1"})
        elif path == "/site/missing":
            self._html("<html><body>Not found</body></html>", status=404)
        elif path == "/site/private/secret":
            self._html("<html><head><title>Secret</title></head><body>private</body></html>")
        elif path == "/site/calendar":
            day = int(query.split("=", 1)[1]) if "=" in query else 1
            self._html(f"<html><body><a href='calendar?day={day + 1}'>next day</a></body></html>")
        elif path == "/site/from-sitemap":
            self._html(
                "<html><head><title>From sitemap</title></head><body>only in sitemap</body></html>"
            )
        elif path == "/ext/lib.js":
            self._send(200, b"console.log(1)", {"Content-Type": "application/javascript"})
        else:
            self._send(404, b"", {})


@contextmanager
def serve() -> Iterator[str]:
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
    Handler.external_port = servers[1].server_address[1]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{servers[0].server_address[1]}"
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
