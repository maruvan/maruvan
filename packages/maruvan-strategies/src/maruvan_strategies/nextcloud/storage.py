"""Strategy ``cloud.nextcloud.public``: a public share of Nextcloud or ownCloud (catalog 1.13).

The share is walked over WebDAV without an account: ``PROPFIND`` with ``Depth: 1`` lists a
folder, ``GET`` fetches a file. Every exchange, with the ``PROPFIND`` request body, goes to
``data/api/nextcloud-*.warc.gz``; files also go to ``files/`` in the share's folder structure
(FR-REC-04 decides). Checksums the server keeps (``oc:checksums``: SHA1, MD5) are checked.
State lives in ``.tmp/nextcloud.sqlite``: an interrupted capture continues, saved files are
not fetched again. Password-protected shares need the secret store and come later.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import posixpath
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ByteSize, ConfigDict, Field, field_validator

from maruvan_core.context import JobContext
from maruvan_core.errors import AccessDenied, Unavailable, UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import Captured
from maruvan_core.ids import new_id
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    NEEDS_NOTHING,
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
    Text,
)
from maruvan_core.warc import mask_headers

from ..file_http import filename_from, safe_filename
from ..filetypes import TypeFilter, check_rule
from ..formats import extra_schema
from .share import (
    MAX_MULTISTATUS_BYTES,
    PROPFIND_BODY,
    DavEntry,
    Endpoint,
    NotMultistatus,
    Share,
    dav_error,
    parse_multistatus,
)

DEFAULT_RPS = 2.0
MAX_REDIRECTS = 5
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
VERIFIED = ("sha1", "md5")
"""Algorithms of ``oc:checksums`` that are checked; Adler-32 is only kept."""
SKIPPED_LOG_HEADER = ("path", "url", "reason")


class CloudNextcloudPublicOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint: Literal["auto", "dav", "webdav"] = Field(
        default="auto",
        description=(
            "WebDAV endpoint: dav (/public.php/dav/files/<token>, Nextcloud 29+), webdav "
            "(/public.php/webdav, older Nextcloud and ownCloud) or auto: dav, then webdav."
        ),
    )
    max_depth: int = Field(
        default=30,
        ge=0,
        le=1000,
        description="Folder levels below the start folder; 0 saves only the start folder.",
    )
    include: list[str] = Field(
        default_factory=list,
        description=(
            "Glob patterns (fnmatch) for file paths relative to the start folder: when set, "
            "only matching files are saved. Folders are still listed."
        ),
    )
    exclude: list[str] = Field(
        default_factory=list,
        description=(
            "Glob patterns for paths relative to the start folder: matching files are "
            "skipped, matching folders are not entered."
        ),
    )
    skip_types: list[str] = Field(
        default_factory=list,
        description="Categories, MIME types or extensions of files to skip (FR-CRW-07).",
    )
    accept_types: list[str] = Field(
        default_factory=list,
        description="When set, only files of these types are saved (FR-CRW-07).",
    )
    max_file_bytes: ByteSize | None = Field(
        default=None, description="Skip files larger than this."
    )
    max_files: int | None = Field(default=None, ge=1, description="Stop after this many files.")
    max_total_bytes: ByteSize | None = Field(
        default=None, description="Stop after saving this many bytes of files."
    )
    payload_policy: Literal["auto", "files-only", "warc-only", "both"] = Field(
        default="auto",
        description=(
            "Where file bodies go: files/ and WARC (both), only one of them, or auto: "
            "both up to payload_threshold, files-only above it (FR-REC-04)."
        ),
    )
    payload_threshold: ByteSize = Field(default=ByteSize(100_000_000))

    @field_validator("skip_types", "accept_types")
    @classmethod
    def _types(cls, value: list[str]) -> list[str]:
        return [check_rule(rule) for rule in value]


@dataclass(frozen=True)
class Item:
    id: int
    path: str
    rel: str
    kind: str
    depth: int
    parent_entity: str | None
    entity_id: str
    size: int | None
    modified: str | None
    etag: str | None
    content_type: str | None
    file_id: str | None
    checksums: dict[str, str]
    local: str | None


class NextcloudState:
    """Durable state of a share capture: the endpoint, folders and files."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, path TEXT UNIQUE, rel TEXT,"
        " kind TEXT, depth INTEGER, parent_entity TEXT, entity_id TEXT, size INTEGER,"
        " modified TEXT, etag TEXT, content_type TEXT, file_id TEXT, checksums TEXT,"
        " state TEXT DEFAULT 'queued', reason TEXT, local TEXT, bytes INTEGER, entity TEXT)",
        "CREATE INDEX IF NOT EXISTS items_state ON items (kind, state)",
    )
    COLUMNS = (
        "id, path, rel, kind, depth, parent_entity, entity_id, size, modified, etag,"
        " content_type, file_id, checksums, local"
    )

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        for statement in self.SCHEMA:
            self.db.execute(statement)

    def close(self) -> None:
        self.db.close()

    def meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    def add(
        self,
        entry: DavEntry,
        rel: str,
        depth: int,
        parent_entity: str | None,
        *,
        state: str = "queued",
        reason: str | None = None,
    ) -> bool:
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO items (path, rel, kind, depth, parent_entity, entity_id, size,"
            " modified, etag, content_type, file_id, checksums, state, reason)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry.path,
                rel,
                entry.kind,
                depth,
                parent_entity,
                new_id("ent"),
                entry.size,
                entry.modified,
                entry.etag,
                entry.content_type,
                entry.file_id,
                json.dumps(entry.checksums),
                state,
                reason,
            ),
        )
        return cursor.rowcount > 0

    def next(self, kind: str) -> Item | None:
        row = self.db.execute(
            f"SELECT {self.COLUMNS} FROM items WHERE kind = ? AND state = 'queued'"
            " ORDER BY id LIMIT 1",
            (kind,),
        ).fetchone()
        if row is None:
            return None
        values = list(row)
        values[12] = json.loads(values[12] or "{}")
        return Item(*values)

    def set_local(self, item: Item, local: str) -> None:
        self.db.execute("UPDATE items SET local = ? WHERE id = ?", (local, item.id))

    def local_taken(self, local: str, item: Item) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM items WHERE local = ? AND id != ?", (local, item.id)
        ).fetchone()
        return row is not None

    def done(self, item: Item, entity: dict[str, Any], size: int = 0) -> None:
        self.db.execute(
            "UPDATE items SET state = 'done', entity = ?, bytes = ? WHERE id = ?",
            (json.dumps(entity, ensure_ascii=False), size, item.id),
        )

    def fail(self, item: Item, reason: str) -> None:
        self.db.execute(
            "UPDATE items SET state = 'failed', reason = ? WHERE id = ?", (reason, item.id)
        )

    def counts(self) -> Counter[tuple[str, str]]:
        rows = self.db.execute("SELECT kind, state, COUNT(*) FROM items GROUP BY kind, state")
        return Counter({(kind, state): count for kind, state, count in rows})

    def saved_bytes(self) -> int:
        row = self.db.execute(
            "SELECT COALESCE(SUM(bytes), 0) FROM items WHERE kind = 'file' AND state = 'done'"
        ).fetchone()
        return int(row[0])

    def reasons(self, state: str) -> Counter[str]:
        rows = self.db.execute(
            "SELECT reason, COUNT(*) FROM items WHERE state = ? GROUP BY reason", (state,)
        )
        return Counter({str(reason): count for reason, count in rows})

    def entities(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT entity FROM items WHERE entity IS NOT NULL ORDER BY id")
        return [json.loads(row[0]) for row in rows]

    def not_saved(self) -> list[tuple[str, str]]:
        rows = self.db.execute(
            "SELECT path, state, reason FROM items WHERE state IN ('skipped', 'failed') ORDER BY id"
        )
        return [(str(path), f"{state}:{reason}") for path, state, reason in rows]


class CloudNextcloudPublic:
    id: ClassVar[str] = "cloud.nextcloud.public"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Публичная ссылка Nextcloud или ownCloud",
        "en": "Public share of Nextcloud or ownCloud",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Обход публичной папки Nextcloud или ownCloud по WebDAV без входа: обмен с "
            "запросами PROPFIND в WARC, файлы в исходной структуре, сверка SHA1 и MD5 "
            "сервера, продолжение после остановки"
        ),
        "en": (
            "Walk a public folder of Nextcloud or ownCloud over WebDAV without an account: "
            "exchanges with PROPFIND requests in WARC, files in the folder structure, SHA1 "
            "and MD5 of the server checked, resume after a stop"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Все файлы ссылки вместе с папками",
            "Сверяются контрольные суммы сервера",
        ),
        "en": (
            "Every file of the share with its folders",
            "The checksums of the server are checked",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Ссылки с паролем пока не поддерживаются",),
        "en": ("Shares with a password are not supported yet",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"cloud.nextcloud"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"warc_output", "resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:client_cert"})
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file", "folder"}),
        platform="nextcloud",
        extra_schema=extra_schema("cloud.nextcloud.public"),
    )
    Options: ClassVar[type[BaseModel]] = CloudNextcloudPublicOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if not candidate.resource_type.startswith("cloud.nextcloud"):
            return Assessment(applicable=False)
        closed = candidate.access.get("level") == "needs_auth"
        warnings: list[Text] = []
        if closed:
            warnings.append(
                {
                    "ru": "Ссылка закрыта паролем; такие ссылки пока не поддерживаются",
                    "en": "the share is protected by a password; such shares are not supported yet",
                }
            )
        return Assessment(
            applicable=True,
            rating=Rating(
                completeness=0.95,
                speed=0.8,
                access=0 if closed else NEEDS_NOTHING,
                reliability=0.9,
            ),
            warnings=warnings,
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = CloudNextcloudPublicOptions.model_validate(options.model_dump())
        share = _share(candidate.canonical_url)
        client = DavClient(ctx, record=False)
        endpoint, start = await client.find_endpoint(share, opts.endpoint)
        if start.kind == "file":
            return {
                "kind": "file",
                "endpoint": endpoint.kind,
                "estimate": {"files": 1, "bytes": start.size, "requests": 2},
                "warnings": [],
            }
        entries = await client.list_folder(endpoint, share.path)
        files = [e for e in entries if e.kind == "file"]
        folders = [e for e in entries if e.kind == "folder"]
        return {
            "kind": "folder",
            "endpoint": endpoint.kind,
            "top_level": {
                "files": len(files),
                "folders": len(folders),
                "bytes": sum(e.size or 0 for e in files),
            },
            # Nextcloud reports the size of a folder with everything in it (oc:size)
            "estimate": {"files": None, "bytes": start.size, "requests": None},
            "warnings": [],
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = CloudNextcloudPublicOptions.model_validate(options.model_dump())
        share = _share(candidate.canonical_url)
        package = ctx.require_package()
        ctx.start_warc("api", prefix="nextcloud")
        state = NextcloudState(package.tmp / "nextcloud.sqlite")
        try:
            crawl = ShareCrawl(ctx, opts, share, state, package)
            return await crawl.run()
        finally:
            state.close()


def _share(url: str) -> Share:
    share = Share.from_url(url)
    if share is None:
        raise UsageError(f"not a share link of Nextcloud or ownCloud (…/s/<token>): {url}")
    return share


@dataclass
class Fetched:
    captured: Captured
    record_ids: dict[str, str] | None = None

    @property
    def status(self) -> int:
        return self.captured.status

    def read(self, limit: int | None = None) -> bytes:
        with self.captured.body_path.open("rb") as fh:
            return fh.read() if limit is None else fh.read(limit)

    def discard(self) -> None:
        self.captured.body_path.unlink(missing_ok=True)


class DavClient:
    """WebDAV requests of a share: paced, redirects followed, exchanges recorded."""

    def __init__(self, ctx: JobContext, *, record: bool = True) -> None:
        self.ctx = ctx
        self.record_enabled = record
        rps = float(ctx.network.get("per_host_rps") or DEFAULT_RPS)
        self.interval = 1.0 / rps if rps > 0 else 0.0

    async def _turn(self, url: str) -> None:
        """The turn of the host of ``url``, shared with all of Maruvan (FR-NET-15)."""
        await self.ctx.pace(url, self.interval)

    def record(self, captured: Captured) -> dict[str, str] | None:
        recorder = self.ctx.recorder
        if recorder is None or not self.record_enabled:
            return None
        with captured.body_path.open("rb") as payload:
            return recorder.write_exchange(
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
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
        record: bool = True,
    ) -> Fetched:
        """One request following redirects; hops are recorded, the answer when ``record``."""
        target = url
        for _ in range(MAX_REDIRECTS + 1):
            await self._turn(target)
            captured = await self.ctx.http.capture(
                target, method=method, content=body, headers=headers, max_bytes=max_bytes
            )
            location = captured.location
            if captured.status in REDIRECT_STATUSES and location:
                self.record(captured)
                captured.body_path.unlink(missing_ok=True)
                target = location
                continue
            return Fetched(captured, self.record(captured) if record else None)
        raise Unavailable(f"too many redirects starting at {url}")

    async def propfind(
        self, endpoint: Endpoint, path: str, depth: int, *, folder: bool
    ) -> tuple[int, bytes, dict[str, str] | None]:
        fetched = await self.request(
            endpoint.url(path, folder=folder),
            method="PROPFIND",
            body=PROPFIND_BODY,
            headers=endpoint.headers(
                Depth=str(depth), **{"Content-Type": "application/xml; charset=utf-8"}
            ),
            max_bytes=MAX_MULTISTATUS_BYTES,
        )
        try:
            return fetched.status, fetched.read(), fetched.record_ids
        finally:
            fetched.discard()

    async def find_endpoint(self, share: Share, choice: str) -> tuple[Endpoint, DavEntry]:
        """The endpoint that answers for this share and the entry the link points to."""
        problems: list[str] = []
        password = False
        for endpoint in share.endpoints():
            if choice != "auto" and endpoint.kind != choice:
                continue
            status, body, _ = await self.propfind(endpoint, share.path, 0, folder=False)
            if status == 207:
                try:
                    entries = parse_multistatus(body, endpoint)
                except NotMultistatus as exc:
                    problems.append(f"{endpoint.kind}: {exc}")
                    continue
                start = next((e for e in entries if e.path == share.path), None)
                if start is not None:
                    return endpoint, start
                problems.append(f"{endpoint.kind}: no entry for {share.path}")
                continue
            message = dav_error(body) or f"HTTP {status}"
            problems.append(f"{endpoint.kind}: {message}")
            password = password or status == 401
        if password:
            raise AccessDenied(
                f"{share.page_url} asks for a password or the server refuses anonymous WebDAV "
                f"({'; '.join(problems)}); shares with a password are not supported yet"
            )
        raise Unavailable(f"{share.page_url}: the share does not answer ({'; '.join(problems)})")

    async def list_folder(self, endpoint: Endpoint, path: str) -> list[DavEntry]:
        entries, _ = await self.list_folder_recorded(endpoint, path)
        return entries

    async def list_folder_recorded(
        self, endpoint: Endpoint, path: str
    ) -> tuple[list[DavEntry], dict[str, str] | None]:
        status, body, ids = await self.propfind(endpoint, path, 1, folder=True)
        if status != 207:
            raise ListingError(dav_error(body) or f"HTTP {status}")
        try:
            entries = parse_multistatus(body, endpoint)
        except NotMultistatus as exc:
            raise ListingError(str(exc)) from None
        return [e for e in entries if e.path != path], ids


class ListingError(Exception):
    """A folder could not be listed."""


class ShareCrawl:
    def __init__(
        self,
        ctx: JobContext,
        opts: CloudNextcloudPublicOptions,
        share: Share,
        state: NextcloudState,
        package: PackageWriter,
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        self.share = share
        self.state = state
        self.package = package
        self.client = DavClient(ctx)
        self.types = TypeFilter(opts.skip_types, opts.accept_types)
        self.tally = state.counts()
        self.bytes_done = state.saved_bytes()
        self.errors = 0
        self.endpoint: Endpoint

    async def run(self) -> RunOutput:
        kind = self.state.meta("endpoint")
        if kind is None:
            endpoint, start = await self.client.find_endpoint(self.share, self.opts.endpoint)
            self.endpoint = endpoint
            self.state.set_meta("endpoint", endpoint.kind)
            self.state.set_meta("start", start.kind)
            # a shared file keeps its own name; at the share root it comes with the download
            rel = "" if start.kind == "folder" else posixpath.basename(start.path)
            self.state.add(start, rel, 0, None)
            self.tally = self.state.counts()
            self.ctx.events.emit(
                "log",
                level="info",
                message=f"share {self.share.page_url}: {start.kind} over {endpoint.kind}",
            )
        else:
            self.endpoint = next(e for e in self.share.endpoints() if e.kind == kind)
            self.ctx.events.emit("log", level="info", message="share: continuing the saved walk")

        stop: str | None = None
        while True:
            stop = self._limit_reached()
            if stop:
                break
            item = self.state.next("file")
            if item is not None:
                await self._download(item)
                continue
            folder = self.state.next("folder")
            if folder is None:
                break
            await self._list(folder)

        written = self._write_log()
        if written:
            self.package.register(written, "log", "text/tab-separated-values")
        return self._output(stop)

    def _limit_reached(self) -> str | None:
        if not (self.tally[("file", "queued")] or self.tally[("folder", "queued")]):
            return None
        if self.opts.max_files is not None and self.tally[("file", "done")] >= self.opts.max_files:
            return "max_files"
        if self.opts.max_total_bytes is not None and self.bytes_done >= self.opts.max_total_bytes:
            return "max_total_bytes"
        return None

    def _move(self, kind: str, to: str) -> None:
        self.tally[(kind, "queued")] -= 1
        self.tally[(kind, to)] += 1

    def _fail(self, item: Item, reason: str, url: str) -> None:
        self.errors += 1
        self.state.fail(item, reason)
        self._move(item.kind, "failed")
        self.ctx.events.warning(f"{url}: {reason}")

    async def _list(self, folder: Item) -> None:
        url = self.endpoint.url(folder.path, folder=True)
        try:
            entries, ids = await self.client.list_folder_recorded(self.endpoint, folder.path)
        except ListingError as exc:
            self._fail(folder, f"listing: {exc}", url)
            return
        added = 0
        for entry in entries:
            added += self._queue(folder, entry)
        self.state.done(folder, self._folder_entity(folder, url, len(entries), ids or {}))
        self._move("folder", "done")
        self.ctx.events.progress(
            "list",
            done=self.tally[("folder", "done")],
            total=self.tally[("folder", "done")] + self.tally[("folder", "queued")],
            current=url,
            message=f"{len(entries)} entries, {added} queued",
        )

    def _queue(self, folder: Item, entry: DavEntry) -> int:
        name = posixpath.basename(entry.path)
        if not name:
            return 0
        rel = posixpath.join(folder.rel, name) if folder.rel else name
        reason = None
        if entry.kind == "folder":
            if self._excluded(rel):
                reason = "exclude"
            elif folder.depth >= self.opts.max_depth:
                reason = "max_depth"
        else:
            reason = self._file_reason(rel, entry.size)
        state = "skipped" if reason else "queued"
        if not self.state.add(
            entry, rel, folder.depth + 1, folder.entity_id, state=state, reason=reason
        ):
            return 0
        self.tally[(entry.kind, state)] += 1
        return 0 if reason else 1

    def _excluded(self, rel: str) -> bool:
        return any(fnmatch.fnmatchcase(rel, pattern) for pattern in self.opts.exclude)

    def _file_reason(self, rel: str, size: int | None) -> str | None:
        if self._excluded(rel):
            return "exclude"
        if self.opts.include and not any(
            fnmatch.fnmatchcase(rel, pattern) for pattern in self.opts.include
        ):
            return "include"
        type_reason = self.types.by_url("https://host/" + posixpath.basename(rel))
        if type_reason:
            return type_reason
        limit = self.opts.max_file_bytes
        if size is not None and limit is not None and size > limit:
            return "max_file_bytes"
        return None

    async def _download(self, item: Item) -> None:
        url = self.endpoint.url(item.path)
        fetched = await self.client.request(url, headers=self.endpoint.headers(), record=False)
        captured = fetched.captured
        try:
            if captured.status != 200 or captured.truncated:
                self.client.record(captured)
                if captured.status == 200:
                    reason = f"truncated_{captured.truncated}"
                else:
                    message = dav_error(fetched.read(100_000))
                    reason = f"http_{captured.status}" + (f": {message}" if message else "")
                    if captured.status == 403:
                        # "hide download" shares forbid downloads; Maruvan does not go around it
                        reason += " (downloads may be disabled for this share)"
                self._fail(item, reason, url)
                return
            self._save(item, url, captured)
        finally:
            fetched.discard()

    def _save(self, item: Item, url: str, captured: Captured) -> None:
        size = captured.size
        # a share of one file has no name in its WebDAV path: the server sends it
        name = posixpath.basename(item.path) or filename_from(
            captured.url, captured.header("content-disposition")
        )
        computed = _digests(captured.body_path)
        expected = {a: v for a, v in item.checksums.items() if a in VERIFIED}
        checksum_match = all(computed[a] == v for a, v in expected.items()) if expected else None
        if checksum_match is False:
            self.ctx.events.warning(f"{url}: the content does not match the server checksums")
        if item.size is not None and size != item.size:
            self.ctx.events.warning(
                f"{url}: received {size} bytes, the listing said {item.size}; "
                "the file may have changed"
            )
        mime = _mime(captured) or item.content_type
        policy = self.opts.payload_policy
        if policy == "auto":
            policy = "both" if size <= self.opts.payload_threshold else "files-only"
        local = None
        if policy in ("both", "files-only"):
            local = self._local_path(item, name)
            _copy(captured.body_path, self.package.path(local))
            self.package.register(local, "file", mime)
        recorder = self.ctx.recorder
        assert recorder is not None
        if policy in ("both", "warc-only"):
            ids = self.client.record(captured) or {}
            record_id, warc_file = ids.get("response", ""), ids.get("file", "")
        else:
            meta = recorder.write_request_and_metadata(
                method="GET",
                url=captured.url,
                request_headers=captured.request_headers,
                fields={
                    "response-status": f"{captured.status} {captured.reason}",
                    **{
                        f"response-header-{k.lower()}": v
                        for k, v in mask_headers(captured.response_headers, recorder.masked_headers)
                    },
                    "payload-sha256": captured.sha256,
                    **({"server-ip-address": captured.ip} if captured.ip else {}),
                    "payload-length": size,
                    "payload-stored-at": f"data/{local}",
                },
            )
            record_id, warc_file = meta["metadata"], meta["file"]
        entity = self._file_entity(
            item,
            url,
            title=name,
            local=local,
            size=size,
            mime=mime,
            sha256=captured.sha256,
            expected=expected,
            checksum_match=checksum_match,
            warc_file=warc_file,
            record_id=record_id,
        )
        self.state.done(item, entity, size)
        self._move("file", "done")
        self.bytes_done += size
        self.ctx.events.progress(
            "download",
            done=self.tally[("file", "done")],
            total=self.tally[("file", "done")] + self.tally[("file", "queued")],
            bytes_=self.bytes_done,
            current=url,
        )

    def _local_path(self, item: Item, name: str) -> str:
        """``files/<path relative to the start folder>`` with safe names (FR-STO-12)."""
        if item.local:
            return item.local
        segments = [safe_filename(s) for s in (item.rel or name).split("/") if s] or ["download"]
        local = "files/" + "/".join(segments)
        stem, dot, ext = local.rpartition(".")
        if not dot or "/" in ext:
            stem, ext = local, ""
        counter = 1
        while self.state.local_taken(local, item) or (self.package.data / local).exists():
            local = f"{stem}-{counter}.{ext}" if ext else f"{stem}-{counter}"
            counter += 1
        self.state.set_local(item, local)
        return local

    def _raw_ref(self, warc_file: str, record_id: str) -> dict[str, str]:
        return {
            "capture_id": self.ctx.capture_id,
            "artifact": f"data/api/{warc_file}",
            "locator": record_id,
        }

    def _folder_entity(
        self, folder: Item, url: str, entries: int, ids: dict[str, str]
    ) -> dict[str, Any]:
        title = posixpath.basename(folder.path) or self.share.token
        extra: dict[str, Any] = {"path": folder.path, "entries": entries}
        if folder.size is not None:
            extra["size"] = folder.size
        if folder.file_id:
            extra["file_id"] = folder.file_id
        native = self._native_id(folder)
        return {
            "id": folder.entity_id,
            "project_id": self.ctx.project_id,
            "kind": "folder",
            "platform": "nextcloud",
            "native_id": native,
            "url": url,
            "parent_id": folder.parent_entity,
            "author": None,
            "created_at": None,
            "title": title,
            "file": None,
            "extra": extra,
            "raw_ref": self._raw_ref(ids.get("file", ""), ids.get("response", "")),
            "first_seen_capture_id": self.ctx.capture_id,
            "last_seen_capture_id": self.ctx.capture_id,
            "deleted_detected_at": None,
            "content_hash": "sha256:"
            + hashlib.sha256(f"{native} {folder.etag or ''}".encode()).hexdigest(),
        }

    def _native_id(self, item: Item) -> str:
        """The server's file id when known (stable across renames), else the share path."""
        if item.file_id:
            return f"{self.share.origin}{self.share.root}#fileid={item.file_id}"
        return f"{self.share.page_url}?path={item.path}"

    def _file_entity(
        self,
        item: Item,
        url: str,
        *,
        title: str,
        local: str | None,
        size: int,
        mime: str | None,
        sha256: str,
        expected: dict[str, str],
        checksum_match: bool | None,
        warc_file: str,
        record_id: str,
    ) -> dict[str, Any]:
        file_info = None
        if local is not None:
            file_info = {
                "path": f"data/{local}",
                "size": size,
                "mime": mime,
                "sha256": sha256,
                "source_checksums": expected,
                "checksum_match": checksum_match,
            }
        extra: dict[str, Any] = {"path": item.path}
        if item.size is not None:
            extra["listed_size"] = item.size
        if item.etag:
            extra["etag"] = item.etag
        if item.file_id:
            extra["file_id"] = item.file_id
        if item.checksums:
            extra["server_checksums"] = item.checksums
        return {
            "id": item.entity_id,
            "project_id": self.ctx.project_id,
            "kind": "file",
            "platform": "nextcloud",
            "native_id": self._native_id(item),
            "url": url,
            "parent_id": item.parent_entity,
            "author": None,
            "created_at": item.modified,
            "title": title,
            "file": file_info,
            "extra": extra,
            "raw_ref": self._raw_ref(warc_file, record_id),
            "first_seen_capture_id": self.ctx.capture_id,
            "last_seen_capture_id": self.ctx.capture_id,
            "deleted_detected_at": None,
            "content_hash": f"sha256:{sha256}",
        }

    def _write_log(self) -> str | None:
        rows = self.state.not_saved()
        if not rows:
            return None
        relpath = "logs/skipped.tsv"
        with self.package.path(relpath).open("w", encoding="utf-8", newline="") as fh:
            fh.write("\t".join(SKIPPED_LOG_HEADER) + "\n")
            for path, reason in rows:
                cells = (path, self.endpoint.url(path), reason)
                fh.write("\t".join(c.replace("\t", " ").replace("\n", " ") for c in cells) + "\n")
        return relpath

    def _output(self, stop: str | None) -> RunOutput:
        counts = self.state.counts()
        entities = self.state.entities()
        skipped: list[dict[str, Any]] = [
            {"reason": reason, "count": count}
            for reason, count in sorted(self.state.reasons("skipped").items())
        ]
        failed: list[dict[str, Any]] = [
            {"reason": f"failed:{reason.split(':', 1)[0]}", "count": count}
            for reason, count in sorted(self.state.reasons("failed").items())
        ]
        mismatches = sum(
            1
            for e in entities
            if e["kind"] == "file" and e["file"] and e["file"]["checksum_match"] is False
        )
        if failed and not entities:
            # the shared folder or file itself failed: there is no capture of it (exit code 8)
            reasons = "; ".join(sorted(self.state.reasons("failed")))
            raise Unavailable(f"{self.share.page_url}: nothing was saved ({reasons})")
        partial = stop is not None or bool(failed)
        coverage: dict[str, Any] = {
            "complete": not partial,
            "endpoint": self.endpoint.kind,
            "start": self.state.meta("start"),
            "skipped": skipped + failed,
        }
        if mismatches:
            coverage["checksum_mismatches"] = mismatches
        if stop:
            coverage["stopped_by"] = stop
            coverage["folders_left"] = counts[("folder", "queued")]
            coverage["files_left"] = counts[("file", "queued")]
        output = RunOutput(
            entities=entities,
            stats={
                "entities": dict(Counter(str(e["kind"]) for e in entities)),
                "folders": counts[("folder", "done")],
                "files": counts[("file", "done")],
                "bytes": self.state.saved_bytes(),
                "errors": self.errors,
            },
            coverage=coverage,
            status="partial" if partial else "complete",
        )
        messages = []
        if stop:
            messages.append(
                f"stopped: {stop}; {coverage['files_left']} files and "
                f"{coverage['folders_left']} folders left; raise the limit in the strategy "
                "options to save more"
            )
        if failed:
            total = sum(int(entry["count"]) for entry in failed)
            none = ", no file was saved" if not counts[("file", "done")] else ""
            messages.append(
                f"{total} folders or files could not be saved{none}: see logs/skipped.tsv"
            )
        if messages:
            output.message = "; ".join(messages)
        if mismatches:
            output.exit_code = int(ExitCode.INVALID)
            output.message = (
                f"{mismatches} files do not match the checksums of the server; they are saved, "
                "check the source"
            )
        return output


def _digests(path: Path) -> dict[str, str]:
    sha1 = hashlib.sha1(usedforsecurity=False)
    md5 = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            sha1.update(chunk)
            md5.update(chunk)
    return {"sha1": sha1.hexdigest(), "md5": md5.hexdigest()}


def _copy(source: Path, target: Path) -> None:
    with source.open("rb") as src, target.open("wb") as dst:
        while chunk := src.read(1 << 20):
            dst.write(chunk)


def _mime(captured: Captured) -> str | None:
    value = captured.header("content-type")
    return value.split(";", 1)[0].strip() if value else None


__all__ = ["CloudNextcloudPublic", "CloudNextcloudPublicOptions", "NextcloudState"]
