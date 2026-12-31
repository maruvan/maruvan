"""Shared parts of the wiki strategies (strategy catalog, section 1.10).

A wiki capture asks the API of the engine for the list of pages, saves the revisions of
each page and the uploaded files. Every API exchange is recorded in
``data/api/api-*.warc.gz`` (FR-REC-01). Results go to ``data/wiki/``:

- ``site.json``: what the API says about the wiki (name, version, namespaces or spaces);
- ``pages.jsonl``: one line per page;
- ``revisions.jsonl.gz``: one line per saved revision, with its source text;
- ``files.jsonl``: one line per file; the files themselves are in ``data/files/``.

The state of a capture is kept in ``.tmp/wiki.sqlite``: an interrupted capture continues
with the pages and files that are not saved yet (FR-JOB-06).

An incremental capture has only the pages and files that are new or changed (FR-VER-02): the
engine asks what tells the version of a page before it asks for its history, and
:meth:`WikiCapture.unchanged` finds the capture that has it (:mod:`.unchanged`).
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import sqlite3
import time
from collections import Counter
from collections.abc import AsyncIterator, Collection, Iterable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar, Final, Literal
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ByteSize, ConfigDict, Field, ValidationError

from maruvan_core.checked import GONE, LISTING, PART
from maruvan_core.context import JobContext
from maruvan_core.errors import (
    AccessDenied,
    Blocked,
    ConnectionLost,
    MaruvanError,
    StorageUnavailable,
    Unavailable,
    Unreachable,
)
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import REDIRECT_STATUSES, Captured, describe_error
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import ResourceCandidate, RunOutput
from maruvan_core.units import parse_duration
from maruvan_core.warc import mask_url, response_header_fields

from ..file_http import safe_filename, store_body
from ..htmlparse import parse_html
from ..listed import MOST_BRANCHES, PARTLY_READ, present, same
from ..payload import PayloadPolicy, choose_policy
from ..site_unchanged import NOT_MODIFIED, condition_of
from .entities import wiki_entities
from .unchanged import LOADED, Earlier, EarlierWiki, is_same_page, load, tells_version

MAX_RESPONSE_BYTES = 256_000_000
MAX_REDIRECTS = 5
MAX_FAILURES = 5
"""Consecutive failed requests after which the capture stops as partial."""
DEFAULT_RPS = 2.0
DELETED = "deleted after listing"
"""Why a page has no entity: the wiki answered that it does not have it any more."""
NOT_FOUND = "not_found"
"""HTTP 404 for a page that the list of the same wiki names: it may be closed, or deleted."""
NOT_THERE = ("failed:http_404", "failed:http_410")
"""Status of a file."""
SAME: Final = "same"
"""State of a page or a file that an earlier capture has."""
READ = ("done", SAME)
"""States of what this capture has, by itself or through an earlier one."""


class WikiOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    history: bool = Field(
        default=True, description="Save every revision of each page; false: only the current one."
    )
    max_revisions: int = Field(
        default=0, ge=0, description="Newest revisions saved per page; 0 means all."
    )
    files: bool = Field(
        default=True, description="Download uploaded files: images, media, attachments."
    )
    max_file_bytes: ByteSize = Field(
        default=ByteSize(500_000_000),
        description="Larger files are listed in files.jsonl but not downloaded.",
    )
    payload_policy: PayloadPolicy = Field(
        default="auto",
        description=(
            "Where file bodies go: files/ and WARC (both), only one of them, or auto: "
            "both up to payload_threshold, files-only above it and for a file that an earlier "
            "capture has too (FR-REC-04, FR-STO-07)."
        ),
    )
    payload_threshold: ByteSize = Field(default=ByteSize(100_000_000))
    max_pages: int = Field(default=10_000, ge=1)
    max_bytes: ByteSize = Field(
        default=ByteSize(5_000_000_000), description="Bytes received from the API and files."
    )
    max_duration: str = Field(default="12h", pattern=r"^[0-9]+(s|m|h|d)$")


class WikiError(MaruvanError):
    """The API answered, but not as expected: an error code or a response that is not JSON. It
    would answer the same again; a failure of the server that may pass is no such error."""


NOT_GIVEN: Final = (AccessDenied, Unavailable, WikiError)
"""What a wiki answers when it does not give a page or a list, now or later."""


# --- HTTP ---------------------------------------------------------------------------------


@dataclass
class Response:
    url: str
    status: int
    headers: list[tuple[str, str]]
    body: bytes

    def header(self, name: str) -> str | None:
        lower = name.lower()
        return next((v for k, v in self.headers if k.lower() == lower), None)

    @property
    def text(self) -> str:
        content_type = self.header("content-type") or ""
        charset = "utf-8"
        if "charset=" in content_type:
            charset = content_type.split("charset=", 1)[1].split(";", 1)[0].strip() or charset
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")

    @property
    def is_json(self) -> bool:
        try:
            return isinstance(json.loads(self.body), dict | list)
        except ValueError:
            return False

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError as exc:
            snippet = self.body[:80].decode("utf-8", errors="replace")
            raise WikiError(f"{self.url}: the answer is not JSON: {snippet!r}") from exc


def with_params(url: str, params: dict[str, Any] | None) -> str:
    if not params:
        return url
    parts = urlsplit(url)
    query = urlencode(
        {k: v for k, v in params.items() if v is not None}, safe="|:", quote_via=quote
    )
    if parts.query:
        query = f"{parts.query}&{query}"
    return urlunsplit(parts._replace(query=query))


class WikiRefused(AccessDenied):
    """HTTP 403 or 451 that is not an answer of the wiki API (FR-JOB-15).

    One page or list closed like this is a missing right, as with other
    :class:`AccessDenied`. At the start of a capture it is a refusal of the whole site:
    :meth:`WikiCapture.find_wiki` reports a block then.
    """

    def __init__(self, url: str, status: int) -> None:
        super().__init__(f"HTTP {status} for {url}: the server refuses the request")
        self.url = url
        self.status = status


def raise_for_status(response: Response) -> None:
    status = response.status
    if status < 400:
        return
    if status == 451 or (status == 403 and not response.is_json):
        raise WikiRefused(response.url, status)
    if status in (401, 403):
        raise AccessDenied(f"HTTP {status} for {response.url}: the API needs access rights")
    if status in (404, 410):
        raise Unavailable(f"HTTP {status} for {response.url}: not found")
    if status == 429:
        raise Blocked(f"HTTP 429 for {response.url}: the wiki limits requests; try later")
    if status < 500 and status != 408:  # a timeout may pass, as an error of the server
        raise WikiError(f"HTTP {status} for {response.url}")
    raise MaruvanError(f"HTTP {status} for {response.url}")


class WikiApi:
    """API calls of a wiki capture: one at a time, paced, every exchange recorded in WARC."""

    def __init__(self, ctx: JobContext, *, rps: float = DEFAULT_RPS) -> None:
        self.ctx = ctx
        self.interval = 1.0 / rps if rps > 0 else 0.0
        self.bytes = 0
        self.requests = 0

    async def _turn(self, url: str) -> None:
        """The turn of the host of ``url``, shared with all of Maruvan (FR-NET-15)."""
        await self.ctx.pace(url, self.interval)

    async def _capture(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        max_bytes: int = MAX_RESPONSE_BYTES,
    ) -> Captured:
        await self._turn(url)
        captured = await self.ctx.http.capture(
            url, method=method, content=body, headers=headers, max_bytes=max_bytes
        )
        self.requests += 1
        self.bytes += captured.size
        return captured

    def record(self, captured: Captured) -> None:
        recorder = self.ctx.recorder
        if recorder is None:  # --dry-run
            return
        with captured.body_path.open("rb") as payload:
            recorder.write_exchange(
                method=captured.method,
                url=captured.url,
                request_headers=captured.request_headers,
                status=captured.status,
                reason=captured.reason,
                http_version=captured.http_version,
                response_headers=captured.response_headers,
                payload=payload,
                payload_length=captured.size,
                truncated=captured.truncated,
                ip_address=captured.ip,
                request_body=captured.request_body,
            )

    async def request(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        """One API call, following redirects. Any status is returned."""
        target = with_params(url, params)
        for _ in range(MAX_REDIRECTS + 1):
            captured = await self._capture(target, method=method, body=body, headers=headers)
            try:
                self.record(captured)
                data = captured.body_path.read_bytes()
            finally:
                captured.body_path.unlink(missing_ok=True)
            location = captured.location
            if captured.status in REDIRECT_STATUSES and location:
                target = location
                continue
            if captured.truncated:
                raise WikiError(f"{target}: the answer is larger than {MAX_RESPONSE_BYTES} bytes")
            return Response(captured.url, captured.status, captured.response_headers, data)
        raise WikiError(f"too many redirects starting at {url}")

    async def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        response = await self.request(url, params, headers={"Accept": "application/json"})
        raise_for_status(response)
        return response.json()

    async def post_json(self, url: str, payload: Any) -> Any:
        response = await self.request(
            url,
            method="POST",
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        raise_for_status(response)
        return response.json()

    async def download(
        self,
        url: str,
        package: PackageWriter,
        relpath: str,
        *,
        max_bytes: int,
        policy: PayloadPolicy,
        threshold: int,
        earlier: Earlier | None = None,
    ) -> dict[str, Any]:
        """Save a file into ``data/<relpath>``; the WARC follows the payload policy (FR-REC-04).

        ``earlier`` is the version that an earlier capture has. When it is still the one of the
        wiki, the status is ``same``, and nothing is saved but the exchange."""
        target = url
        condition = earlier.fields["validators"] if earlier is not None else None
        for _ in range(MAX_REDIRECTS + 1):
            captured = await self._capture(target, headers=condition or None, max_bytes=max_bytes)
            location = captured.location
            if captured.status in REDIRECT_STATUSES and location:
                try:
                    self.record(captured)
                finally:
                    captured.body_path.unlink(missing_ok=True)
                target = location
                continue
            break
        else:
            return {"status": "failed:redirects"}
        try:
            if captured.status != 200:
                self.record(captured)
                if condition and captured.status == NOT_MODIFIED:
                    return {"status": SAME}
                return {"status": f"failed:http_{captured.status}"}
            if captured.truncated:
                return {"status": "skipped:too_large"}  # only a part was read: not recorded
            chosen = choose_policy(package, policy, threshold, captured.size, captured.sha256)
            mime = captured.mime or None
            result: dict[str, Any] = {
                "status": "saved",
                "url": mask_url(captured.url),  # a signed redirect target carries a token
                "mime": mime,
                "size": captured.size,
                "sha256": captured.sha256,
                "sha1": captured.sha1,
                "payload_policy": chosen,
                "validators": condition_of(captured, captured),
            }
            path, sha256, size = None, captured.sha256, captured.size
            if chosen in ("both", "files-only"):
                sha256, size = store_body(package, relpath, captured)
                path = package.path(relpath)
            if earlier is not None and earlier.has_content(sha256, mime):
                if path is not None:
                    path.unlink()
                self._record_without_body(captured, "payload-stored-in", earlier.capture)
                return {"status": SAME, "validators": result["validators"]}
            if path is not None:
                if sha256 != captured.sha256:  # the body came with a content coding
                    result["sha1"] = _sha1_file(path)
                result.update(path=f"data/{relpath}", sha256=sha256, size=size)
                package.register(relpath, "file", mime, sha256=sha256)
            if chosen in ("both", "warc-only"):
                self.record(captured)
            else:
                self._record_without_body(captured, "payload-stored-at", f"data/{relpath}")
            return result
        finally:
            captured.body_path.unlink(missing_ok=True)

    def _record_without_body(self, captured: Captured, where: str, place: str) -> None:
        """The exchange of a file whose content is not in the WARC (FR-REC-04)."""
        recorder = self.ctx.recorder
        if recorder is None:
            return
        recorder.write_request_and_metadata(
            method="GET",
            url=captured.url,
            request_headers=captured.request_headers,
            fields=[
                ("response-status", f"{captured.status} {captured.reason}"),
                *response_header_fields(captured.response_headers, recorder.masked_headers),
                ("payload-sha256", captured.sha256),
                *([("server-ip-address", captured.ip)] if captured.ip else []),
                ("payload-length", captured.size),
                (where, place),
            ],
        )


def _sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# --- state ----------------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    info TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued',
    reason TEXT,
    data TEXT
);
CREATE TABLE IF NOT EXISTS revisions (
    page TEXT NOT NULL,
    ord INTEGER NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (page, ord)
);
CREATE TABLE IF NOT EXISTS files (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    page TEXT,
    info TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued',
    path TEXT,
    data TEXT
);
CREATE TABLE IF NOT EXISTS paths (lower TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS same (
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    capture TEXT NOT NULL,
    about TEXT NOT NULL,
    PRIMARY KEY (kind, key)
) WITHOUT ROWID;
"""


