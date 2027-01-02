"""A site that JavaScript builds, for the crawl in a browser (ADR-0056).

The server gives the same empty page for every address of ``shown``, and ``/static/app.js`` asks
``/api/page`` for what is to be shown there: a crawl over HTTP finds nothing on it. The pages of
``plain`` are HTML of their own, for what only some sites do.
"""

from __future__ import annotations

import json
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

SHELL = (
    "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>Loading</title>"
    "<link rel='stylesheet' href='/static/app.css'></head>"
    "<body><div id='root'></div><noscript>Please enable JavaScript</noscript>"
    "<script src='/static/app.js'></script></body></html>"
)
APP = """
(async () => {
  const answer = await fetch("/api/page?path=" + encodeURIComponent(location.pathname));
  const page = await answer.json();
  document.title = page.title;
  const root = document.getElementById("root");
  const heading = document.createElement("h1");
  heading.textContent = page.title;
  const text = document.createElement("p");
  text.textContent = page.text;
  const menu = document.createElement("ul");
  for (const link of page.links) {
    const row = menu.appendChild(document.createElement("li"));
    const a = row.appendChild(document.createElement("a"));
    a.href = link;
    a.textContent = link;
  }
  root.append(heading, text, menu);
})();
"""
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c63f8cfc0f01f0005000201a5f645400000000049454e44ae426082"
)


@dataclass
class Answer:
    body: bytes
    mime: str = "text/html; charset=utf-8"
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)


class AppSite:
    def __init__(self) -> None:
        self.shown: dict[str, dict[str, object]] = {}
        self.answers: dict[str, Answer] = {}
        self.requests: Counter[str] = Counter()
        self.cookies: dict[str, str] = {}
        """The cookies of the last request for a path."""
        self.closed_without: dict[str, str] = {}
        """Paths that open only with this cookie."""
        self.breaks: dict[str, int] = {}
        """Paths whose answer ends in its middle, this many times."""
        self.hangs: set[str] = set()
        """Paths whose answer stops in its middle and does not end."""
        self.ended = threading.Event()
        self.robots = ""
        self.origin = ""
        self._lock = threading.Lock()
        self._hold_at = 0
        self.reached, self.release = threading.Event(), threading.Event()
        keep = {"Cache_Control": "max-age=600"}
        self.put("/static/app.js", APP, "text/javascript", **keep)
        self.put("/static/app.css", "body{font-family:sans-serif}", "text/css", **keep)

    # --- the site ------------------------------------------------------------------------------

    def show(self, path: str, text: str, *links: str) -> None:
        """A page that the scripts make."""
        self.shown[path] = {"title": f"Page {path}", "text": text, "links": links}

    def put(
        self,
        path: str,
        body: str | bytes,
        mime: str = "text/html; charset=utf-8",
        status: int = 200,
        **headers: str,
    ) -> None:
        data = body.encode() if isinstance(body, str) else body
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        self.answers[path] = Answer(data, mime, status, named)

    def move(self, path: str, target: str, status: int = 302) -> None:
        self.put(path, "", status=status, Location=target)

    def answer(self, target: str) -> Answer:
        path = urlsplit(target).path
        if path == "/robots.txt" and self.robots:
            return Answer(self.robots.encode(), "text/plain")
        if path == "/api/page":
            wanted = parse_qs(urlsplit(target).query)["path"][0]
            return Answer(json.dumps(self.shown[wanted]).encode(), "application/json")
        if path in self.shown:
            return Answer(SHELL.encode())
        known = self.answers.get(target) or self.answers.get(path)
        return known or Answer(b"<p>no such page</p>", status=404)

    def hold(self, number: int) -> None:
        """Keep the answer to this request, counted from now on, until ``release`` is set."""
        with self._lock:
            self.reached.clear()
            self.release.clear()
            self._hold_at = sum(self.requests.values()) + number

    # --- the server ----------------------------------------------------------------------------

    @contextmanager
    def serve(self) -> Iterator[str]:
        site = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_POST(self) -> None:
                asked = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self._send(Answer(b'{"found": "' + asked[:40] + b'"}', "application/json"))

            def do_GET(self) -> None:
                self._send(site.answer(self.path))

            def _send(self, answer: Answer) -> None:
                cookies = self.headers.get("Cookie") or ""
                with site._lock:
                    site.requests[self.path] += 1
                    site.cookies[self.path] = cookies
                    held = sum(site.requests.values()) == site._hold_at
                    broken = site.requests[self.path] <= site.breaks.get(self.path, 0)
                if held:
                    site.reached.set()
                    site.release.wait(60)
                wanted = site.closed_without.get(self.path)
                if wanted is not None and wanted not in cookies:
                    answer = Answer(b"<p>members only</p>", status=403)
                self.send_response(answer.status)
                headers = {"Content-Type": answer.mime, **answer.headers}
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(answer.body)))
                self.end_headers()
                if broken or self.path in site.hangs:
                    self.wfile.write(answer.body[: len(answer.body) // 2])
                    self.wfile.flush()
                    self.close_connection = True
                    if self.path in site.hangs:
                        site.ended.wait(60)
                    return
                self.wfile.write(answer.body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        self.origin = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield self.origin
        finally:
            self.release.set()
            self.ended.set()
            server.shutdown()
            server.server_close()
