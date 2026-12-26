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
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar, Literal
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ByteSize, ConfigDict, Field

from maruvan_core.checked import GONE, LISTING, PART
from maruvan_core.context import JobContext
from maruvan_core.errors import AccessDenied, Blocked, MaruvanError, Unavailable
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import REDIRECT_STATUSES, Captured, describe_error
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import ResourceCandidate, RunOutput
from maruvan_core.units import parse_duration
from maruvan_core.warc import mask_url, response_header_fields

from ..file_http import safe_filename, store_body
from ..htmlparse import parse_html
from ..listed import MOST_BRANCHES, PARTLY_READ, present
from .entities import wiki_entities

PayloadPolicy = Literal["auto", "files-only", "warc-only", "both"]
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
            "both up to payload_threshold, files-only above it (FR-REC-04)."
        ),
    )
    payload_threshold: ByteSize = Field(default=ByteSize(100_000_000))
    max_pages: int = Field(default=10_000, ge=1)
    max_bytes: ByteSize = Field(
        default=ByteSize(5_000_000_000), description="Bytes received from the API and files."
    )
    max_duration: str = Field(default="12h", pattern=r"^[0-9]+(s|m|h|d)$")


class WikiError(MaruvanError):
    """The API answered, but not as expected: an error code or a response that is not JSON."""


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
    ) -> dict[str, Any]:
        """Save a file into ``data/<relpath>``; the WARC follows the payload policy (FR-REC-04)."""
        target = url
        for _ in range(MAX_REDIRECTS + 1):
            captured = await self._capture(target, max_bytes=max_bytes)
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
                return {"status": f"failed:http_{captured.status}"}
            if captured.truncated:
                return {"status": "skipped:too_large"}  # only a part was read: not recorded
            chosen = policy
            if chosen == "auto":
                chosen = "both" if captured.size <= threshold else "files-only"
            mime = captured.mime or None
            result: dict[str, Any] = {
                "status": "saved",
                "url": mask_url(captured.url),  # a signed redirect target carries a token
                "mime": mime,
                "size": captured.size,
                "sha256": captured.sha256,
                "sha1": captured.sha1,
                "payload_policy": chosen,
            }
            if chosen in ("both", "files-only"):
                path = package.path(relpath)
                sha256, size = store_body(captured, path)
                if sha256 != captured.sha256:  # the body came with a content coding
                    result["sha1"] = _sha1_file(path)
                result.update(path=f"data/{relpath}", sha256=sha256, size=size)
                package.register(relpath, "file", mime)
            if chosen in ("both", "warc-only"):
                self.record(captured)
            elif (recorder := self.ctx.recorder) is not None:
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
                        ("payload-stored-at", f"data/{relpath}"),
                    ],
                )
            return result
        finally:
            captured.body_path.unlink(missing_ok=True)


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
    state: Literal["done", "missing", "failed"] = "done"
    reason: str | None = None
    """Why there is no page; of a saved one ``PARTLY_READ`` when its list of files was not
    read as a whole."""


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

    def pending_pages(self, limit: int) -> list[PageItem]:
        rows = self.db.execute(
            "SELECT key, title, info FROM pages WHERE state = 'queued' ORDER BY seq LIMIT ?",
            (limit,),
        ).fetchall()
        return [PageItem(k, t, json.loads(i)) for k, t, i in rows]

    def finish_page(self, result: PageResult) -> None:
        with self.db:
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
            "SELECT key, page, info, data FROM files WHERE state != 'done' ORDER BY seq"
        ):
            status = str(json.loads(data)["status"]) if data else None
            yield str(key), page, bool(json.loads(info).get("only_linked")), status

    def pages_left(self) -> Iterator[tuple[str, str, str | None]]:
        """Pages without an entity: ``(key, state, reason)``."""
        yield from self.db.execute(
            "SELECT key, state, reason FROM pages WHERE state != 'done' ORDER BY seq"
        )

    def page_ends(self) -> dict[str, tuple[str, str | None]]:
        """The state and the reason of every page."""
        rows = self.db.execute("SELECT key, state, reason FROM pages")
        return {str(key): (str(state), reason) for key, state, reason in rows}

    def last_pages(self, limit: int) -> list[str]:
        """The pages that were saved last."""
        rows = self.db.execute(
            "SELECT key FROM pages WHERE state = 'done' ORDER BY seq DESC LIMIT ?", (limit,)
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
                "SELECT key FROM pages WHERE state != 'done' OR reason = ?", (PARTLY_READ,)
            )
        ]

    def pending_files(self, limit: int) -> list[FileItem]:
        rows = self.db.execute(
            "SELECT key, page, info, path FROM files WHERE state = 'queued' ORDER BY seq LIMIT ?",
            (limit,),
        ).fetchall()
        return [FileItem(k, p, json.loads(i), path) for k, p, i, path in rows]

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
        self.deadline = time.monotonic() + parse_duration(opts.max_duration)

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

    async def capture_pages(self, items: list[PageItem]) -> list[PageResult]:
        raise NotImplementedError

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
            and state.count_pages("done") >= self.opts.max_pages
            and (self.truncated or state.count_pages("queued") > 0)
        ):
            return "max_pages"
        return self.over_limit()

    def _log(self, message: str, level: str = "info") -> None:
        self.ctx.events.emit("log", level=level, message=message)

    async def run(self) -> RunOutput:
        package = self.ctx.require_package()
        state = WikiState(package.tmp / "wiki.sqlite")
        self.ctx.start_warc("api", prefix="api")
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
                    f"resuming wiki capture: {state.count_pages('done')} pages saved, "
                    f"{state.count_pages('queued')} left"
                )
            self.site = site
            self.listed = state.count_pages()
            self.truncated = bool(state.get("listing_truncated"))
            if not state.get("pages_listed"):
                whole = await self.list_pages(state)
                state.commit()
                state.put("pages_whole", whole and not self.truncated)
                state.put("pages_listed", True)
                self._log(f"pages listed: {state.count_pages()}")
            stop = await self._pages(state)
            if stop is None:
                stop = await self.ask_about_known(state)
            # the page limit still lets the rest of the wiki and the files be saved
            more = stop in (None, "max_pages")
            if more and not state.get("extras_done"):
                await self.capture_extras(package, state)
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
                    state.put("files_listed", True)
                stop = await self._files(state, package) or stop
            entities = self._write(package, state)
            output = self._output(state, entities, stop)
        finally:
            state.close()
        return output

    async def _pages(self, state: WikiState) -> str | None:
        total = state.count_pages()
        failures = 0
        while True:
            stop = self._limit(state)
            if stop is not None:
                return stop
            room = self.opts.max_pages - state.count_pages("done")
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
                state.finish_page(result)
            done = total - state.count_pages("queued")
            self.ctx.events.progress("pages", done=done, total=total, current=items[-1].title)

    async def _files(self, state: WikiState, package: PackageWriter) -> str | None:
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
            if not url:
                row["status"] = "skipped:no_url"
            elif isinstance(size, int) and size > self.opts.max_file_bytes:
                row["status"] = "skipped:too_large"
            else:
                relpath = state.allocate_path(item.key, self.file_target(item))
                try:
                    row.update(
                        await self.api.download(
                            str(url),
                            package,
                            relpath,
                            max_bytes=int(self.opts.max_file_bytes),
                            policy=self.opts.payload_policy,
                            threshold=int(self.opts.payload_threshold),
                        )
                    )
                    failures = 0
                except MaruvanError as exc:
                    failures += 1
                    row["status"] = f"failed:{describe_error(exc)}"
                    self.ctx.events.warning(f"{url}: {describe_error(exc)}")
                if str(row["status"]).startswith("failed"):
                    self.errors += 1
            expected = item.info.get("sha1")
            if expected and row.get("sha1"):
                row["checksum_match"] = str(expected).lower() == row["sha1"]
                if not row["checksum_match"]:
                    self.ctx.events.warning(f"{item.key}: sha1 differs from the one the wiki lists")
            status = str(row["status"]).split(":", 1)[0]
            state.finish_file(item.key, row, {"saved": "done"}.get(status, status))
            done = total - state.count_files("queued")
            self.ctx.events.progress("files", done=done, total=total, current=str(item.key))
            if failures >= MAX_FAILURES:
                return "errors"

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
            for _key, _page, row in state.file_rows():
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
            "complete": stop is None and not pages.get("failed"),
            "platform": self.platform,
            "history": self.opts.history,
            "skipped": skipped,
        }
        failed = state.failed_pages()
        if failed:
            coverage["failed_pages"] = failed
        # failed pages are not saved: the capture is partial even when nothing stopped it
        failed_count = pages.get("failed", 0)
        partial = stop is not None or failed_count > 0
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
        )
        if failed_count and not pages.get("done") and self.denied >= failed_count:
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
                f"stopped: max_pages; {pages.get('done', 0)} pages saved, the wiki has more; "
                "raise max_pages in the strategy options to save more"
            )
        elif stop is None and failed_count:
            output.message = (
                f"failed pages are not saved: {failed_count} (coverage.failed_pages); "
                "the rest of the wiki is saved"
            )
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