@dataclass
class PageItem:
    key: str
    title: str
    info: dict[str, Any]


@dataclass
class FileItem:
    key: str
    page: str | None
    info: dict[str, Any]
    path: str | None


@dataclass
class PageResult:
    """A captured page: its row for ``pages.jsonl``, its revisions, oldest first, and files."""

    key: str
    row: dict[str, Any]
    revisions: list[dict[str, Any]] = field(default_factory=list)
    files: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    """Attachments found with the page: ``(key, info)``; ``info`` has at least ``url``."""
    state: Literal["done", "same", "missing", "failed"] = "done"
    reason: str | None = None
    """Why there is no page; of a saved one ``PARTLY_READ`` when its list of files was not
    read as a whole."""
    earlier: Earlier | None = None
    """Of a page that is the ``same``: the version that an earlier capture has."""


@dataclass
class Listing:
    """Whether a list of a wiki was read as a whole: every answer was understood, and the last
    one said that there is no more. Only such a list tells what is gone (FR-VER-05)."""

    whole: bool = True

    def doubt(self) -> None:
        self.whole = False


class WikiState:
    """Pages, revisions and files of a capture in SQLite: survives an interruption."""

    def __init__(self, path: Path) -> None:
        self.resumed = path.exists()
        self.db = sqlite3.connect(path)
        self.db.executescript(_SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def get(self, key: str) -> Any:
        row = self.db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key: str, value: Any) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self.db.commit()

    # pages

    def add_page(self, key: str, title: str, info: dict[str, Any] | None = None) -> bool:
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO pages (key, title, info) VALUES (?, ?, ?)",
            (key, title, json.dumps(info or {}, ensure_ascii=False)),
        )
        return cursor.rowcount > 0

    def commit(self) -> None:
        self.db.commit()

    def comparable_pages(self, after: int, limit: int) -> list[tuple[int, PageItem]]:
        """Queued pages that an earlier capture has, with their place in the queue."""
        rows = self.db.execute(
            "SELECT p.seq, p.key, p.title, p.info FROM pages p JOIN earlier e "
            "ON e.kind = 'page' AND e.key = p.key AND e.fields IS NOT NULL "
            "WHERE p.state = 'queued' AND p.seq > ? ORDER BY p.seq LIMIT ?",
            (after, limit),
        ).fetchall()
        return [(int(n), PageItem(k, t, json.loads(i))) for n, k, t, i in rows]

    def pending_pages(self, limit: int) -> list[PageItem]:
        rows = self.db.execute(
            "SELECT key, title, info FROM pages WHERE state = 'queued' ORDER BY seq LIMIT ?",
            (limit,),
        ).fetchall()
        return [PageItem(k, t, json.loads(i)) for k, t, i in rows]

    def finish_page(self, result: PageResult) -> None:
        with self.db:
            self._finish_page(result)

    def finish_pages(self, results: list[PageResult]) -> None:
        with self.db:
            for result in results:
                self._finish_page(result)

    def _finish_page(self, result: PageResult) -> None:
        if result.earlier is not None:
            self._keep("page", result.key, result.earlier)
            self.db.execute(
                "UPDATE pages SET state = ?, reason = ? WHERE key = ?",
                (SAME, result.reason, result.key),
            )
        else:
            self.db.execute("DELETE FROM revisions WHERE page = ?", (result.key,))
            self.db.executemany(
                "INSERT INTO revisions (page, ord, data) VALUES (?, ?, ?)",
                [
                    (result.key, n, json.dumps(rev, ensure_ascii=False))
                    for n, rev in enumerate(result.revisions)
                ],
            )
            self.db.execute(
                "UPDATE pages SET state = ?, reason = ?, data = ? WHERE key = ?",
                (
                    result.state,
                    result.reason,
                    json.dumps(result.row, ensure_ascii=False),
                    result.key,
                ),
            )
        for key, info in result.files:
            self.db.execute(
                "INSERT OR IGNORE INTO files (key, page, info) VALUES (?, ?, ?)",
                (key, result.key, json.dumps(info, ensure_ascii=False)),
            )

    def _keep(self, kind: str, key: str, earlier: Earlier) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO same (kind, key, capture, about) VALUES (?, ?, ?, ?)",
            (kind, key, earlier.capture, json.dumps(earlier.about, ensure_ascii=False)),
        )

    def fail_page(self, key: str, reason: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE pages SET state = 'failed', reason = ? WHERE key = ?", (reason, key)
            )

    def count_pages(self, state: str | None = None) -> int:
        if state is None:
            row = self.db.execute("SELECT COUNT(*) FROM pages").fetchone()
        else:
            row = self.db.execute("SELECT COUNT(*) FROM pages WHERE state = ?", (state,)).fetchone()
        return int(row[0])

    def count_read_pages(self) -> int:
        """The pages that this capture has, by itself or through an earlier one."""
        return sum(self.count_pages(state) for state in READ)

    def page_states(self) -> Counter[str]:
        return Counter(
            {
                str(s): int(n)
                for s, n in self.db.execute("SELECT state, COUNT(*) FROM pages GROUP BY state")
            }
        )

    def page_rows(self) -> Iterator[tuple[str, dict[str, Any]]]:
        for key, data in self.db.execute(
            "SELECT key, data FROM pages WHERE data IS NOT NULL ORDER BY seq"
        ):
            yield str(key), json.loads(data)

    def revisions(self, page: str) -> list[dict[str, Any]]:
        return [
            json.loads(data)
            for (data,) in self.db.execute(
                "SELECT data FROM revisions WHERE page = ? ORDER BY ord", (page,)
            )
        ]

    def failed_pages(self, limit: int = 100) -> list[dict[str, str]]:
        return [
            {"page": str(title), "reason": str(reason)}
            for title, reason in self.db.execute(
                "SELECT title, reason FROM pages WHERE state = 'failed' ORDER BY seq LIMIT ?",
                (limit,),
            )
        ]

    # files

    def add_file(self, key: str, info: dict[str, Any], page: str | None = None) -> bool:
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO files (key, page, info) VALUES (?, ?, ?)",
            (key, page, json.dumps(info, ensure_ascii=False)),
        )
        return cursor.rowcount > 0

    def file_listed(self, key: str) -> None:
        """A list of the wiki has a file that so far only the text of a page named."""
        self.db.execute(
            "UPDATE files SET info = json_remove(info, '$.only_linked') WHERE key = ?", (key,)
        )

    def files_left(self) -> Iterator[tuple[str, str | None, bool, str | None]]:
        """Files without an entity: ``(key, page, only_linked, status)``, no status for one
        that was not asked for."""
        for key, page, info, data in self.db.execute(
            f"SELECT key, page, info, data FROM files WHERE state NOT IN {READ} ORDER BY seq"
        ):
            status = str(json.loads(data)["status"]) if data else None
            yield str(key), page, bool(json.loads(info).get("only_linked")), status

    def pages_left(self) -> Iterator[tuple[str, str, str | None]]:
        """Pages without an entity: ``(key, state, reason)``."""
        yield from self.db.execute(
            f"SELECT key, state, reason FROM pages WHERE state NOT IN {READ} ORDER BY seq"
        )

    def queue_refused(self) -> None:
        """Queue the pages again that the wiki did not give. One that it says is deleted stays."""
        with self.db:
            self.db.execute(
                "UPDATE pages SET state = 'queued', reason = NULL, data = NULL "
                "WHERE state = 'failed' OR (state = 'missing' AND reason != ?)",
                (DELETED,),
            )

    def unchanged(self) -> Iterator[tuple[str, str, str, str | None, dict[str, Any]]]:
        """What an earlier capture has: ``(kind, key, capture, page of a file, about)``."""
        for kind, table, page in (("page", "pages", "NULL"), ("file", "files", "o.page")):
            for key, capture, of, about in self.db.execute(
                f"SELECT o.key, s.capture, {page}, s.about FROM {table} o "
                "JOIN same s ON s.kind = ? AND s.key = o.key ORDER BY o.seq",
                (kind,),
            ):
                yield kind, str(key), str(capture), of, json.loads(about)

    def holder_of(self, page: str) -> str | None:
        """The capture that has a page which did not change."""
        row = self.db.execute(
            "SELECT capture FROM same WHERE kind = 'page' AND key = ?", (page,)
        ).fetchone()
        return str(row[0]) if row is not None else None

    def page_ends(self) -> dict[str, tuple[str, str | None]]:
        """The state and the reason of every page."""
        rows = self.db.execute("SELECT key, state, reason FROM pages")
        return {str(key): (str(state), reason) for key, state, reason in rows}

    def last_pages(self, limit: int) -> list[str]:
        """The pages that were read last."""
        rows = self.db.execute(
            f"SELECT key FROM pages WHERE state IN {READ} ORDER BY seq DESC LIMIT ?", (limit,)
        )
        return [str(key) for (key,) in rows]

    def listed_files(self) -> dict[str, dict[str, str]]:
        """The names of the files that the pages have: ``{page: {key: name}}``."""
        found: dict[str, dict[str, str]] = {}
        for key, page, info in self.db.execute(
            "SELECT key, page, info FROM files WHERE page IS NOT NULL"
        ):
            found.setdefault(str(page), {})[str(key)] = str(json.loads(info).get("name") or "")
        return found

    def pages_with_unread_files(self) -> list[str]:
        return [
            str(key)
            for (key,) in self.db.execute(
                f"SELECT key FROM pages WHERE state NOT IN {READ} OR reason = ?", (PARTLY_READ,)
            )
        ]

    def pending_files(self, limit: int) -> list[FileItem]:
        return [item for _, item in self.queued_files(0, limit)]

    def queued_files(self, after: int, limit: int) -> list[tuple[int, FileItem]]:
        """Files that were not asked for, with their place in the queue."""
        rows = self.db.execute(
            "SELECT seq, key, page, info, path FROM files WHERE state = 'queued' AND seq > ? "
            "ORDER BY seq LIMIT ?",
            (after, limit),
        ).fetchall()
        return [(int(n), FileItem(k, p, json.loads(i), path)) for n, k, p, i, path in rows]

    def keep_files(self, found: list[tuple[str, Earlier]]) -> None:
        """These files are in earlier captures."""
        with self.db:
            for key, earlier in found:
                self._keep("file", key, earlier)
                self.db.execute("UPDATE files SET state = ? WHERE key = ?", (SAME, key))

    def allocate_path(self, key: str, relpath: str) -> str:
        """A unique path for a file; the same on a resumed capture, unique ignoring case."""
        row = self.db.execute("SELECT path FROM files WHERE key = ?", (key,)).fetchone()
        if row and row[0]:
            return str(row[0])
        pure = PurePosixPath(relpath)
        stem, suffix = pure.stem, pure.suffix
        if len(suffix) > 12 or " " in suffix:
            stem, suffix = pure.name, ""
        candidate, counter = relpath, 1
        while self.db.execute(
            "SELECT 1 FROM paths WHERE lower = ?", (candidate.lower(),)
        ).fetchone():
            candidate = str(pure.with_name(f"{stem}-{counter}{suffix}"))
            counter += 1
        with self.db:
            self.db.execute("INSERT INTO paths (lower) VALUES (?)", (candidate.lower(),))
            self.db.execute("UPDATE files SET path = ? WHERE key = ?", (candidate, key))
        return candidate

    def finish_file(self, key: str, row: dict[str, Any], state: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE files SET state = ?, data = ? WHERE key = ?",
                (state, json.dumps(row, ensure_ascii=False), key),
            )

    def count_files(self, state: str | None = None) -> int:
        if state is None:
            row = self.db.execute("SELECT COUNT(*) FROM files").fetchone()
        else:
            row = self.db.execute("SELECT COUNT(*) FROM files WHERE state = ?", (state,)).fetchone()
        return int(row[0])

    def file_rows(self) -> Iterator[tuple[str, str | None, dict[str, Any]]]:
        for key, page, data in self.db.execute(
            "SELECT key, page, data FROM files WHERE data IS NOT NULL ORDER BY seq"
        ):
            yield str(key), page, json.loads(data)


