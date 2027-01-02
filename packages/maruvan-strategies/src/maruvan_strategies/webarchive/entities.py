"""The pages and the documents of an imported web archive, and its normalizer (FR-ENT-07).

Both the import and :class:`WebArchiveNormalizer` read what the package has: the index, the list
of pages and the WARC files. An archive may have many records of one address. The entity is made
from the last one; the others are in the index, where a viewer finds them by their time.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, ClassVar
from urllib.parse import urldefrag, urljoin

from maruvan_core.errors import MaruvanError
from maruvan_core.http import REDIRECT_STATUSES, Captured
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.routes import at_route, route_of
from maruvan_core.warc import mask_url
from maruvan_core.warcread import Saved, head_at, saved_at
from maruvan_core.web import surt

from ..filetypes import HTML_TYPES
from ..htmlparse import ParsedPage
from ..site_documents import document_entity, may_be_document, saved_document
from ..web_site_http import page_entity, parse_page

INDEX = "web/indexes/index.cdxj"
PAGES = "web/pages/pages.jsonl"
REVISIT = "warc/revisit"
MAX_REDIRECTS = 10
MASKED = "masked"
_KNOWN_CODINGS = ("", "identity", "gzip", "x-gzip", "deflate")


@dataclass(frozen=True)
class Place:
    """A line of the index."""

    n: int
    url: str
    ts: str
    mime: str
    status: int
    digest: str
    file: str
    offset: int


class WebArchiveEntities:
    """Entities of ``data/web/``. ``unread`` tells what has none after they were read."""

    def __init__(self, capture: CaptureReader) -> None:
        self.capture = capture
        self.without_content = 0
        """Pages and documents that repeat a record which the archive does not have."""
        self.without_text = 0
        """Pages in a compression that is not read, of which nobody knows the text."""
        path = capture.tmp / "warc-entities.sqlite"
        path.unlink(missing_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode = OFF")
        self.db.execute("PRAGMA synchronous = OFF")
        self.db.execute(
            "CREATE TABLE cdx (n INTEGER PRIMARY KEY, url TEXT, key TEXT, ts TEXT, mime TEXT,"
            " status INTEGER, digest TEXT, file TEXT, offset INTEGER)"
        )
        self.db.execute(
            "CREATE TABLE pages (line INTEGER, address TEXT, ts TEXT, n INTEGER, title TEXT,"
            " text TEXT)"
        )

    def close(self) -> None:
        self.db.close()

    def read(self) -> Iterator[dict[str, Any]]:
        """Pages in the order of the list, then documents in the order of their addresses."""
        self._load()
        yield from self._pages()
        yield from self._documents()

    def _load(self) -> None:
        path = self.capture.path(INDEX)
        try:
            with path.open(encoding="utf-8") as lines:
                self.db.execute("BEGIN")
                self.db.executemany(
                    "INSERT INTO cdx (key, ts, url, mime, status, digest, file, offset)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    _rows(lines),
                )
                self.db.execute("COMMIT")
        except (OSError, ValueError, KeyError) as exc:
            raise MaruvanError(f"cannot read data/{INDEX}: {exc!r}") from None
        for column in ("url", "key", "digest"):
            self.db.execute(f"CREATE INDEX cdx_{column} ON cdx ({column}, ts)")

    # --- pages ------------------------------------------------------------------------------

    def _pages(self) -> Iterator[dict[str, Any]]:
        self.db.execute("BEGIN")
        for line, page in self.capture.rows(PAGES):
            url = page.get("url")
            if not isinstance(url, str):
                continue  # the header of the file
            first = self._at(url, _digits(page.get("ts")))
            last = self._followed(first) if first is not None else None
            if last is None or last.mime not in (*HTML_TYPES, REVISIT):
                continue  # a document, or a redirect to a page that was not saved
            self.db.execute(
                "INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?)",
                (
                    *(line, at_route(last.url, route_of(url)), last.ts, last.n),
                    *(page.get("title"), page.get("text")),
                ),
            )
        self.db.execute("COMMIT")
        self.db.execute("CREATE INDEX pages_address ON pages (address, ts, line)")
        rows = self.db.execute(
            "SELECT address, n, title, text FROM pages AS page WHERE line = (SELECT line FROM"
            " pages WHERE address = page.address ORDER BY ts DESC, line DESC LIMIT 1)"
            " ORDER BY line"
        )
        seen: dict[str, int] = {}
        for address, n, title, text in rows:
            place = self._place("n = ?", n)
            assert place is not None
            saved = self._content(place)
            if saved is None:
                self.without_content += 1
                continue
            try:
                # a type without HTML in it: a revisit record does not say it
                if saved.captured.mime not in HTML_TYPES:
                    continue
                yield self._page(address, place, saved, title, text, seen)
            finally:
                saved.captured.body_path.unlink(missing_ok=True)

    def _page(
        self,
        address: str,
        place: Place,
        saved: Saved,
        title: str | None,
        text: str | None,
        seen: dict[str, int],
    ) -> dict[str, Any]:
        if _readable(saved.captured):
            _, parsed = parse_page(saved.captured, None)
        else:
            parsed = ParsedPage()
            self.without_text += not text
        # what the browser showed, when the archive knows it
        parsed.title = title or parsed.title
        parsed.text = text or parsed.text
        saved.captured.url = address
        entity = page_entity(
            saved.captured, parsed, **self._origin("page", mask_url(address), saved, seen)
        )
        entity["extra"]["recorded_at"] = _moment(place.ts)
        return entity

    def _followed(self, place: Place) -> Place | None:
        """Where a page ended after its redirects; ``None`` when that was not saved."""
        for _ in range(MAX_REDIRECTS):
            if place.status not in REDIRECT_STATUSES:
                return place
            path = self._warc(place.file)
            head = head_at(path, place.offset) if path is not None else None
            location = head.header("location") if head is not None else None
            if not location:
                return place
            try:
                url = urldefrag(urljoin(place.url, location))[0]
            except ValueError:
                return None
            found = self._at(url, place.ts)
            if found is None or found.n == place.n:
                return None
            place = found
        return None

    # --- documents --------------------------------------------------------------------------

    def _documents(self) -> Iterator[dict[str, Any]]:
        """The last saved document of each address."""
        seen: dict[str, int] = {}
        done = ""
        rows = self.db.execute(
            "SELECT url, n, mime FROM cdx WHERE status = 200 ORDER BY url, ts DESC, n DESC"
        )
        for url, n, mime in rows:
            if url == done or not (mime == REVISIT or may_be_document(mime)):
                continue
            place = self._place("n = ?", n)
            assert place is not None
            path = self._warc(place.file)
            head = head_at(path, place.offset) if path is not None else None
            name = saved_document(head) if head is not None else None
            if name is None:
                continue
            done = url
            saved = self._content(place)
            if saved is None:
                self.without_content += 1
                continue
            try:
                if not saved.captured.size:
                    continue
                entity = document_entity(
                    saved.captured, name, **self._origin("file", mask_url(url), saved, seen)
                )
                entity["extra"]["recorded_at"] = _moment(place.ts)
                yield entity
            finally:
                saved.captured.body_path.unlink(missing_ok=True)

    # --- records ----------------------------------------------------------------------------

    def _origin(
        self, kind: str, address: str, saved: Saved, seen: dict[str, int]
    ) -> dict[str, Any]:
        """What an entity says of this capture and of the record with its content."""
        nth = 0
        if MASKED in address:  # others that differ in this parameter only have the same native_id
            nth = seen.get(address, 0)
            seen[address] = nth + 1
        return {
            "entity_id": self.capture.ids.of(kind, address, nth),
            "project_id": self.capture.project_id,
            "capture_id": self.capture.capture_id,
            "first_seen": None,
            "raw_ref": self.capture.raw_ref(f"web/archive/{saved.file}", f"offset:{saved.offset}"),
        }

    def _place(self, condition: str, *values: Any) -> Place | None:
        row = self.db.execute(
            f"SELECT n, url, ts, mime, status, digest, file, offset FROM cdx WHERE {condition}",
            values,
        ).fetchone()
        return Place(*row) if row is not None else None

    def _at(self, url: str, ts: str) -> Place | None:
        """The record of an address that is nearest to a time."""
        document = urldefrag(url)[0]
        try:
            key = surt(document)
        except ValueError:
            return None
        nearest = "ORDER BY abs(CAST(ts AS INTEGER) - CAST(? AS INTEGER)), n DESC LIMIT 1"
        return self._place(f"url = ? {nearest}", document, ts) or self._place(
            f"key = ? {nearest}", key, ts
        )

    def _content(self, place: Place) -> Saved | None:
        """The record with its body. One that repeats another has the headers of its own and the
        body of the other; ``None`` when the archive does not have that."""
        if place.mime != REVISIT:
            return self._read(place)
        path = self._warc(place.file)
        head = saved_at(path, place.offset, self.capture.tmp) if path is not None else None
        if head is None:
            return None
        head.captured.body_path.unlink(missing_ok=True)
        original = None
        if place.digest:
            original = self._place(
                f"digest = ? AND mime != '{REVISIT}' ORDER BY url != ?, n LIMIT 1",
                *(place.digest, head.refers_to or place.url),
            )
        elif head.refers_to:  # "not modified": it has no digest
            original = self._place(
                f"url = ? AND mime != '{REVISIT}' AND status = 200 AND ts <= ?"
                " ORDER BY ts DESC LIMIT 1",
                *(head.refers_to, place.ts),
            )
        saved = self._read(original) if original is not None else None
        if saved is not None:
            saved.captured.url = place.url
        return saved

    def _read(self, place: Place) -> Saved | None:
        path = self._warc(place.file)
        return saved_at(path, place.offset, self.capture.tmp) if path is not None else None

    def _warc(self, file: str) -> Any:
        path = self.capture.path(f"web/archive/{file}")
        return path if path.is_file() else None


class WebArchiveNormalizer:
    id: ClassVar[str] = "web.archive"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"import.warc", "web.site.browsertrix"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        entities = WebArchiveEntities(capture)
        try:
            yield from entities.read()
        finally:
            entities.close()


def _rows(lines: Iterator[str]) -> Iterator[tuple[Any, ...]]:
    for line in lines:
        key, ts, text = line.split(" ", 2)
        data = json.loads(text)
        if "method" in data or "status" not in data:
            continue  # the answer to a form or to a script, and a record without HTTP
        place = (data["filename"], int(data["offset"]))
        yield key, ts, data["url"], data["mime"], int(data["status"]), data["digest"], *place


def _readable(captured: Captured) -> bool:
    """Whether the body can be unpacked. Some programs unpack it and leave the header."""
    coding = (captured.header("content-encoding") or "").strip().lower()
    if coding in _KNOWN_CODINGS:
        return True
    with captured.body_path.open("rb") as body:
        return body.read(64).lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<")


def _digits(when: Any) -> str:
    """``2026-11-28T17:27:47Z`` of the list of pages as the index has it."""
    return "".join(c for c in str(when) if c.isdigit())[:14]


def _moment(ts: str) -> str:
    """The time of the index in the form of the entities."""
    return f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}T{ts[8:10]}:{ts[10:12]}:{ts[12:14]}Z"


__all__ = ["WebArchiveEntities", "WebArchiveNormalizer"]
