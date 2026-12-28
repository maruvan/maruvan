"""Strategy ``storage.s3.public``: a public bucket of S3-compatible storage (catalog 1.12).

The bucket is listed page by page with ``ListObjectsV2`` without a signature
(``GET /?list-type=2``, ``continuation-token``); a server that answers in the V1 form is
continued with ``marker``. Objects of a page are downloaded before the next page is asked,
so the queue stays small on buckets with millions of keys. Every listing page and object
is an HTTP exchange in ``data/api/s3-*.warc.gz``; objects also go to ``files/`` with the key
as the path (FR-REC-04 decides). The ETag of a simple upload is the MD5 of the object and is
checked. State lives in ``.tmp/s3.sqlite``: an interrupted capture continues after the last
listed key and skips saved objects.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import posixpath
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ByteSize, ConfigDict, Field, field_validator

from maruvan_core.context import JobContext
from maruvan_core.errors import AccessDenied, ConnectionLost, Unavailable
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import Captured, error_class
from maruvan_core.ids import new_id
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
)
from maruvan_core.warc import mask_headers

from ..file_http import mime_of, safe_filename
from ..filetypes import TypeFilter, check_rule
from ..formats import extra_schema
from ..listed import MAX_LOST, NOTES_UNREAD, area, present, same
from ..payload import PayloadPolicy, choose_policy
from ..saved_files import SavedBody, numbered_names
from ..unchanged import Unchanged
from .bucket import (
    MAX_LISTING_BYTES,
    BucketRef,
    ListingRefused,
    ListPage,
    NotAListing,
    ObjectInfo,
    Style,
    parse_error,
    parse_listing,
    resolve,
)
from .entities import (
    checksum_match,
    file_entity,
    folder_entity,
    folder_url,
    listed_mark,
    saved_mark,
)

DEFAULT_RPS = 2.0
MAX_REDIRECTS = 5
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
ARCHIVED_CLASSES = frozenset({"GLACIER", "DEEP_ARCHIVE"})
"""Storage classes whose objects must be restored before a GET: not readable anonymously."""
SKIPPED_LOG_HEADER = ("key", "url", "reason")
ESTIMATE_PAGES = 3
"""Listing pages a dry run reads: the estimate of a larger bucket is a lower bound."""


class StorageS3PublicOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    style: Literal["auto", "path", "virtual"] = Field(
        default="auto",
        description=(
            "Addressing: virtual (bucket in the host name), path (bucket as the first path "
            "segment) or auto: known hosts decide, other servers are tried path style first."
        ),
    )
    include: list[str] = Field(
        default_factory=list,
        description=(
            "Glob patterns (fnmatch) for keys relative to the prefix of the link: when set, "
            "only matching objects are saved."
        ),
    )
    exclude: list[str] = Field(
        default_factory=list,
        description="Glob patterns for keys relative to the prefix: matching objects are skipped.",
    )
    skip_types: list[str] = Field(
        default_factory=list,
        description="Categories, MIME types or extensions of objects to skip (FR-CRW-07).",
    )
    accept_types: list[str] = Field(
        default_factory=list,
        description="When set, only objects of these types are saved (FR-CRW-07).",
    )
    max_file_bytes: ByteSize | None = Field(
        default=None, description="Skip objects larger than this."
    )
    max_files: int | None = Field(default=None, ge=1, description="Stop after this many objects.")
    max_total_bytes: ByteSize | None = Field(
        default=None, description="Stop after saving this many bytes of objects."
    )
    payload_policy: PayloadPolicy = Field(
        default="auto",
        description=(
            "Where object bodies go: files/ and WARC (both), only one of them, or auto: "
            "both up to payload_threshold, files-only above it and for a file that an earlier "
            "capture has too (FR-REC-04, FR-STO-07)."
        ),
    )
    payload_threshold: ByteSize = Field(default=ByteSize(100_000_000))
    page_size: int = Field(
        default=1000, ge=1, le=1000, description="Keys per listing request (max-keys)."
    )

    @field_validator("skip_types", "accept_types")
    @classmethod
    def _types(cls, value: list[str]) -> list[str]:
        return [check_rule(rule) for rule in value]


@dataclass(frozen=True)
class Item:
    id: int
    key: str
    rel: str
    size: int | None
    etag: str | None
    last_modified: str | None
    storage_class: str | None
    parent_entity: str | None
    entity_id: str
    local: str | None

    @property
    def listed(self) -> ObjectInfo:
        """What the listing said about the object."""
        return ObjectInfo(self.key, self.size, self.etag, self.last_modified, self.storage_class)


class S3State:
    """Durable state of a bucket capture: listing position, objects and virtual folders."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS objects (id INTEGER PRIMARY KEY, key TEXT UNIQUE,"
        " rel TEXT, size INTEGER, etag TEXT, last_modified TEXT, storage_class TEXT,"
        " parent_entity TEXT, entity_id TEXT, state TEXT DEFAULT 'queued', reason TEXT,"
        " local TEXT, bytes INTEGER, entity TEXT)",
        "CREATE INDEX IF NOT EXISTS objects_state ON objects (state)",
        "CREATE TABLE IF NOT EXISTS folders (prefix TEXT PRIMARY KEY, entity_id TEXT, entity TEXT)",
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

    def set_meta(self, **values: str | None) -> None:
        for key, value in values.items():
            if value is None:
                self.db.execute("DELETE FROM meta WHERE key = ?", (key,))
            else:
                self.db.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value)
                )

    def folder(self, prefix: str) -> str | None:
        row = self.db.execute(
            "SELECT entity_id FROM folders WHERE prefix = ?", (prefix,)
        ).fetchone()
        return None if row is None else str(row[0])

    def add_folder(self, prefix: str, entity: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO folders (prefix, entity_id, entity) VALUES (?, ?, ?)",
            (prefix, entity["id"], json.dumps(entity, ensure_ascii=False)),
        )

    def add(
        self,
        info: ObjectInfo,
        rel: str,
        parent_entity: str | None,
        *,
        state: str = "queued",
        reason: str | None = None,
    ) -> bool:
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO objects (key, rel, size, etag, last_modified, storage_class,"
            " parent_entity, entity_id, state, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                info.key,
                rel,
                info.size,
                info.etag,
                info.last_modified,
                info.storage_class,
                parent_entity,
                new_id("ent"),
                state,
                reason,
            ),
        )
        return cursor.rowcount > 0

    def next(self) -> Item | None:
        row = self.db.execute(
            "SELECT id, key, rel, size, etag, last_modified, storage_class, parent_entity,"
            " entity_id, local FROM objects WHERE state = 'queued' ORDER BY id LIMIT 1"
        ).fetchone()
        return None if row is None else Item(*row)

    def set_local(self, item: Item, local: str) -> None:
        self.db.execute("UPDATE objects SET local = ? WHERE id = ?", (local, item.id))

    def local_taken(self, local: str, item: Item) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM objects WHERE local = ? AND id != ?", (local, item.id)
        ).fetchone()
        return row is not None

    def done(self, item: Item, entity: dict[str, Any], size: int) -> None:
        self.db.execute(
            "UPDATE objects SET state = 'done', entity = ?, bytes = ? WHERE id = ?",
            (json.dumps(entity, ensure_ascii=False), size, item.id),
        )

    def fail(self, item: Item, reason: str) -> None:
        self.db.execute(
            "UPDATE objects SET state = 'failed', reason = ? WHERE id = ?", (reason, item.id)
        )

    def requeue(self, items: list[Item]) -> None:
        self.db.executemany(
            "UPDATE objects SET state = 'queued', reason = NULL WHERE id = ?",
            [(item.id,) for item in items],
        )

    def counts(self) -> Counter[str]:
        rows = self.db.execute("SELECT state, COUNT(*) FROM objects GROUP BY state")
        return Counter({state: count for state, count in rows})

    def saved_bytes(self) -> int:
        row = self.db.execute(
            "SELECT COALESCE(SUM(bytes), 0) FROM objects WHERE state = 'done'"
        ).fetchone()
        return int(row[0])

    def reasons(self, state: str) -> Counter[str]:
        rows = self.db.execute(
            "SELECT reason, COUNT(*) FROM objects WHERE state = ? GROUP BY reason", (state,)
        )
        return Counter({str(reason): count for reason, count in rows})

    def entities(self) -> list[dict[str, Any]]:
        folders = [
            json.loads(row[0])
            for row in self.db.execute("SELECT entity FROM folders ORDER BY rowid")
        ]
        objects = [
            json.loads(row[0])
            for row in self.db.execute(
                "SELECT entity FROM objects WHERE entity IS NOT NULL ORDER BY id"
            )
        ]
        return folders + objects

    def without_entity(self) -> list[tuple[str, str, str, str | None]]:
        """``(key, rel, state, reason)`` of every listed key that was not saved, also of those
        that are still in the queue."""
        return self.db.execute(
            "SELECT key, rel, state, reason FROM objects WHERE state NOT IN ('done', 'same') "
            "ORDER BY id"
        ).fetchall()

    def unchanged(self) -> list[tuple[str, str, int, str | None, str]]:
        """``(key, rel, size, last_modified, capture)`` of what an earlier capture has."""
        return self.db.execute(
            "SELECT key, rel, size, last_modified, reason FROM objects WHERE state = 'same' "
            "ORDER BY id"
        ).fetchall()

    def not_saved(self) -> list[tuple[str, str]]:
        rows = self.db.execute(
            "SELECT key, state, reason FROM objects WHERE state IN ('skipped', 'failed') "
            "ORDER BY id"
        )
        return [(str(key), f"{state}:{reason}") for key, state, reason in rows]


