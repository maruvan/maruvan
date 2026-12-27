"""A website that the tests change between two captures, saved with ``web.site.http``.

A path names a page in the tests: ``/`` is the home page, which links to every path of
``linked``; ``/files/a.txt`` is a document and ``/parts/a.css`` a part of the pages that name it
in ``within``. The history knows the kind and the address.
"""

from __future__ import annotations

import gzip
import json
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime, parsedate_to_datetime
from hashlib import sha1
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from crawl_site import in_words
from folders_fixture import Source
from maruvan_core.checked import CHECKED

Answer = tuple[int, dict[str, str], str]
HTML = {"Content-Type": "text/html; charset=utf-8"}
PARTS = {"css": "text/css", "png": "image/png", "svg": "image/svg+xml"}


def is_document(path: str) -> bool:
    return path.startswith("/files/")


def is_part(path: str) -> bool:
    return path.startswith("/parts/")


class Website(Source):
    """``pages`` are what the site has, by path with the text; ``linked`` those that the home
    page links to; ``odd`` changes an answer, by the path."""

    strategy = "web.site.http"

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.pages: dict[str, str] = {}
        self.linked: set[str] = set()
        self.within: dict[str, str] = {}
        """HTML that a page has besides its text."""
        self.robots = ""
        self.odd: Callable[[str], Answer | None] = lambda path: None
        self.before: Callable[[str], None] = lambda path: None
        """Called before every answer."""
        self.asked: list[str] = []
        self.knows: Callable[[str], str] = lambda path: ""
        """How the site tells the versions of an address: ``etag``, ``weak`` (a weak ETag),
        ``date``, ``both`` or not at all."""
        self.versions: dict[str, tuple[str, datetime]] = {}
        """The body of every address and when it was changed."""
        self.sent: list[tuple[str, int]] = []
        """Every answer: the path and the status."""
        self._lock = threading.Lock()
        self.options = {"min_free_memory": 0, "max_retries": 0}

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        source = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                with source._lock:
                    source.before(self.path)
                    if self.path not in ("/robots.txt", "/sitemap.xml"):
                        source.asked.append(self.path)
                    status, headers, text = source.answer(self.path)
                    if status == 200:
                        status, headers = source.version(self.path, self.headers, headers, text)
                    source.sent.append((self.path, status))
                if status == 304:
                    self.send_response(status)
                    for name, value in headers.items():
                        self.send_header(name, value)
                    self.end_headers()
                    return
                body = text.encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        self.origin = f"http://127.0.0.1:{server.server_address[1]}"
        self.url = f"{self.origin}/"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield
        finally:
            server.shutdown()
            server.server_close()

    # --- the site ------------------------------------------------------------------------

    def version(
        self, path: str, asked: Any, headers: dict[str, str], text: str
    ) -> tuple[int, dict[str, str]]:
        """200 or 304 with the headers that tell the version, for the headers of a request."""
        body, changed = self.versions.get(path, ("", datetime(2024, 1, 1, tzinfo=UTC)))
        if body != text:
            changed += timedelta(minutes=1)
            self.versions[path] = text, changed
        how = self.knows(path)
        said = {}
        if how in ("etag", "weak", "both"):
            said["ETag"] = f'{"W/" * (how == "weak")}"{sha1(text.encode()).hexdigest()[:12]}"'
        if how in ("date", "both"):
            said["Last-Modified"] = format_datetime(changed, usegmt=True)
        tag, since = asked.get("If-None-Match"), asked.get("If-Modified-Since")
        if tag is not None:
            fresh = tag == said.get("ETag")
        else:
            fresh = since is not None and "Last-Modified" in said
            fresh = fresh and parsedate_to_datetime(since) >= changed
        return (304, said) if fresh else (200, {**headers, **said})

    def answer(self, path: str) -> Answer:
        if path == "/robots.txt" and self.robots:
            return 200, {"Content-Type": "text/plain"}, self.robots
        if (odd := self.odd(path)) is not None:
            return odd
        if path not in self.pages:
            return 404, HTML, "<p>no such page</p>"
        text = self.pages[path]
        if is_document(path):
            return 200, {"Content-Type": "text/plain"}, text
        if is_part(path):
            return 200, {"Content-Type": PARTS[path.rpartition(".")[2]]}, text
        links = sorted(self.linked) if path == "/" else ["/"]
        # links without a text: the home page is no other version when one is lost
        shown = "".join(f'<a href="{one}"></a>' for one in links)
        title = f"Page{in_words(path)}"
        html = (
            f"<html><head><title>{title}</title></head><body><h1>{title}</h1><p>{text}</p>"
            f"{self.within.get(path, '')}{shown}</body></html>"
        )
        return 200, HTML, html

    def put(self, *paths: str) -> None:
        """Add pages with a link from the home page."""
        for path in ("/", *paths):
            self.pages.setdefault(path, f"The text of{in_words(path)}")
            self.names["file" if is_document(path) else "page", f"{self.origin}{path}"] = path
        self.linked |= set(paths)

    def drop(self, *paths: str) -> None:
        """Delete pages; the links to them stay."""
        for path in paths:
            del self.pages[path]

    def unlink(self, *paths: str) -> None:
        self.linked -= set(paths)

    def there_now(self) -> set[str]:
        return set(self.pages)

    # --- what a capture tells --------------------------------------------------------------

    @property
    def reasons(self) -> dict[str, str]:
        path = self.capture_dir / "data" / CHECKED
        if not path.exists():
            return {}
        lines = map(json.loads, gzip.decompress(path.read_bytes()).splitlines())
        return {self.names[one["kind"], one["native_id"]]: one["reason"] for one in lines}

    def log(self, name: str) -> list[dict[str, str]]:
        """The rows of a log of the crawl, with the paths."""
        text = (self.capture_dir / "data/web/logs" / f"{name}.tsv").read_text(encoding="utf-8")
        head, *rows = (line.split("\t") for line in text.splitlines())
        found = [dict(zip(head, row, strict=True)) for row in rows]
        return [{**row, "url": row["url"].removeprefix(self.origin)} for row in found]

    def lost(self) -> set[str]:
        events = self.events()
        return events.get("gone", set()) | events.get("missing", set())


def only(paths: Iterable[str], answer: Answer) -> Callable[[str], Answer | None]:
    """The same answer for these paths."""
    named = set(paths)
    return lambda path: answer if path in named else None