# --- capture --------------------------------------------------------------------------------


def file_path(*segments: str) -> str:
    """``files/<segments>`` with every segment made safe (FR-STO-12)."""
    safe = [safe_filename(s) for s in segments if s and s not in (".", "..")]
    return "/".join(["files", *safe]) if safe else "files/file"


def plain_text(html: str) -> str:
    return parse_html(html, "about:blank").text


class WikiCapture:
    """The common course of a wiki capture; an engine fills in the hooks."""

    platform: ClassVar[str] = "wiki"
    page_batch: int = 1
    """Pages handed to :meth:`capture_pages` at once."""
    text_format: ClassVar[str] = "text"
    """How the source of a revision is written: ``wikitext``, ``markdown``, ``html``…"""
    attachments: ClassVar[bool] = False
    """Files belong to pages, and each page has a list of its own."""
    check_batch: ClassVar[int] = 0
    """Pages handed to :meth:`find_unchanged` at once; 0: the engine compares each page itself."""
    page_options: ClassVar[tuple[str, ...]] = ("history", "max_revisions")
    """The options that change what is saved of a page and cannot be seen in its entity: a capture
    with others has nothing that an incremental one may refer to."""

    def __init__(self, ctx: JobContext, candidate: ResourceCandidate, opts: WikiOptions) -> None:
        self.ctx = ctx
        self.candidate = candidate
        self.opts = opts
        network = ctx.network or {}
        self.api = WikiApi(ctx, rps=float(network.get("per_host_rps") or DEFAULT_RPS))
        self.site: dict[str, Any] = {}
        self.errors = 0
        self.denied = 0
        """Pages of this run refused with 401 or 403."""
        self.listed = 0
        self.truncated = False
        """The listing stopped at ``max_pages``: the wiki has more pages."""
        self.refused: dict[str, str] = {}
        """The lists that the wiki did not give, each with the reason."""
        self.refusal: MaruvanError | None = None
        """The first refusal of a list in this run."""
        self.deadline = time.monotonic() + parse_duration(opts.max_duration)
        self.earlier = EarlierWiki()

    # --- hooks of an engine -----------------------------------------------------------------

    async def discover(self) -> dict[str, Any]:
        """Find the API and describe the wiki; the result goes to ``site.json``."""
        raise NotImplementedError

    def restore(self, site: dict[str, Any]) -> None:
        """Continue an interrupted capture with the site description saved before."""
        self.site = site

    def summary(self) -> str:
        """One line about the wiki for the log."""
        return str(self.site.get("name") or self.candidate.canonical_url)

    async def list_pages(self, state: WikiState) -> bool:
        """Queue the pages through :meth:`queue_page`; stop when it returns False. The answer is
        whether the list was read as a whole (:class:`Listing`)."""
        raise NotImplementedError

    def chosen(self, kind: str) -> dict[str, list[str]]:
        """What the lists of pages or files hold, ``only`` of a checked area: this wiki, and the
        parts of it that the project chose. Everything saved of this kind has to be such."""
        return {"api": [mask_url(str(self.site.get("base") or self.site["api"]))]}

    def queue_page(
        self, state: WikiState, key: str, title: str, info: dict[str, Any] | None = None
    ) -> bool:
        """Queue a page. False once ``max_pages`` pages are queued: listing more is useless."""
        if self.listed >= self.opts.max_pages:
            if not self.truncated:
                self.truncated = True
                state.put("listing_truncated", True)
            return False
        if state.add_page(key, title, info):
            self.listed += 1
        return True

    def over_limit(self) -> str | None:
        """``max_bytes`` or ``max_duration`` reached."""
        if self.api.bytes >= self.opts.max_bytes:
            return "max_bytes"
        if time.monotonic() >= self.deadline:
            return "max_duration"
        return None

    async def still_answers(self) -> None:
        """Ask again for what the wiki gave at the start. The error when it does not any more."""
        await self.discover()

    @asynccontextmanager
    async def reading(self, name: str, listing: Listing | None = None) -> AsyncIterator[None]:
        """Read one of the lists of the wiki. One that it refuses is left out as a page is, or it
        would end every run at the same place (FR-JOB-07); what was read of it stays.

        A wiki that has begun to refuse everything is another matter: the refusal ends the run,
        and the same command goes on when the wiki answers again. So does a failure that may
        pass, such as HTTP 500."""
        self.refused.pop(name, None)
        try:
            yield
        except NOT_GIVEN as exc:
            try:
                await self.still_answers()
            except (Blocked, ConnectionLost, StorageUnavailable, Unreachable):
                raise
            except MaruvanError:
                raise exc from None
            self.errors += 1
            self.refusal = self.refusal or exc
            self.refused[name] = describe_error(exc)
            if listing is not None:
                listing.doubt()
            self.ctx.events.warning(
                f"the wiki refuses a list, it is left out: {name}: {self.refused[name]}"
            )

    async def capture_pages(self, items: list[PageItem]) -> list[PageResult]:
        raise NotImplementedError

    async def find_unchanged(self, items: list[PageItem]) -> list[PageResult]:
        """Those of these pages that did not change, found with one request for all of them
        (``check_batch``). The others are read one by one."""
        return []

    def unchanged(
        self,
        row: dict[str, Any],
        latest: dict[str, Any] | None = None,
        *,
        unknown: Collection[str] = (),
        files: list[tuple[str, dict[str, Any]]] | None = None,
        reason: str | None = None,
    ) -> PageResult | None:
        """The answer about a page that an earlier capture has, or ``None``. ``row`` is its line
        without what is ``unknown`` yet, ``latest`` its current revision: without it the row tells
        the version (:func:`.unchanged.is_same_page`)."""
        key = str(row["key"])
        earlier = self.earlier.page(key)
        lang = row.get("lang") or self.site.get("lang")
        if earlier is None or not is_same_page(earlier, row, latest, lang, unknown):
            return None
        return PageResult(key, {}, files=files or [], state=SAME, reason=reason, earlier=earlier)

    async def list_files(self, state: WikiState) -> bool:
        """Queue files that are not attached to pages (MediaWiki uploads, DokuWiki media). The
        answer is whether the list has all files of the wiki."""
        return False

    async def ask_about_known(self, state: WikiState) -> str | None:
        """Ask the wiki about what earlier captures had and its lists do not name, for an engine
        whose lists prove nothing. The answer is the limit that stopped it."""
        return None

    async def capture_extras(self, package: PackageWriter, state: WikiState) -> None:
        """Other data of the wiki saved after the pages (the MediaWiki log)."""

    def file_target(self, item: FileItem) -> str:
        """Path of a file under ``data/``, before making it unique."""
        return file_path(str(item.info.get("name") or item.key))

    def write_native(self, package: PackageWriter, state: WikiState) -> None:
        """Extra outputs in the native format of the engine (a MediaWiki XML dump)."""

    def estimate_from(self, site: dict[str, Any]) -> dict[str, Any]:
        """Pages, revisions and files expected, from the site description."""
        return {}

    async def find_wiki(self) -> dict[str, Any]:
        """:meth:`discover`; a server that refuses the first requests blocks (FR-JOB-15)."""
        try:
            return await self.discover()
        except WikiRefused as exc:
            error = self.ctx.http.refusal(exc.url, exc.status)
            if isinstance(error, Blocked):
                error.nothing_saved = True
            raise error from exc

    # --- dry run ------------------------------------------------------------------------------

    async def plan(self) -> dict[str, Any]:
        site = await self.find_wiki()
        self.site = site
        estimate = self.estimate_from(site)
        warnings: list[str] = []
        pages = estimate.get("pages")
        if isinstance(pages, int) and pages > self.opts.max_pages:
            warnings.append(
                f"the wiki has about {pages} pages, more than max_pages={self.opts.max_pages}: "
                "the capture will be partial"
            )
        return {
            "url": self.candidate.canonical_url,
            "platform": self.platform,
            "site": {k: v for k, v in site.items() if k in ("name", "generator", "api", "lang")},
            "estimate": {**estimate, "requests": self.estimate_requests(estimate)},
            "limits": {
                "max_pages": self.opts.max_pages,
                "max_bytes": int(self.opts.max_bytes),
                "max_duration": self.opts.max_duration,
            },
            "warnings": warnings,
        }

    def estimate_requests(self, estimate: dict[str, Any]) -> int | None:
        pages = estimate.get("pages")
        if not isinstance(pages, int):
            return None
        pages = min(pages, self.opts.max_pages)
        files = estimate.get("files") if self.opts.files else 0
        return pages + (files if isinstance(files, int) else 0)

    # --- run ------------------------------------------------------------------------------------

    def _limit(self, state: WikiState, *, pages: bool = True) -> str | None:
        if (
            pages
            and state.count_read_pages() >= self.opts.max_pages
            and (self.truncated or state.count_pages("queued") > 0)
        ):
            return "max_pages"
        return self.over_limit()

    def _log(self, message: str, level: str = "info") -> None:
        self.ctx.events.emit("log", level=level, message=message)

    async def run(self) -> RunOutput:
        package = self.ctx.require_package()
        self.ctx.start_warc("api", prefix="api")  # first: when it fails, nothing is left open
        state = WikiState(package.tmp / "wiki.sqlite")
        self.deadline = time.monotonic() + parse_duration(self.opts.max_duration)
        try:
            site = state.get("site")
            if site is None:
                site = await self.find_wiki()
                state.put("site", site)
                self._log(f"{self.summary()}: {site.get('api', self.candidate.canonical_url)}")
            else:
                self.restore(site)
                self._log(
                    f"resuming wiki capture: {state.count_read_pages()} pages saved, "
                    f"{state.count_pages('queued')} left"
                )
            self.site = site
            self.listed = state.count_pages()
            self.truncated = bool(state.get("listing_truncated"))
            self.refused = state.get("refused_lists") or {}
            if not state.get("pages_listed"):
                whole = await self.list_pages(state)
                state.commit()
                if self.refusal is not None and not state.count_pages():
                    raise self.refusal  # not a part of the wiki: no list has a page
                state.put("refused_lists", self.refused)
                state.put("pages_whole", whole and not self.truncated)
                state.put("pages_listed", True)
                self._log(f"pages listed: {state.count_pages()}")
            await self._read_earlier(state, package.tmp / "wiki.sqlite")
            await self._check_pages(state)
            stop = await self._pages(state)
            if stop is None:
                stop = await self.ask_about_known(state)
            # the page limit still lets the rest of the wiki and the files be saved
            more = stop in (None, "max_pages")
            if more and not state.get("extras_done"):
                await self.capture_extras(package, state)
                state.put("refused_lists", self.refused)
                state.put("extras_done", True)
            if more and self.opts.files:
                if not state.get("files_listed"):
                    if self.truncated:  # files of the whole wiki for a part of its pages
                        self.ctx.events.warning(
                            "the list of all files of the wiki is skipped: max_pages limits "
                            "the capture; only files found with saved pages are downloaded"
                        )
                    else:
                        state.put("files_whole", await self.list_files(state))
                    state.commit()
                    state.put("refused_lists", self.refused)
                    state.put("files_listed", True)
                stop = await self._files(state, package) or stop
            entities = self._write(package, state)
            output = self._output(state, entities, stop)
        except MaruvanError as exc:
            # an answer that ends the run says nothing about the pages that were found before
            # (FR-JOB-07); without a page there is nothing to continue. A wiki that refuses
            # everything now may have refused the last pages too: the next run asks for them again
            state.queue_refused()
            if state.count_pages():
                exc.nothing_saved = False
            raise
        finally:
            state.close()
        return output

    async def _read_earlier(self, state: WikiState, path: Path) -> None:
        """What an incremental capture compares with."""
        if not self.ctx.previous.incremental:
            return
        if not state.get(LOADED):
            limited = self.opts.max_revisions > 0
            count = await asyncio.to_thread(load, path, self.ctx, self._saves_the_same, limited)
            self._log(f"{count} pages and files in the captures before", level="debug")
        self.earlier = EarlierWiki(state.db)

    def _saves_the_same(self, options: dict[str, Any]) -> bool:
        """Whether a capture with these options has of a page what this one would save."""
        try:
            others = type(self.opts).model_validate(options)
        except ValidationError:
            return False
        return all(getattr(others, name) == getattr(self.opts, name) for name in self.page_options)

    async def _check_pages(self, state: WikiState) -> None:
        """Find the pages that did not change, many with one request."""
        if not self.earlier.known or not self.check_batch:
            return
        total, last = state.count_pages(), 0
        while self.over_limit() is None:
            batch = state.comparable_pages(last, self.check_batch)
            if not batch:
                return
            last = batch[-1][0]
            items = [item for _, item in batch]
            try:
                state.finish_pages(await self.find_unchanged(items))
            except Blocked:
                raise
            except MaruvanError as exc:
                self.ctx.events.warning(
                    f"it is not known which pages did not change: {describe_error(exc)}; "
                    "the rest of them is read again"
                )
                return
            done = total - state.count_pages("queued")
            self.ctx.events.progress("pages", done=done, total=total, current=items[-1].title)

    def finish_page(self, state: WikiState, result: PageResult) -> None:
        """Keep a page that was read. One that is as an earlier capture has it is not saved again,
        although all of it was asked for."""
        if result.state == "done":
            latest = result.revisions[-1] if result.revisions else {}
            found = self.unchanged(
                *(result.row, latest),
                unknown=("touched",) if "touched" in result.row else (),
                files=result.files,
                reason=result.reason,
            )
            result = found or result
        state.finish_page(result)

    async def _pages(self, state: WikiState) -> str | None:
        total = state.count_pages()
        failures = 0
        while True:
            stop = self._limit(state)
            if stop is not None:
                return stop
            room = self.opts.max_pages - state.count_read_pages()
            items = state.pending_pages(max(1, min(self.page_batch, room)))
            if not items:
                return None
            try:
                results = await self.capture_pages(items)
            except Blocked:
                raise  # HTTP 429 after all the waits: the pages stay queued for the next run
            except MaruvanError as exc:
                self.errors += 1
                failures += 1
                if isinstance(exc, AccessDenied):
                    self.denied += len(items)
                reason = describe_error(exc)
                for item in items:
                    state.fail_page(item.key, reason)
                self.ctx.events.warning(f"{items[0].title}: {reason}")
                if failures >= MAX_FAILURES:
                    return "errors"
                continue
            failures = 0
            for result in results:
                self.finish_page(state, result)
            done = total - state.count_pages("queued")
            self.ctx.events.progress("pages", done=done, total=total, current=items[-1].title)

    def _keep_unchanged_files(self, state: WikiState) -> None:
        """The files whose version the lists tell, and which an earlier capture has."""
        last = 0
        while self.earlier.known and (batch := state.queued_files(last, 1000)):
            last = batch[-1][0]
            rows = [row for _, item in batch if tells_version(row := self._file_row(item))]
            found = [(str(row["key"]), self.earlier.file(row)) for row in rows]
            state.keep_files([(key, earlier) for key, earlier in found if earlier is not None])

    async def _files(self, state: WikiState, package: PackageWriter) -> str | None:
        self._keep_unchanged_files(state)
        total = state.count_files()
        failures = 0
        while True:
            # the page limit does not stop the files of saved pages
            stop = self._limit(state, pages=False)
            if stop is not None:
                return stop
            items = state.pending_files(1)
            if not items:
                return None
            item = items[0]
            row = self._file_row(item)
            url = item.info.get("url")
            size = item.info.get("size")
            earlier: Earlier | None = None
            if not url:
                row["status"] = "skipped:no_url"
            elif isinstance(size, int) and size > self.opts.max_file_bytes:
                row["status"] = "skipped:too_large"
            else:
                relpath = state.allocate_path(item.key, self.file_target(item))
                dated = tells_version(row)
                earlier = None if dated else self.earlier.file(row)
                try:
                    fetched = await self.api.download(
                        str(url),
                        package,
                        relpath,
                        max_bytes=int(self.opts.max_file_bytes),
                        policy=self.opts.payload_policy,
                        threshold=int(self.opts.payload_threshold),
                        earlier=earlier,
                    )
                    validators = fetched.pop("validators", None)
                    row.update(fetched)
                    if validators and not dated:  # the next capture asks by them
                        row["validators"] = validators
                    failures = 0
                except MaruvanError as exc:
                    failures += 1
                    row["status"] = f"failed:{describe_error(exc)}"
                    self.ctx.events.warning(f"{url}: {describe_error(exc)}")
                if str(row["status"]).startswith("failed"):
                    self.errors += 1
            if row["status"] == SAME and earlier is not None:
                state.keep_files([(item.key, earlier)])
                if row.get("validators") not in (None, earlier.fields["validators"]):
                    # the same content with another date: the next capture asks by the new one
                    state.finish_file(item.key, {**row, "capture": earlier.capture}, SAME)
            else:
                self._finish_file(state, item, row)
            done = total - state.count_files("queued")
            self.ctx.events.progress("files", done=done, total=total, current=str(item.key))
            if failures >= MAX_FAILURES:
                return "errors"

    def _finish_file(self, state: WikiState, item: FileItem, row: dict[str, Any]) -> None:
        expected = item.info.get("sha1")
        if expected and row.get("sha1"):
            row["checksum_match"] = str(expected).lower() == row["sha1"]
            if not row["checksum_match"]:
                self.ctx.events.warning(f"{item.key}: sha1 differs from the one the wiki lists")
        status = str(row["status"]).split(":", 1)[0]
        state.finish_file(item.key, row, {"saved": "done"}.get(status, status))

    def _file_row(self, item: FileItem) -> dict[str, Any]:
        info = item.info
        return {
            "key": item.key,
            "name": info.get("name") or item.key,
            "page": item.page,
            "url": info.get("url"),
            "listed_size": info.get("size"),
            "listed_mime": info.get("mime"),
            "timestamp": info.get("timestamp"),
            "author": info.get("author"),
            "source_checksums": {"sha1": info["sha1"]} if info.get("sha1") else {},
            "extra": info.get("extra") or {},
        }

    # --- outputs ------------------------------------------------------------------------------

    def _write(self, package: PackageWriter, state: WikiState) -> list[dict[str, Any]]:
        """Write the files of ``data/wiki/`` and build the entities from them."""
        site_path = package.path("wiki/site.json")
        site_path.write_text(
            json.dumps(self.site, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        package.register("wiki/site.json", "raw", "application/json")
        pages_path = package.path("wiki/pages.jsonl")
        revisions_path = package.path("wiki/revisions.jsonl.gz")
        with (
            pages_path.open("w", encoding="utf-8") as pages,
            gzip.open(revisions_path, "wt", encoding="utf-8") as revisions,
        ):
            for key, row in state.page_rows():
                for rev in state.revisions(key):
                    revisions.write(json.dumps(rev, ensure_ascii=False) + "\n")
                pages.write(json.dumps(row, ensure_ascii=False) + "\n")
        package.register("wiki/pages.jsonl", "raw", "application/jsonl")
        package.register("wiki/revisions.jsonl.gz", "raw", "application/gzip")
        files_path = package.path("wiki/files.jsonl")
        with files_path.open("w", encoding="utf-8") as files:
            for _key, page, row in state.file_rows():
                if page is not None and (holder := state.holder_of(page)) is not None:
                    row["page_capture"] = holder  # it is not in pages.jsonl
                files.write(json.dumps(row, ensure_ascii=False) + "\n")
        package.register("wiki/files.jsonl", "raw", "application/jsonl")
        self.write_native(package, state)
        capture = CaptureReader.running(self.ctx, self.candidate.canonical_url)
        return list(wiki_entities(capture, self.platform, self.page_text))

    @staticmethod
    def page_text(row: dict[str, Any], content: str | None) -> str | None:
        """Text of the page entity: its latest source by default. Markup engines may strip
        their syntax."""
        return content or None

    def _checked(
        self, state: WikiState, stop: str | None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """What the lists named and no entity has, and the lists that were read as a whole
        (FR-VER-04). A state of a version that did not note this has no such list."""
        lines = []
        for key, page_state, reason in state.pages_left():
            if page_state == "missing" and reason == DELETED:
                lines.append({"kind": "page", "native_id": key, "state": GONE, "reason": reason})
            else:
                lines.append(present("page", key, reason or stop or page_state))
        for key, page, only_linked, status in state.files_left():
            line = present("file", key, status or stop or "queued")
            if only_linked and status in NOT_THERE:  # the text of a page names what is gone
                line["state"] = GONE
            if page is not None:
                line["parent"] = {"kind": "page", "native_id": page}
            lines.append(line)
        for kind, key, capture, page, about in state.unchanged():
            parent = ("page", page) if page is not None else None
            lines.append(same(kind, key, capture, parent, **about))
        pages = bool(state.get("pages_whole"))
        areas = [self._area("page", pages)]
        if self.opts.files and self.attachments:
            unread = sorted(state.pages_with_unread_files())
            whole = pages and len(unread) <= MOST_BRANCHES
            areas.append(self._area("file", whole, unread))
        elif self.opts.files:
            areas.append(self._area("file", bool(state.get("files_whole"))))
        return lines, areas

    def _area(self, kind: str, whole: bool, unread: Iterable[str] = ()) -> dict[str, Any]:
        found = {"kinds": [kind], "by": LISTING if whole else PART, "only": self.chosen(kind)}
        return {**found, "except": list(unread)} if whole and unread else found

    def _output(
        self, state: WikiState, entities: list[dict[str, Any]], stop: str | None
    ) -> RunOutput:
        pages = state.page_states()
        files = Counter(
            str(row.get("status", "")).split(":", 1)[0] for _, _, row in state.file_rows()
        )
        revisions = int(state.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0])
        kinds = Counter(str(e["kind"]) for e in entities)
        skipped = [
            {"reason": f"page_{name}", "count": pages[name]}
            for name in ("missing", "failed")
            if pages.get(name)
        ] + [
            {"reason": f"file_{name}", "count": files[name]}
            for name in ("skipped", "failed")
            if files.get(name)
        ]
        coverage: dict[str, Any] = {
            "complete": stop is None and not pages.get("failed") and not self.refused,
            "platform": self.platform,
            "history": self.opts.history,
            "skipped": skipped,
        }
        failed = state.failed_pages()
        if failed:
            coverage["failed_pages"] = failed
        if self.refused:
            coverage["failed_lists"] = [
                {"list": name, "reason": reason} for name, reason in self.refused.items()
            ][:100]
        # what is on a list that was refused, and failed pages, are not saved: the capture is
        # partial even when nothing stopped it
        failed_count = pages.get("failed", 0)
        partial = stop is not None or failed_count > 0 or bool(self.refused)
        if self.truncated:
            coverage["listing_truncated"] = True
        if partial:
            coverage["stopped_by"] = stop
            coverage["pages_left"] = pages.get("queued", 0)
            coverage["files_left"] = state.count_files("queued")
        checked, coverage["checked"] = self._checked(state, stop)
        output = RunOutput(
            entities=entities,
            checked=checked,
            stats={
                "entities": dict(kinds),
                "pages": pages.get("done", 0),
                "revisions": revisions,
                "files": files.get("saved", 0),
                "bytes": self.api.bytes,
                "errors": self.errors,
            },
            coverage=coverage,
            status="partial" if partial else "complete",
            parent_capture_id=self.ctx.previous.parent,
            mode=self.ctx.previous.mode,
        )
        read = sum(pages.get(name, 0) for name in READ)
        if failed_count and not read and self.denied >= failed_count:
            # every page answered 401 or 403: a login is missing, not a part of the wiki
            output.exit_code = int(ExitCode.NEEDS_ACCESS)
            output.message = (
                f"the wiki refused every page ({failed_count}, HTTP 401/403): its page sources "
                "need a login; no page was saved"
            )
        elif stop == "errors":
            output.message = (
                f"stopped after {MAX_FAILURES} failed requests in a row; "
                "the wiki may be down or blocking requests"
            )
        elif stop == "max_pages" and self.truncated and not coverage["pages_left"]:
            output.message = (
                f"stopped: max_pages; {read} pages saved, the wiki has more; "
                "raise max_pages in the strategy options to save more"
            )
        elif stop is None and partial:
            missing = []
            if self.refused:
                count = len(self.refused)
                missing.append(f"the wiki refused {count} of its lists (coverage.failed_lists)")
            if failed_count:
                missing.append(
                    f"failed pages are not saved: {failed_count} (coverage.failed_pages)"
                )
            output.message = "; ".join([*missing, "the rest of the wiki is saved"])
        elif partial:
            output.message = (
                f"stopped: {stop}; {coverage['pages_left']} pages and "
                f"{coverage['files_left']} files left; raise the limit in the strategy "
                "options to save more"
            )
        return output


__all__ = [
    "DELETED",
    "NOT_FOUND",
    "READ",
    "FileItem",
    "Listing",
    "PageItem",
    "PageResult",
    "Response",
    "WikiApi",
    "WikiCapture",
    "WikiError",
    "WikiOptions",
    "WikiState",
    "file_path",
    "plain_text",
    "raise_for_status",
    "with_params",
]
