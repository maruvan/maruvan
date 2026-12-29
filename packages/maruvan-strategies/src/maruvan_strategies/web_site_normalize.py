"""The normalizer of ``web.site.http``: pages and documents from the WARC files (FR-ENT-07).

``pages.jsonl`` lists the pages in the order the crawl took them, the CDXJ index says where
their records are. Each page is read from its record and parsed as during the crawl. A
revisit record has no body: it comes from the response record with the same digest.

A crawl stopped right after it wrote a page writes it again when it goes on, so the index
may have more records of a page than the list has lines: the last ones belong to the list.

An incremental capture has revisit records of contents that earlier captures have, which its
index says (:mod:`maruvan_core.webchain`). Their pages and documents have no entity in it.

No list has the documents (ADR-0047). The index names every saved response, and
:mod:`.site_documents` says which of them are documents, in the crawl and here.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar, Literal

from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.warcread import Saved, head_at, saved_at, warc_capture_id
from maruvan_core.webchain import earlier_of

from .site_documents import document_entity, may_be_document, saved_document
from .web_page_normalize import shown_pages
from .web_site_http import HTML_TYPES, page_entity, parse_page

PAGES = "web/pages/pages.jsonl"
INDEX = "web/indexes/index.cdxj"
REVISIT = "warc/revisit"
UNCHANGED: Literal["unchanged"] = "unchanged"


class WebSiteNormalizer:
    id: ClassVar[str] = "web.site"
    version: ClassVar[str] = "1.2"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"web.site.http"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        encoding = capture.options.get("remote_encoding")
        records = _Records(capture)
        # two addresses that differ in a masked parameter only have the same native_id
        seen: Counter[str] = Counter()
        try:
            for line, page in capture.rows(PAGES):
                url = page.get("url")
                if not isinstance(url, str):
                    continue  # the header of the file
                saved = records.take(url, page.get("ts"))
                if saved == UNCHANGED:
                    continue
                if saved is None:
                    raise MaruvanError(f"data/{PAGES}, line {line}: no saved record of {url}")
                try:
                    _, parsed = parse_page(saved.captured, None if encoding == "auto" else encoding)
                    origin = _origin(capture, saved, capture.ids.of("page", url, seen[url]))
                    yield page_entity(saved.captured, parsed, **origin)
                finally:
                    saved.captured.body_path.unlink(missing_ok=True)
                seen[url] += 1
            yield from _document_entities(capture, records)
        finally:
            records.close()


class WebSiteBrowserNormalizer:
    """The normalizer of ``web.site.browser``: the text of a page is what the browser showed,
    the documents are those of ``web.site.http`` (ADR-0056)."""

    id: ClassVar[str] = "web.site.browser"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"web.site.browser"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        yield from shown_pages(capture)
        records = _Records(capture)
        try:
            yield from _document_entities(capture, records)
        finally:
            records.close()


def _document_entities(capture: CaptureReader, records: _Records) -> Iterator[dict[str, Any]]:
    for url, nth, name, saved in records.documents():
        try:
            entity_id = capture.ids.of("file", url, nth)
            yield document_entity(saved.captured, name, **_origin(capture, saved, entity_id))
        finally:
            saved.captured.body_path.unlink(missing_ok=True)


def _origin(capture: CaptureReader, saved: Saved, entity_id: str) -> dict[str, Any]:
    """What the entity of a saved response says of the capture and of its record."""
    return {
        "entity_id": entity_id,
        "project_id": capture.project_id,
        "capture_id": capture.capture_id,
        "first_seen": saved.capture_id,
        "raw_ref": capture.raw_ref(f"web/archive/{saved.file}", f"offset:{saved.offset}"),
    }


class _Records:
    """The index of the WARC files in SQLite: that of a large site does not fit in memory."""

    def __init__(self, capture: CaptureReader) -> None:
        self.capture = capture
        self.writers: dict[str, str | None] = {}
        self.db = sqlite3.connect(capture.tmp / "cdx.sqlite", isolation_level=None)
        self.db.execute("PRAGMA journal_mode = OFF")
        self.db.execute("PRAGMA synchronous = OFF")
        self.db.execute(
            "CREATE TABLE cdx (n INTEGER PRIMARY KEY, url TEXT, ts TEXT, mime TEXT, digest TEXT, "
            "file TEXT, offset INTEGER, held INTEGER, taken INTEGER DEFAULT 0)"
        )
        self.db.execute("CREATE TABLE pages (url TEXT, ts TEXT)")
        path = capture.path(INDEX)
        try:
            with path.open(encoding="utf-8") as fh:
                self.db.execute("BEGIN")
                self.db.executemany(
                    "INSERT INTO cdx (url, ts, mime, digest, file, offset, held) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    self._rows(fh),
                )
                self.db.executemany(
                    "INSERT INTO pages (url, ts) VALUES (?, ?)",
                    (
                        (page["url"], _digits(page.get("ts")))
                        for _, page in capture.rows(PAGES)
                        if isinstance(page.get("url"), str)
                    ),
                )
                self.db.execute("CREATE INDEX pages_url ON pages (url, ts)")
                self.db.execute("CREATE INDEX cdx_url ON cdx (url, ts, n)")
                self.db.execute("CREATE INDEX cdx_digest ON cdx (digest, n)")
                self.db.execute("COMMIT")
        except (OSError, ValueError, KeyError) as exc:
            self.db.close()
            raise MaruvanError(f"cannot read data/{INDEX}: {exc!r}") from None

    @staticmethod
    def _rows(lines: Iterator[str]) -> Iterator[tuple[Any, ...]]:
        for line in lines:
            if not line.strip():
                continue
            _, ts, text = line.split(" ", 2)
            data = json.loads(text)
            if "method" in data:
                continue  # the answer to a form or to a script is no document
            held = earlier_of(data) is not None
            if held or data.get("status") == "200":
                place = (data["filename"], int(data["offset"]))
                yield (data["url"], ts, data["mime"], data["digest"], *place, held)

    def take(self, url: str, when: Any) -> Saved | Literal["unchanged"] | None:
        """The next saved page of this address and time, with its body, or that an earlier
        capture has it."""
        place = (url, _digits(when))
        kinds = ", ".join("?" * (len(HTML_TYPES) + 1))
        records = self.db.execute(
            "SELECT n, mime, digest, file, offset, held, taken FROM cdx WHERE url = ? AND ts = ? "
            f"AND mime IN ({kinds}) ORDER BY n",
            (*place, REVISIT, *HTML_TYPES),
        ).fetchall()
        (listed,) = self.db.execute(
            "SELECT count(*) FROM pages WHERE url = ? AND ts = ?", place
        ).fetchone()
        row = next((record for record in records[-listed:] if not record[-1]), None)
        if row is None:
            return None
        n, mime, digest, file, offset, held, _ = row
        self.db.execute("UPDATE cdx SET taken = 1 WHERE n = ?", (n,))
        if held:
            return UNCHANGED
        return self._whole(file, offset, digest if mime == REVISIT else None)

    def documents(self) -> Iterator[tuple[str, int, str, Saved]]:
        """The saved documents by address, each content of an address once: the address, how
        many contents of it came before, the name, and the record with its body."""
        address, contents = "", set[str]()
        for url, mime, digest, file, offset in self.db.execute(
            "SELECT url, mime, digest, file, offset FROM cdx WHERE NOT held ORDER BY url, ts, n"
        ):
            if url != address:
                address, contents = url, set()
            if digest in contents or not (mime == REVISIT or may_be_document(mime)):
                continue
            path = self._warc(file)
            head = head_at(path, offset) if path is not None else None
            if head is None:
                raise MaruvanError(f"data/{INDEX}: no saved record of {url}")
            name = saved_document(head)
            if name is None:
                continue
            saved = self._whole(file, offset, digest if mime == REVISIT else None)
            if saved is None:
                raise MaruvanError(f"data/{INDEX}: no saved record of {url}")
            if not saved.captured.size:
                saved.captured.body_path.unlink(missing_ok=True)
                continue
            yield url, len(contents), name, saved
            contents.add(digest)

    def _whole(self, file: str, offset: int, repeats: str | None) -> Saved | None:
        """A record with its body; ``repeats`` is the digest of a revisit record, which has
        none of its own."""
        saved = self._read(file, offset)
        if saved is None or repeats is None:
            return saved
        body = self.db.execute(
            f"SELECT file, offset FROM cdx WHERE digest = ? AND mime != '{REVISIT}' "
            "ORDER BY n LIMIT 1",
            (repeats,),
        ).fetchone()
        original = self._read(*body) if body is not None else None
        if original is None:
            saved.captured.body_path.unlink(missing_ok=True)
            return None
        original.captured.body_path.replace(saved.captured.body_path)
        saved.captured.size = original.captured.size
        saved.captured.sha256 = original.captured.sha256
        return saved

    def _read(self, file: str, offset: int) -> Saved | None:
        path = self._warc(file)
        if path is None:
            return None
        saved = saved_at(path, offset, self.capture.tmp)
        if saved is not None:
            if file not in self.writers:
                self.writers[file] = warc_capture_id(Path(path))
            saved.capture_id = self.writers[file]
        return saved

    def _warc(self, file: str) -> Path | None:
        path = self.capture.path(f"web/archive/{file}")
        return path if path.is_file() else None

    def close(self) -> None:
        self.db.close()


def _digits(when: Any) -> str:
    """``2026-11-28T17:27:47Z`` of the list of pages as the index has it."""
    return "".join(c for c in str(when) if c.isdigit())


__all__ = ["WebSiteBrowserNormalizer", "WebSiteNormalizer"]
