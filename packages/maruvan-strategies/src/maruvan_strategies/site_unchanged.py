"""What did not change on a site since the captures before (FR-VER-02, ADR-0049, item 10).

The crawl of an incremental capture asks for every page, because only the site knows whether
one changed. But its request names the version that an earlier capture has, by ``ETag`` and
``Last-Modified``, and a site that still has this version answers 304 without the content. The
crawl then goes on as if the content had come: it reads it from the earlier capture, finds the
same links and the same traps. A site that sends the content again, because it knows no
versions, costs the traffic, but the content is not saved twice.

What the capture gets for such an answer is a revisit record in the WARC file, a line of the
index that says where the content is (:mod:`maruvan_core.webchain`), and for a page or a
document a line ``same`` with the capture that has its entity.

What an earlier capture has is looked up when its address is asked for: the index of a capture
is sorted, so nothing of it is kept in memory or copied. Only the entities are read once, into
the queue of the crawl, because their file is not sorted.
"""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import sys
import zlib
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path, PurePosixPath
from typing import Any

from warcio.exceptions import ArchiveLoadFailed

from maruvan_core.context import JobContext
from maruvan_core.http import Captured
from maruvan_core.previous import Previous
from maruvan_core.wacz import INDEX, REVISIT
from maruvan_core.warc import mask_url
from maruvan_core.warcread import BodyFilter, Head, Saved, read_head, saved_at
from maruvan_core.web import index_entries, surt, warc_date_to_timestamp
from maruvan_core.webchain import earlier_of

from .file_http import modified_at
from .filetypes import HTML_TYPES
from .listed import same
from .site_documents import saved_document

AUTO = "auto"
KINDS = ("page", "file")
LOADED = "earlier_loaded"
NOT_MODIFIED = 304
SCHEMA = (
    # the entities of the captures before: the newest one of every page and document
    "CREATE TABLE IF NOT EXISTS earlier (kind TEXT, url TEXT, capture TEXT, hash TEXT, title TEXT,"
    " PRIMARY KEY (kind, url)) WITHOUT ROWID",
    # the pages and documents of this capture that have none, because they did not change
    "CREATE TABLE IF NOT EXISTS same (kind TEXT, url TEXT, capture TEXT, title TEXT, size INTEGER,"
    " created_at TEXT, PRIMARY KEY (kind, url)) WITHOUT ROWID",
)
OPENED = f"(status BETWEEN 200 AND 299 OR (status = {NOT_MODIFIED} AND record_type = 'revisit'))"
"""Of the table ``results``: the address opened. A 304 that nobody asked for says nothing."""

_ETAG = re.compile(r"[\x21-\x7e]+( [\x21-\x7e]+)*")
_HEADERS = ("content-type", "content-encoding", "content-disposition")
"""What tells one version from another besides the content: how it is read and named."""
_ANYWAY = frozenset({"accept-encoding", "origin"})
"""What an answer may depend on and a crawl never changes."""
_UNREADABLE = (OSError, EOFError, ValueError, zlib.error, ArchiveLoadFailed)


@dataclass(frozen=True)
class Earlier:
    """The version of an address that an earlier capture has."""

    capture_id: str
    web: Path
    """Its web copy."""
    records: list[dict[str, Any]]
    """For the index of this capture (:func:`~maruvan_core.webchain.earlier_line`): the record
    of the address and, when that one repeats another, the record with the content."""
    head: Captured
    """Its headers."""
    content: Head
    """The record with the content."""
    entity: tuple[str, str, str | None] | None
    """The kind, the ``content_hash`` and the title of the entity that this capture would make."""
    condition: dict[str, str] = field(default_factory=dict)
    """Headers for a request that is answered with 304 if the site still has this version."""

    @property
    def digest(self) -> str:
        return str(self.records[-1].get("digest"))


@dataclass
class Unchanged(Captured):
    """A response with the content that an earlier capture has. When the site did not send it,
    ``answer`` is what it said, and the content is that of the earlier record."""

    earlier: Earlier | None = None
    answer: Captured | None = None

    @classmethod
    def of(cls, captured: Captured, earlier: Earlier, answer: Captured | None = None) -> Unchanged:
        known = {one.name: getattr(captured, one.name) for one in fields(Captured)}
        return cls(**known, earlier=earlier, answer=answer)


def came(captured: Captured) -> Captured:
    """What the site sent: the answer itself, or the 304 that stands behind it."""
    if isinstance(captured, Unchanged) and captured.answer is not None:
        return captured.answer
    return captured


def digest_of(captured: Captured) -> str:
    """``WARC-Payload-Digest`` of a response."""
    return "sha1:" + base64.b32encode(bytes.fromhex(captured.sha1)).decode()