class StorageS3Public:
    id: ClassVar[str] = "storage.s3.public"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Открытый бакет S3",
        "en": "Public S3 bucket",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Листинг открытого бакета S3, MinIO, Yandex Object Storage без подписи и загрузка "
            "объектов: обмен в WARC, файлы по ключам, сверка MD5 по ETag, продолжение после "
            "остановки"
        ),
        "en": (
            "List a public bucket of S3, MinIO or Yandex Object Storage without a signature "
            "and download its objects: exchanges in WARC, files by key, MD5 checked against "
            "the ETag, resume after a stop"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Все ключи бакета или префикса",
            "MD5 сверяется с ETag",
        ),
        "en": (
            "Every key of the bucket or the prefix",
            "MD5 is checked against the ETag",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Только бакеты, у которых открыт список файлов",),
        "en": ("Only buckets that allow public listing",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"storage.s3"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {"incremental", "resumable", "warc_output"}
    )
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:client_cert"})
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file", "folder"}),
        platform="s3",
        extra_schema=extra_schema("storage.s3.public"),
    )
    Options: ClassVar[type[BaseModel]] = StorageS3PublicOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if not candidate.resource_type.startswith("storage.s3"):
            return Assessment(applicable=False)
        estimate = dict(candidate.estimate)
        if estimate.get("files") == 0:
            estimate["requests"] = 1  # the listing of an empty bucket
        return Assessment(
            applicable=True,
            rating=Rating(completeness=1, speed=0.8, reliability=0.9),
            estimate=estimate,
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = StorageS3PublicOptions.model_validate(options.model_dump())
        types = TypeFilter(opts.skip_types, opts.accept_types)
        client = S3Client(ctx, record=False)
        ref, _ = await client.resolve(candidate.canonical_url, opts)
        keys = objects = size = 0
        skipped: Counter[str] = Counter()
        token: str | None = None
        after: str | None = None
        truncated = True
        pages = 0
        version = 2
        while truncated and pages < ESTIMATE_PAGES:
            page = await client.list_page(ref, opts.page_size, token, after, version=version)
            version = page.version
            pages += 1
            keys += len(page.objects)
            # the same rules as the run: only keys it would download are counted
            for info in page.objects:
                reason = skip_reason(info, relative_key(info.key, ref.prefix), opts, types)
                if reason:
                    skipped[reason] += 1
                else:
                    objects += 1
                    size += info.size or 0
            truncated = page.truncated
            token = page.next_token
            after = page.objects[-1].key if page.objects else None
            if not page.objects:
                break
        warnings = []
        if truncated:
            warnings.append(
                f"the bucket has more than {keys} keys: the estimate covers only the {pages} "
                f"listing pages read, where {objects} of {keys} keys pass the filters"
            )
        if opts.max_files is not None and objects > opts.max_files:
            warnings.append(f"the run stops after max_files ({opts.max_files} objects)")
        if opts.max_total_bytes is not None and size > opts.max_total_bytes:
            warnings.append(f"the run stops after max_total_bytes ({opts.max_total_bytes} bytes)")
        return {
            "bucket": ref.name,
            "prefix": ref.prefix,
            "style": ref.style,
            "listing": {"pages_read": pages, "keys_listed": keys, "complete": not truncated},
            "estimate": {
                "files": None if truncated else objects,
                "bytes": None if truncated else size,
                "files_at_least": objects,
                "bytes_at_least": size,
                "requests": None if truncated else objects + pages + 1,
            },
            "skipped": [
                {"reason": reason, "count": count} for reason, count in sorted(skipped.items())
            ],
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = StorageS3PublicOptions.model_validate(options.model_dump())
        package = ctx.require_package()
        ctx.start_warc("api", prefix="s3")
        state = S3State(package.tmp / "s3.sqlite")
        try:
            with Unchanged(ctx, saved_mark) as unchanged:
                crawl = S3Crawl(ctx, opts, state, package, unchanged)
                return await crawl.run(candidate.canonical_url)
        finally:
            state.close()


@dataclass
class Fetched:
    """A response whose body is in a temporary file; the caller records and removes it."""

    captured: Captured
    record_ids: dict[str, str] | None = None

    @property
    def status(self) -> int:
        return self.captured.status

    def read(self) -> bytes:
        return self.captured.body_path.read_bytes()

    def discard(self) -> None:
        self.captured.body_path.unlink(missing_ok=True)


class S3Client:
    """Anonymous requests to the storage: paced, redirects followed, exchanges recorded."""

    def __init__(self, ctx: JobContext, *, record: bool = True) -> None:
        self.ctx = ctx
        self.record_enabled = record
        rps = float(ctx.network.get("per_host_rps") or DEFAULT_RPS)
        self.interval = 1.0 / rps if rps > 0 else 0.0
        self.requests = 0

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
            )

    async def get(self, url: str, *, max_bytes: int | None = None, record: bool = True) -> Fetched:
        """GET following redirects; hops are recorded, the final answer when ``record``."""
        target = url
        for _ in range(MAX_REDIRECTS + 1):
            await self._turn(target)
            captured = await self.ctx.http.capture(target, max_bytes=max_bytes)
            self.requests += 1
            location = captured.location
            if captured.status in REDIRECT_STATUSES and location:
                self.record(captured)
                captured.body_path.unlink(missing_ok=True)
                target = location
                continue
            ids = self.record(captured) if record else None
            return Fetched(captured, ids)
        raise Unavailable(f"too many redirects starting at {url}")

    async def get_bytes(self, url: str) -> tuple[int, bytes]:
        fetched = await self.get(url, max_bytes=MAX_LISTING_BYTES)
        try:
            return fetched.status, fetched.read()
        finally:
            fetched.discard()

    async def resolve(self, url: str, opts: StorageS3PublicOptions) -> tuple[BucketRef, ListPage]:
        style: Style | None = None if opts.style == "auto" else opts.style
        try:
            return await resolve(url, self.get_bytes, style=style)
        except ListingRefused as exc:
            raise self.ctx.http.refusal(exc.url, exc.status) from None
        except NotAListing as exc:
            text = str(exc)
            if "AccessDenied" in text or "AllAccessDisabled" in text:
                raise AccessDenied(
                    f"the bucket does not allow public listing ({text}); save known object "
                    "links with file.http"
                ) from None
            raise Unavailable(f"no listable bucket at {url}: {text}") from None

    async def list_page(
        self,
        ref: BucketRef,
        page_size: int,
        token: str | None,
        after: str | None,
        *,
        version: int,
    ) -> ListPage:
        page, _ = await self.list_page_recorded(ref, page_size, token, after, version=version)
        return page

    async def list_page_recorded(
        self,
        ref: BucketRef,
        page_size: int,
        token: str | None,
        after: str | None,
        *,
        version: int,
    ) -> tuple[ListPage, dict[str, str] | None]:
        params = {"list-type": "2", "max-keys": str(page_size)}
        if ref.prefix:
            params["prefix"] = ref.prefix
        if version == 1:
            if after:
                params["marker"] = after
        elif token:
            params["continuation-token"] = token
        elif after:
            params["start-after"] = after
        fetched = await self.get(ref.listing_url(params), max_bytes=MAX_LISTING_BYTES)
        try:
            body = fetched.read()
        finally:
            fetched.discard()
        if fetched.status != 200:
            error = parse_error(body)
            detail = f"{error.code}: {error.message}" if error else f"HTTP {fetched.status}"
            raise ListingError(detail)
        try:
            return parse_listing(body), fetched.record_ids
        except NotAListing as exc:
            raise ListingError(str(exc)) from None


class ListingError(Exception):
    """A listing page could not be read."""


class S3Crawl:
    def __init__(
        self,
        ctx: JobContext,
        opts: StorageS3PublicOptions,
        state: S3State,
        package: PackageWriter,
        unchanged: Unchanged,
    ) -> None:
        self.ctx = ctx
        self.unchanged = unchanged
        self.opts = opts
        self.state = state
        self.package = package
        self.client = S3Client(ctx)
        self.types = TypeFilter(opts.skip_types, opts.accept_types)
        self.tally = state.counts()
        self.bytes_done = state.saved_bytes()
        self.errors = 0
        self.lost: list[Item] = []
        """The objects in a row whose answers broke off."""
        self.ref: BucketRef

    async def run(self, url: str) -> RunOutput:
        base = self.state.meta("base")
        if base is None:
            ref, _ = await self.client.resolve(url, self.opts)
            self.ref = ref
            self.state.set_meta(base=ref.base, name=ref.name, prefix=ref.prefix, style=ref.style)
            self.state.set_meta(**{NOTES_UNREAD: "1"})
            self.ctx.events.emit(
                "log",
                level="info",
                message=f"S3 bucket {ref.name} ({ref.style} style), prefix {ref.prefix!r}",
            )
        else:
            style: Style = "path" if self.state.meta("style") == "path" else "virtual"
            self.ref = BucketRef(
                base, self.state.meta("name") or "", self.state.meta("prefix") or "", style
            )
            self.ctx.events.emit("log", level="info", message="S3: continuing the saved listing")

        stop: str | None = None
        while True:
            stop = self._limit_reached()
            if stop:
                break
            item = self.state.next()
            if item is not None:
                await self._download(item)
                continue
            if self.state.meta("listing_done"):
                break
            try:
                await self._list_next()
            except ListingError as exc:
                if not self.state.meta("pages"):
                    raise Unavailable(f"{self.ref.base}: {exc}") from None
                self.errors += 1
                self.ctx.events.warning(f"listing stopped: {exc}")
                stop = "listing_error"
                break

        written = self._write_log()
        if written:
            self.package.register(written, "log", "text/tab-separated-values")
        return self._output(stop)

    def _limit_reached(self) -> str | None:
        if not self.tally["queued"] and self.state.meta("listing_done"):
            return None
        if self.opts.max_files is not None and self.tally["done"] >= self.opts.max_files:
            return "max_files"
        if self.opts.max_total_bytes is not None and self.bytes_done >= self.opts.max_total_bytes:
            return "max_total_bytes"
        return None

    async def _list_next(self) -> None:
        version = int(self.state.meta("version") or 2)
        token = self.state.meta("token")
        after = self.state.meta("after")
        page, ids = await self.client.list_page_recorded(
            self.ref, self.opts.page_size, token, after, version=version
        )
        pages = int(self.state.meta("pages") or 0) + 1
        record = ids["response"] if ids else ""
        warc_file = ids["file"] if ids else ""
        root = self._root_folder(record, warc_file)
        queued = 0
        for info in page.objects:
            queued += self._queue(info, root, record, warc_file)
        last = page.objects[-1].key if page.objects else None
        done = not page.truncated
        if page.truncated and not page.next_token and (last is None or last == after):
            # a server that claims more keys but does not move on would loop forever
            self.ctx.events.warning("the listing claims more keys but gives no way to continue")
            done = True
            self.state.set_meta(listing_cut="1")
        self.state.set_meta(
            version=str(page.version),
            token=page.next_token if page.version == 2 else None,
            after=last or after,
            pages=str(pages),
            listing_done="1" if done else None,
        )
        self.ctx.events.progress(
            "list",
            done=pages,
            current=self.ref.listing_url({"prefix": self.ref.prefix}),
            message=f"{len(page.objects)} keys, {queued} queued",
        )

    def _root_folder(self, record: str, warc_file: str) -> str:
        entity_id = self.state.folder(self.ref.prefix)
        if entity_id is not None:
            return entity_id
        return self._add_folder(self.ref.prefix, None, record, warc_file)

    def _add_folder(self, prefix: str, parent: str | None, record: str, warc_file: str) -> str:
        entity_id = new_id("ent")
        entity = folder_entity(
            self.ctx,
            entity_id,
            self.ref,
            prefix,
            parent=parent,
            warc_file=warc_file,
            record_id=record,
        )
        self.state.add_folder(prefix, entity)
        return entity_id

    def _folder_for(self, rel: str, root: str, record: str, warc_file: str) -> str:
        """The entity of the virtual folder that holds ``rel``, created with its parents."""
        parent = root
        for prefix in folders_of(rel, self.ref.prefix):
            parent = self.state.folder(prefix) or self._add_folder(
                prefix, parent, record, warc_file
            )
        return parent

    def _queue(self, info: ObjectInfo, root: str, record: str, warc_file: str) -> int:
        rel = relative_key(info.key, self.ref.prefix)
        reason = skip_reason(info, rel, self.opts, self.types)
        # skipped keys get no folders: a folder of nothing saved would only be noise
        parent = None if reason else self._folder_for(rel, root, record, warc_file)
        held = None
        if reason is None:
            held = self.unchanged.capture_of(self.ref.object_url(info.key), listed_mark(info))
        state = "same" if held else "skipped" if reason else "queued"
        if not self.state.add(info, rel, parent, state=state, reason=held or reason):
            return 0
        self.tally[state] += 1
        return 1 if state == "queued" else 0

    def _move(self, to: str) -> None:
        self.tally["queued"] -= 1
        self.tally[to] += 1

    async def _download(self, item: Item) -> None:
        url = self.ref.object_url(item.key)
        try:
            fetched = await self.client.get(url, record=False)
        except ConnectionLost as exc:
            self._lose(item, exc)
            return
        self.lost.clear()
        captured = fetched.captured
        try:
            if captured.status != 200 or captured.truncated:
                error = parse_error(fetched.read()[:100_000]) if captured.status != 200 else None
                self.client.record(captured)
                reason = (
                    f"truncated_{captured.truncated}"
                    if captured.status == 200
                    else f"http_{captured.status}" + (f"_{error.code}" if error else "")
                )
                self.errors += 1
                self.state.fail(item, reason)
                self._move("failed")
                self.ctx.events.warning(f"{url}: {reason}")
                return
            await self._save(item, url, captured)
        finally:
            fetched.discard()

    def _lose(self, item: Item, exc: ConnectionLost) -> None:
        """Leave out an object whose answer broke off: one that always does would stop every
        run. ``MAX_LOST`` of them in a row are a matter of the server: they go back to the
        queue, and the run ends."""
        self.lost.append(item)
        if len(self.lost) >= MAX_LOST:
            self.state.requeue(self.lost)
            raise exc
        self.errors += 1
        self.state.fail(item, error_class(exc))
        self._move("failed")
        self.ctx.events.warning(f"{exc}; the object is not saved")

    async def _save(self, item: Item, url: str, captured: Captured) -> None:
        size = captured.size
        md5 = _md5(captured.body_path)
        etag = answered_etag(captured.header("etag"))
        expected, match = checksum_match(item.listed, etag, md5)
        if match is False:
            self.errors += 1
            self.ctx.events.warning(f"{url}: MD5 {md5} does not match the ETag {expected}")
        if item.size is not None and size != item.size:
            self.ctx.events.warning(
                f"{url}: received {size} bytes, the listing said {item.size}; "
                "the object may have changed"
            )
        mime = mime_of(captured.header("content-type"))
        policy = choose_policy(
            self.package,
            self.opts.payload_policy,
            self.opts.payload_threshold,
            size,
            captured.sha256,
        )
        local = None
        if policy in ("both", "files-only"):
            local = self._local_path(item)
            target = self.package.path(local)
            _copy(captured.body_path, target)
            self.package.register(local, "file", mime, sha256=captured.sha256)
        recorder = self.ctx.recorder
        assert recorder is not None
        if policy in ("both", "warc-only"):
            ids = self.client.record(captured) or {}
            record_id = ids.get("response", "")
            warc_file = ids.get("file", "")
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
        entity = file_entity(
            self.ctx,
            item.entity_id,
            self.ref,
            item.listed,
            parent=item.parent_entity,
            etag=etag,
            md5=md5,
            body=SavedBody(local, size, mime, captured.sha256, warc_file, record_id),
        )
        self.state.done(item, entity, size)
        self._move("done")
        self.bytes_done += size
        self.ctx.events.progress(
            "download",
            done=self.tally["done"],
            total=self.tally["done"] + self.tally["queued"],
            bytes_=self.bytes_done,
            current=url,
        )

    def _local_path(self, item: Item) -> str:
        """``files/<key relative to the prefix>`` with safe names (FR-STO-12)."""
        if item.local:
            return item.local
        local = next(
            name
            for name in numbered_names(local_name(item.rel))
            if not self.state.local_taken(name, item) and not (self.package.data / name).exists()
        )
        self.state.set_local(item, local)
        return local

    def _write_log(self) -> str | None:
        rows = self.state.not_saved()
        if not rows:
            return None
        relpath = "logs/skipped.tsv"
        with self.package.path(relpath).open("w", encoding="utf-8", newline="") as fh:
            fh.write("\t".join(SKIPPED_LOG_HEADER) + "\n")
            for key, reason in rows:
                cells = (key, self.ref.object_url(key), reason)
                fh.write("\t".join(c.replace("\t", " ").replace("\n", " ") for c in cells) + "\n")
        return relpath

    def _checked(self, stop: str | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """What was named and not saved, and the area that was listed (FR-VER-04)."""
        lines = []
        folders: set[str] = set()
        for key, rel, state, reason in self.state.without_entity():
            why = f"failed:{reason}" if state == "failed" else reason or stop or state
            if not key.endswith("/"):  # else it only marks a folder
                lines.append(present("file", self.ref.object_url(key), why))
            for prefix in folders_of(rel, self.ref.prefix):
                if prefix not in folders and self.state.folder(prefix) is None:
                    lines.append(present("folder", folder_url(self.ref, prefix), "nothing_saved"))
                folders.add(prefix)
        for key, rel, size, modified, capture in self.state.unchanged():
            url = self.ref.object_url(key)
            folder = [self.ref.prefix, *folders_of(rel, self.ref.prefix)][-1]
            lines.append(
                same(
                    *("file", url, capture, ("folder", folder_url(self.ref, folder))),
                    title=posixpath.basename(key),
                    url=url,
                    size=size,
                    created_at=modified,
                )
            )
        listed = (
            self.state.meta(NOTES_UNREAD) is not None
            and self.state.meta("listing_done") is not None
            and self.state.meta("listing_cut") is None
        )
        return lines, area(folder_url(self.ref, self.ref.prefix), ()) if listed else []

    def _output(self, stop: str | None) -> RunOutput:
        counts = self.state.counts()
        entities = self.state.entities()
        skipped: list[dict[str, Any]] = [
            {"reason": reason, "count": count}
            for reason, count in sorted(self.state.reasons("skipped").items())
        ]
        failed: list[dict[str, Any]] = [
            {"reason": f"failed:{reason}", "count": count}
            for reason, count in sorted(self.state.reasons("failed").items())
        ]
        mismatches = sum(
            1
            for e in entities
            if e["kind"] == "file" and e["file"] and e["file"]["checksum_match"] is False
        )
        partial = stop is not None or bool(failed)
        coverage: dict[str, Any] = {
            "complete": not partial,
            "bucket": self.ref.name,
            "prefix": self.ref.prefix,
            "style": self.ref.style,
            "listing_version": int(self.state.meta("version") or 2),
            "listing_pages": int(self.state.meta("pages") or 0),
            "keys_listed": sum(counts.values()),
            "skipped": skipped + failed,
        }
        if mismatches:
            coverage["checksum_mismatches"] = mismatches
        if stop:
            coverage["stopped_by"] = stop
            coverage["files_left"] = counts["queued"]
            coverage["listing_finished"] = bool(self.state.meta("listing_done"))
        checked, coverage["checked"] = self._checked(stop)
        output = RunOutput(
            entities=entities,
            stats={
                "entities": dict(Counter(str(e["kind"]) for e in entities)),
                "files": counts["done"],
                "bytes": self.state.saved_bytes(),
                "errors": self.errors,
            },
            coverage=coverage,
            status="partial" if partial else "complete",
            checked=checked,
            parent_capture_id=self.ctx.previous.parent,
            mode=self.ctx.previous.mode,
        )
        messages = []
        if stop:
            left = "" if coverage["listing_finished"] else ", the listing is not finished"
            messages.append(
                f"stopped: {stop}; {coverage['files_left']} objects left{left}; raise the "
                "limit in the strategy options to save more"
            )
        if failed:
            # the listing is kept even when no object could be read: it is the inventory
            total = sum(int(item["count"]) for item in failed)
            none = ", no object was saved" if not counts["done"] else ""
            messages.append(f"{total} objects could not be saved{none}: see logs/skipped.tsv")
        if messages:
            output.message = "; ".join(messages)
        if mismatches:
            output.exit_code = int(ExitCode.INVALID)
            output.message = (
                f"{mismatches} objects do not match their ETag (MD5); they are saved, "
                "check the source"
            )
        return output


def relative_key(key: str, prefix: str) -> str:
    """The key relative to the prefix of the link, as ``include``/``exclude`` see it."""
    return key[len(prefix) :] if key.startswith(prefix) else key


def folders_of(rel: str, prefix: str) -> list[str]:
    """Key prefixes of the virtual folders below ``prefix`` that hold ``rel``."""
    segments = rel.split("/")[:-1]
    return [prefix + "/".join(segments[: n + 1]) + "/" for n in range(len(segments))]


def local_name(rel: str, safe: Callable[[str], str] = safe_filename) -> str:
    """``files/<key relative to the prefix>`` with safe names, before it is numbered."""
    return "files/" + "/".join([safe(s) for s in rel.split("/") if s] or ["download"])


def answered_etag(value: str | None) -> str | None:
    """The ``ETag`` header of an object without its quotes."""
    return (value or "").strip().strip('"') or None


def skip_reason(
    info: ObjectInfo, rel: str, opts: StorageS3PublicOptions, types: TypeFilter
) -> str | None:
    """Why a listed object is not downloaded, judged from the listing alone.

    The run and the dry-run estimate both use it, so the plan counts what the run saves.
    """
    if info.key.endswith("/"):
        return "folder_marker"
    if (info.storage_class or "").upper() in ARCHIVED_CLASSES:
        return "archived_storage_class"
    if any(fnmatch.fnmatchcase(rel, pattern) for pattern in opts.exclude):
        return "exclude"
    if opts.include and not any(fnmatch.fnmatchcase(rel, pattern) for pattern in opts.include):
        return "include"
    type_reason = types.by_url("https://host/" + posixpath.basename(info.key))
    if type_reason:
        return type_reason
    limit = opts.max_file_bytes
    if info.size is not None and limit is not None and info.size > limit:
        return "max_file_bytes"
    return None


def _md5(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _copy(source: Path, target: Path) -> None:
    with source.open("rb") as src, target.open("wb") as dst:
        while chunk := src.read(1 << 20):
            dst.write(chunk)


__all__ = ["S3State", "StorageS3Public", "StorageS3PublicOptions"]