def load(path: Path, ctx: JobContext, encoding: str | None) -> int:
    """Note in the queue at ``path`` which pages and documents the captures before have. It
    runs in a thread with a connection of its own; a resumed crawl has them already. How many
    there are.

    ``encoding`` is that of the project: a capture that read its pages in another one has other
    texts of them, so its pages are saved again."""
    readable = {
        one.capture_id for one in ctx.previous.chain if _encoding(one.folder) == (encoding or AUTO)
    }
    count = 0
    with closing(sqlite3.connect(path, isolation_level=None, timeout=60)) as db:
        if db.execute("SELECT 1 FROM meta WHERE key = ?", (LOADED,)).fetchone():
            return 0
        db.execute("BEGIN IMMEDIATE")  # a run that is killed meanwhile leaves nothing
        try:
            for capture, entity, _ in ctx.previous.saved(KINDS):
                kind, content = str(entity["kind"]), entity.get("content_hash")
                if kind == "page" and capture not in readable:
                    content = None
                # the newest version is the one to compare with, whatever came before it
                db.execute(
                    "INSERT OR IGNORE INTO earlier VALUES (?, ?, ?, ?, ?)",
                    (kind, str(entity.get("native_id")), capture, content, entity.get("title")),
                )
                count += 1
        except _UNREADABLE as exc:
            # what was read is right; what is not known is saved again
            ctx.events.warning(f"an earlier capture cannot be read to its end: {exc}")
        db.execute("INSERT INTO meta (key, value) VALUES (?, 'true')", (LOADED,))
        db.execute("COMMIT")
    return count


def _encoding(capture: Path) -> str:
    """How a capture was told to read its pages."""
    try:
        manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
        return str((manifest["strategy"].get("options") or {}).get("remote_encoding") or AUTO)
    except (OSError, ValueError, KeyError, AttributeError):
        return ""


class EarlierSite:
    """What the captures before have of a site, by address."""

    def __init__(
        self, previous: Previous, db: sqlite3.Connection, tmp: Path, *, entities: bool = True
    ) -> None:
        """Without ``entities`` the pages have none, in this capture and in those before."""
        self._entities = entities
        self._webs = {one.capture_id: one.folder / "data" / "web" for one in previous.chain}
        self._db = db
        self._tmp = tmp

    def find(self, url: str, as_page: bool) -> Earlier | None:
        """The version of ``url`` that the newest capture with one has. ``None`` when there is
        none that this capture may refer to: the answer is saved whole then.

        ``as_page``: a page of the site is asked for, not a part of one, so it needs an entity.
        """
        if mask_url(url) != url:
            return None  # the captures do not know which secret their address had
        try:
            key = surt(url)
            for capture_id, web in self._webs.items():
                found = None
                for entry in index_entries(web / INDEX, key) if (web / INDEX).is_file() else ():
                    if entry.get("url") == url and _opened(entry):
                        found = entry
                if found is not None:
                    return self._version(capture_id, web, found, as_page)
        except _UNREADABLE:
            pass  # saved again
        return None

    def _version(
        self, capture_id: str, web: Path, entry: dict[str, Any], as_page: bool
    ) -> Earlier | None:
        newest = _head(web, entry)
        if newest is None:
            return None
        if (told := earlier_of(entry)) is not None:  # it did not change by that capture either
            capture_id, records = told
            if capture_id not in self._webs:
                return None
            web = self._webs[capture_id]
        else:
            records = [_with_time(entry, newest)]
            if entry.get("mime") == REVISIT:
                original = _original(web, newest.refers_to, str(entry.get("digest")))
                if original is None:
                    return None
                records.append(original)
        own = _head(web, records[0])
        content = _head(web, records[-1])
        if own is None or content is None:
            return None
        if any(one.captured.status != 200 or one.captured.truncated for one in (own, content)):
            return None
        kind = _kind(own.captured, as_page) if self._entities else None
        entity = None
        if kind is not None:
            row = self._db.execute(
                "SELECT hash, title FROM earlier WHERE kind = ? AND url = ? AND capture = ?",
                (kind, entry["url"], capture_id),
            ).fetchone()
            if row is None or row[0] is None:
                return None
            entity = kind, str(row[0]), row[1]
        return Earlier(
            *(capture_id, web, records, own.captured, content, entity),
            condition=condition_of(own.captured, newest.captured),
        )

    def restore(self, earlier: Earlier, answer: Captured, max_bytes: int) -> Unchanged | None:
        """The response that a 304 stands for, with the content of the earlier capture. ``None``
        when that cannot be read, or is larger than the project saves now: the site has to send
        it."""
        record = earlier.records[-1]
        path = earlier.web / "archive" / str(record["filename"])
        try:
            saved = saved_at(path, int(record["offset"]), self._tmp)
        except _UNREADABLE:
            saved = None
        if saved is None:
            return None
        body = saved.captured
        if body.size > max_bytes or not _is_content(earlier, body):
            body.body_path.unlink(missing_ok=True)
            return None
        answer.body_path.unlink(missing_ok=True)
        # an answer 304 has what changed in the headers since
        changed = answer.header("last-modified")
        headers = [
            (name, changed if changed and name.lower() == "last-modified" else value)
            for name, value in earlier.head.response_headers
        ]
        whole = replace(
            answer,
            status=200,
            reason=earlier.head.reason,
            response_headers=headers,
            body_path=body.body_path,
            size=body.size,
            sha1=body.sha1,
            sha256=body.sha256,
        )
        return Unchanged.of(whole, earlier, answer)

    def body_of(self, saved: Saved, wanted: BodyFilter) -> Captured | None:
        """The content of a revisit record of this capture that an earlier one has, for a crawl
        that reads its saved pages again. ``wanted`` says of which records."""
        url = saved.captured.url
        earlier = self.find(url, as_page=False)
        if (
            earlier is None
            or earlier.digest != saved.digest
            or not wanted(url, earlier.head.status, earlier.head.mime)
        ):
            return None
        return self.restore(earlier, saved.captured, max_bytes=sys.maxsize)


def same_content(earlier: Earlier, captured: Captured) -> bool:
    """Whether a response that the site sent whole is the version that an earlier capture has.
    With another type, encoding or name the same bytes are another version."""
    if captured.status != 200 or captured.truncated or not captured.size:
        return False
    if any(captured.header(name) != earlier.head.header(name) for name in _HEADERS):
        return False
    if digest_of(captured) != earlier.digest or not _is_content(earlier, captured):
        return False
    kind, _, title = earlier.entity or (None, None, None)
    return kind != "file" or saved_document(captured) == title


def _is_content(earlier: Earlier, body: Captured) -> bool:
    known = earlier.entity[1] if earlier.entity is not None else f"sha256:{body.sha256}"
    return digest_of(body) == earlier.digest and known == f"sha256:{body.sha256}"


def _opened(entry: dict[str, Any]) -> bool:
    """A line of the index about a content, which the capture has or an earlier one."""
    if "method" in entry:
        return False
    return entry.get("status") == "200" or earlier_of(entry) is not None


def _head(web: Path, entry: dict[str, Any]) -> Head | None:
    name = str(entry.get("filename"))
    if PurePosixPath(name).name != name:
        return None
    return read_head(web / "archive" / name, int(entry["offset"]))


def _with_time(entry: dict[str, Any], head: Head) -> dict[str, Any]:
    return {"timestamp": warc_date_to_timestamp(head.date), **entry}


def _original(web: Path, url: str, digest: str) -> dict[str, Any] | None:
    """The line of the response that a revisit of the same capture repeats."""
    for entry in index_entries(web / INDEX, surt(url)):
        if entry.get("digest") == digest and entry.get("mime") != REVISIT:
            head = _head(web, entry)
            return _with_time(entry, head) if head is not None else None
    return None


def _kind(captured: Captured, as_page: bool) -> str | None:
    """What entity a response has in the capture that saves it, if any."""
    if as_page and captured.mime in HTML_TYPES:
        return "page"
    return "file" if saved_document(captured) is not None else None


def condition_of(saved: Captured, newest: Captured) -> dict[str, str]:
    """The headers that name the version (RFC 9110, 13.1). ``newest`` is the last answer about
    it, which may have a newer ``ETag`` for the same content."""
    asked = {}
    tag = newest.header("etag") or saved.header("etag")
    if tag and _ETAG.fullmatch(tag):
        asked["If-None-Match"] = tag
    dated = newest if newest.header("last-modified") else saved
    changed = dated.header("last-modified")
    first, last = _time(changed), _time(dated.header("date"))
    # a page may change twice in a second, and a date says nothing of what else an answer
    # depends on, such as the language
    settled = first is not None and last is not None and last - first >= timedelta(seconds=1)
    varies = {name.strip().lower() for name in (saved.header("vary") or "").split(",")} - {""}
    if changed and settled and varies <= _ANYWAY:
        asked["If-Modified-Since"] = changed
    return asked


def _time(value: str | None) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(value or "")
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def add(db: sqlite3.Connection, kind: str, captured: Unchanged, title: str | None) -> None:
    """Note that a page or a document has no entity in this capture, because it is the same."""
    assert captured.earlier is not None
    changed = modified_at(captured.header("last-modified")) if kind == "file" else None
    db.execute(
        "INSERT OR REPLACE INTO same VALUES (?, ?, ?, ?, ?, ?)",
        (
            *(kind, mask_url(captured.url), captured.earlier.capture_id, title),
            *(captured.size if kind == "file" else None, changed),
        ),
    )


def lines(db: sqlite3.Connection) -> Iterator[dict[str, Any]]:
    """The lines about them for ``checked.jsonl.gz``, one by one."""
    for kind, url, capture, title, size, created in db.execute(
        "SELECT kind, url, capture, title, size, created_at FROM same ORDER BY kind, url"
    ):
        about = {"title": title, "url": url, "size": size, "created_at": created}
        yield same(kind, url, capture, None, **about)


__all__ = [
    "NOT_MODIFIED",
    "OPENED",
    "SCHEMA",
    "Earlier",
    "EarlierSite",
    "Unchanged",
    "add",
    "came",
    "condition_of",
    "digest_of",
    "lines",
    "load",
    "same_content",
]
