"""Strategy ``storage.ftp``: a folder tree or a file on an FTP server (catalog, section 3).

The crawl walks folders breadth by breadth from the start folder. Each listing is saved as a
WARC ``resource`` record with ``WARC-Target-URI: ftp://…/folder/``, each file as a
``resource`` record with its ``ftp://`` URI and, by ``payload_policy``, as a file under
``files/`` in the server's folder structure. A ``metadata`` record next to each of them keeps
the FTP control conversation (the password is never written), as Heritrix does.

The state lives in ``.tmp/ftp.sqlite`` and partial downloads in ``.tmp/ftp/``: an interrupted
capture continues where it stopped, a file continues with ``REST`` where the server supports
it. Release 0.1 of the strategy logs in anonymously; FTPS, accounts and SFTP come later.
"""

from __future__ import annotations

import asyncio
import codecs
import fnmatch
import ftplib
import json
import mimetypes
import posixpath
import sqlite3
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ByteSize, ConfigDict, Field, field_validator

from maruvan_core.context import JobContext
from maruvan_core.errors import (
    AccessDenied,
    ConnectionLost,
    Unavailable,
    Unreachable,
    UsageError,
)
from maruvan_core.http import DEFAULT_TIMEOUTS
from maruvan_core.ids import new_id
from maruvan_core.package import PackageWriter, sha256_file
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
from maruvan_core.units import parse_duration
from maruvan_core.warc import WarcRecorder

from ..file_http import safe_filename
from ..filetypes import TypeFilter, check_rule
from ..formats import extra_schema
from ..listed import NOTES_UNREAD, PARTLY_READ, area, present, same
from ..payload import PayloadPolicy, choose_policy
from ..saved_files import SavedBody, numbered_names
from ..unchanged import Unchanged
from .client import FtpTarget, RecordingFtp, reply_code
from .entities import file_entity, folder_entity, listed_mark, printable, saved_mark
from .listing import Entry, mlsd_folder_unique, parse_listing

DEFAULT_RPS = 2.0
RECONNECT_DELAY = 1.0
"""Seconds before the first reconnect; doubles with each failed attempt, at most 30."""
NETWORK_ERRORS = (OSError, EOFError, ftplib.error_temp, ftplib.error_reply, ftplib.error_proto)
"""Failures after which the strategy reconnects: drops, timeouts, 4xx replies."""
HUNG_UP = (TimeoutError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)
"""The ``OSError`` classes of a server that was there and stopped answering."""
_REST_UNSUPPORTED = ("500", "501", "502", "504")
SKIPPED_LOG_HEADER = ("path", "url", "reason")


class StorageFtpOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_depth: int = Field(
        default=30,
        ge=0,
        le=1000,
        description="Folder levels below the start folder; 0 saves only the start folder.",
    )
    include: list[str] = Field(
        default_factory=list,
        description=(
            "Glob patterns (fnmatch) for file paths relative to the start folder, such as "
            "docs/*.pdf: when set, only matching files are saved. Folders are still listed."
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
    max_files: int | None = Field(
        default=None, ge=1, description="Stop after saving this many files."
    )
    max_total_bytes: ByteSize | None = Field(
        default=None, description="Stop after saving this many bytes of files."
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
    encoding: str = Field(
        default="utf-8",
        description=(
            "Encoding of file names on the server: utf-8, cp1251, koi8-r, cp866 and the like. "
            "Old Russian servers often use cp1251 or koi8-r."
        ),
    )
    retries: int = Field(
        default=3,
        ge=0,
        le=20,
        description="Reconnects after a dropped connection before the item counts as failed.",
    )

    @field_validator("skip_types", "accept_types")
    @classmethod
    def _types(cls, value: list[str]) -> list[str]:
        return [check_rule(rule) for rule in value]

    @field_validator("encoding")
    @classmethod
    def _encoding(cls, value: str) -> str:
        try:
            return codecs.lookup(value).name
        except LookupError as exc:
            raise ValueError(f"unknown encoding {value!r}") from exc


@dataclass(frozen=True)
class Listing:
    """A folder listing as the server sent it and as parsed."""

    entries: list[Entry]
    format: str
    raw: bytes
    unique: str | None
    """The ``unique`` fact of the folder itself (MLSD only)."""
    whole: bool
    """Whether it shows all that is in the folder. An answer without a byte does not: some
    servers send it for a folder that they may not read."""


@dataclass(frozen=True)
class Item:
    """A folder or a file in the crawl state."""

    id: int
    path: str
    rel: str
    kind: str
    depth: int
    parent_entity: str | None
    entity_id: str
    size: int | None
    modified: str | None
    listed_date: str | None
    mode: str | None
    attempts: int
    local: str | None

    @property
    def listed(self) -> Entry:
        """What the listing said about the file."""
        return Entry(
            posixpath.basename(self.path),
            "file",
            size=self.size,
            modified=self.modified,
            listed_date=self.listed_date,
            mode=self.mode,
        )


class FtpState:
    """Durable crawl state in SQLite: folders and files with their state and entities.

    Paths are stored as the server's bytes: names that are not valid in the chosen encoding
    survive a restart unchanged.
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, path BLOB UNIQUE,"
        " rel BLOB, kind TEXT, depth INTEGER, parent_entity TEXT, entity_id TEXT,"
        " size INTEGER, modified TEXT, listed_date TEXT, mode TEXT, unique_id TEXT,"
        " state TEXT DEFAULT 'queued', reason TEXT, attempts INTEGER DEFAULT 0,"
        " local TEXT, bytes INTEGER, entity TEXT)",
        "CREATE INDEX IF NOT EXISTS items_state ON items (kind, state)",
    )

    def __init__(self, path: Path, encoding: str) -> None:
        self.encoding = encoding
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        for statement in self.SCHEMA:
            self.db.execute(statement)

    def close(self) -> None:
        self.db.close()

    def _raw(self, text: str) -> bytes:
        return text.encode(self.encoding, "surrogateescape")

    def _text(self, raw: bytes) -> str:
        return raw.decode(self.encoding, "surrogateescape")

    def meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    def add(
        self,
        path: str,
        rel: str,
        kind: str,
        depth: int,
        parent_entity: str | None,
        entry: Entry | None = None,
        *,
        state: str = "queued",
        reason: str | None = None,
    ) -> bool:
        """Queue a folder or a file; ``False`` if the path is known already."""
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO items (path, rel, kind, depth, parent_entity, entity_id,"
            " size, modified, listed_date, mode, unique_id, state, reason)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self._raw(path),
                self._raw(rel),
                kind,
                depth,
                parent_entity,
                new_id("ent"),
                entry.size if entry else None,
                entry.modified if entry else None,
                entry.listed_date if entry else None,
                entry.mode if entry else None,
                entry.unique if entry else None,
                state,
                reason,
            ),
        )
        return cursor.rowcount > 0

    def seen_unique(self, unique: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM items WHERE kind = 'dir' AND unique_id = ? AND state != 'skipped'",
            (unique,),
        ).fetchone()
        return row is not None

    def next(self, kind: str) -> Item | None:
        row = self.db.execute(
            "SELECT id, path, rel, kind, depth, parent_entity, entity_id, size, modified,"
            " listed_date, mode, attempts, local FROM items"
            " WHERE kind = ? AND state = 'queued' ORDER BY id LIMIT 1",
            (kind,),
        ).fetchone()
        if row is None:
            return None
        return Item(
            id=row[0],
            path=self._text(row[1]),
            rel=self._text(row[2]),
            kind=row[3],
            depth=row[4],
            parent_entity=row[5],
            entity_id=row[6],
            size=row[7],
            modified=row[8],
            listed_date=row[9],
            mode=row[10],
            attempts=row[11],
            local=row[12],
        )

    def bump(self, item: Item) -> int:
        self.db.execute("UPDATE items SET attempts = attempts + 1 WHERE id = ?", (item.id,))
        return item.attempts + 1

    def set_unique(self, item: Item, unique: str) -> None:
        self.db.execute("UPDATE items SET unique_id = ? WHERE id = ?", (unique, item.id))

    def set_local(self, item: Item, local: str) -> None:
        self.db.execute("UPDATE items SET local = ? WHERE id = ?", (local, item.id))

    def local_taken(self, local: str, item: Item) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM items WHERE local = ? AND id != ?", (local, item.id)
        ).fetchone()
        return row is not None

    def done(
        self, item: Item, entity: dict[str, Any], size: int = 0, reason: str | None = None
    ) -> None:
        self.db.execute(
            "UPDATE items SET state = 'done', entity = ?, bytes = ?, reason = ? WHERE id = ?",
            (json.dumps(entity, ensure_ascii=False), size, reason, item.id),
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
        """``(path, reason)`` of skipped and failed items, for ``logs/skipped.tsv``."""
        rows = self.db.execute(
            "SELECT path, state, reason FROM items WHERE state IN ('skipped', 'failed') ORDER BY id"
        )
        return [(self._text(path), f"{state}:{reason}") for path, state, reason in rows]

    def without_entity(self) -> list[tuple[str, str, str, str | None]]:
        """``(path, kind, state, reason)`` of everything that a listing named and that was not
        saved, also what is still in the queue."""
        rows = self.db.execute(
            "SELECT path, kind, state, reason FROM items WHERE state NOT IN ('done', 'same') "
            "ORDER BY id"
        )
        return [(self._text(path), kind, state, reason) for path, kind, state, reason in rows]

    def unchanged(self) -> list[tuple[str, int, str | None, str]]:
        """``(path, size, modified, capture)`` of the files that an earlier capture has."""
        rows = self.db.execute(
            "SELECT path, size, modified, reason FROM items WHERE state = 'same' ORDER BY id"
        )
        return [(self._text(path), *found) for path, *found in rows]

    def partly_read(self) -> list[str]:
        """Folders whose listing did not show all that they have."""
        rows = self.db.execute(
            "SELECT path FROM items WHERE state = 'done' AND reason = ?", (PARTLY_READ,)
        )
        return [self._text(row[0]) for row in rows]


class StorageFtp:
    id: ClassVar[str] = "storage.ftp"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "FTP: каталог или файл",
        "en": "FTP: folder or file",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Обход каталогов анонимного FTP-сервера: листинги и файлы в WARC с адресами ftp://, "
            "файлы в исходной структуре папок, продолжение после остановки"
        ),
        "en": (
            "Crawl folders of an anonymous FTP server: listings and files in WARC with ftp:// "
            "addresses, files in the server's folder structure, resume after a stop"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Папки и файлы в исходной структуре, листинги и файлы в WARC с адресами ftp://",
            "Продолжается после остановки",
        ),
        "en": (
            (
                "Folders and files in their structure, listings and files in WARC with ftp:// "
                "addresses"
            ),
            "Resumes after a stop",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Только анонимный вход: учётные записи FTP не поддерживаются",),
        "en": ("Anonymous login only: FTP accounts are not supported",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"ftp"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {"incremental", "resumable", "warc_output"}
    )
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset({"network"})
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file", "folder"}),
        platform="ftp",
        extra_schema=extra_schema("storage.ftp"),
    )
    Options: ClassVar[type[BaseModel]] = StorageFtpOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        applicable = candidate.resource_type == "ftp" or candidate.resource_type.startswith("ftp.")
        if not applicable:
            return Assessment(applicable=False)
        closed = candidate.access.get("level") == "needs_auth"
        warnings: list[Text] = []
        if closed:
            warnings.append(
                {
                    "ru": (
                        "Сервер не пускает без учётной записи; учётные записи FTP пока не "
                        "поддерживаются"
                    ),
                    "en": "the server refuses anonymous login; FTP accounts are not supported yet",
                }
            )
        size = candidate.estimate.get("bytes")  # known for a link to one file
        return Assessment(
            applicable=True,
            rating=Rating(
                completeness=0.95,
                speed=0.7,
                access=0 if closed else NEEDS_NOTHING,
                reliability=0.8,
            ),
            warnings=warnings,
            estimate={"requests": 1, "bytes": size} if isinstance(size, int) else {},
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = StorageFtpOptions.model_validate(options.model_dump())
        session = FtpSession(ctx, opts, FtpTarget.from_url(candidate.canonical_url, opts.encoding))
        try:
            await session.open()
            kind = await session.probe(session.target.path)
            if kind == "file":
                size = await session.call(lambda: session.client.size(session.target.path))
                return {
                    "kind": "file",
                    "estimate": {"files": 1, "bytes": size, "requests": session.client.commands},
                    "warnings": [],
                }
            listing = await session.list_folder(session.target.path)
        except NETWORK_ERRORS as exc:
            raise connect_failure(session.target, exc) from exc
        finally:
            await session.close()
        files = [e for e in listing.entries if e.kind == "file"]
        folders = [e for e in listing.entries if e.kind == "dir"]
        warnings = []
        if folders and opts.max_depth > 0:
            warnings.append(
                f"{len(folders)} subfolders are not counted: the total size is known "
                "only after the crawl"
            )
        return {
            "kind": "folder",
            "listing_format": listing.format,
            "top_level": {
                "files": len(files),
                "folders": len(folders),
                "bytes": sum(e.size or 0 for e in files),
            },
            "estimate": {"files": None, "bytes": None, "requests": None},
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = StorageFtpOptions.model_validate(options.model_dump())
        target = FtpTarget.from_url(candidate.canonical_url, opts.encoding)
        package = ctx.require_package()
        recorder = ctx.start_warc("api", prefix="ftp")
        state = FtpState(package.tmp / "ftp.sqlite", opts.encoding)
        session = FtpSession(ctx, opts, target)
        try:
            with Unchanged(ctx, saved_mark) as unchanged:
                crawl = FtpCrawl(ctx, opts, session, state, package, recorder, unchanged)
                return await crawl.run()
        finally:
            await session.close()
            state.close()


class FtpSession:
    """One control connection, used from worker threads one call at a time."""

    def __init__(self, ctx: JobContext, opts: StorageFtpOptions, target: FtpTarget) -> None:
        network = ctx.network
        if network.get("proxy"):
            # an HTTP proxy cannot carry FTP; going around it would expose the user's address
            raise UsageError(
                "network.proxy does not apply to FTP: storage.ftp would connect directly; "
                "remove the proxy from the project or use a VPN"
            )
        timeouts = {**DEFAULT_TIMEOUTS, **(network.get("timeouts") or {})}
        self.timeout = parse_duration(timeouts["read"])
        overrides = network.get("host_overrides") or {}
        overrides = {str(k).lower(): str(v) for k, v in overrides.items()}
        self.address = overrides.get(target.host.lower())
        rps = float(network.get("per_host_rps") or DEFAULT_RPS)
        self.interval = 1.0 / rps if rps > 0 else 0.0
        self.ctx = ctx
        self.opts = opts
        self.target = target
        self.client = self._new_client()
        self.connected = False
        self.listing_format: str | None = None
        self.commands = 0

    def _new_client(self) -> RecordingFtp:
        return RecordingFtp(encoding=self.opts.encoding, timeout=self.timeout, address=self.address)

    async def call[T](self, fn: Callable[[], T]) -> T:
        """Run a blocking ``ftplib`` call in a worker thread."""
        return await asyncio.to_thread(fn)

    async def pace(self) -> None:
        """At most ``per_host_rps`` listings and downloads per second (FR-NET-05), shared
        with all of Maruvan (FR-NET-15)."""
        await self.ctx.pace(f"{self.target.host}:{self.target.port}", self.interval)

    async def open(self) -> None:
        def connect() -> None:
            self.client.connect(self.target.host, self.target.port)
            self.client.login_anonymous()

        try:
            await self.call(connect)
        except ftplib.error_perm as exc:
            self._count()
            if reply_code(exc) in ("530", "331", "332"):
                raise AccessDenied(
                    f"{self.target.host} refuses anonymous login ({exc}); FTP accounts are "
                    "not supported yet"
                ) from None
            raise
        self.connected = True
        self.ctx.events.emit(
            "log",
            level="debug",
            message=f"FTP {self.target.host}: {first_line(self.client.welcome)}; "
            f"features: {', '.join(sorted(self.client.features)) or 'none'}",
        )

    async def reconnect(self, attempt: int) -> None:
        delay = min(RECONNECT_DELAY * 2 ** max(attempt - 1, 0), 30.0)
        self._count()
        self.client.close()
        self.connected = False
        self.ctx.events.wait(delay, f"FTP connection lost; reconnecting to {self.target.host}")
        await asyncio.sleep(delay)
        self.client = self._new_client()
        await self.open()

    async def close(self) -> None:
        self._count()
        if self.connected:
            await self.call(self.client.shutdown)
            self.connected = False
        else:
            self.client.close()

    def _count(self) -> None:
        self.commands += self.client.commands
        self.client.commands = 0

    async def probe(self, path: str) -> str:
        """``folder`` if the server can change into ``path``, ``file`` if it reports a size."""

        def check() -> str:
            try:
                self.client.cwd(path)
                return "folder"
            except ftplib.error_perm as exc:
                folder_error = exc
            try:
                self.client.size(path)
                return "file"
            except ftplib.error_perm:
                pass
            # some servers refuse SIZE in ASCII mode or do not have it at all
            try:
                self.client.voidcmd("TYPE I")
                if self.client.size(path) is not None:
                    return "file"
            except ftplib.error_perm:
                pass
            raise Unavailable(f"{self.target.url(path)}: {folder_error}")

        result: str = await self.call(check)
        return result

    async def list_folder(self, path: str) -> Listing:
        """The listing of a folder: ``MLSD`` where the server has it, ``LIST`` otherwise."""
        await self.pace()
        chunks: list[bytes] = []

        def listing(command: str) -> None:
            chunks.clear()
            self.client.retrieve(command, chunks.append, binary=False)

        await self.call(lambda: self.client.cwd(path))
        use_mlsd = self.listing_format != "list" and "MLST" in self.client.features
        if use_mlsd:
            try:
                await self.call(lambda: listing("MLSD"))
                self.listing_format = "mlsd"
            except ftplib.error_perm as exc:
                if reply_code(exc) not in ("500", "501", "502", "504"):
                    raise
                use_mlsd = False
        if not use_mlsd:
            await self.call(lambda: listing("LIST"))
            self.listing_format = "list"
        raw = b"".join(chunks)
        text = raw.decode(self.opts.encoding, "surrogateescape")
        entries, unparsed = parse_listing(text, use_mlsd)
        if unparsed:
            self.ctx.events.warning(
                f"{self.target.url(path)}: {len(unparsed)} listing lines not understood, "
                f"for example {printable(unparsed[0], self.opts.encoding)!r}"
            )
        unique = mlsd_folder_unique(text) if use_mlsd else None
        # an entry of this folder has no other folder in its name
        whole = (
            bool(raw.strip()) and not unparsed and not any("/" in entry.name for entry in entries)
        )
        return Listing(entries, "mlsd" if use_mlsd else "list", raw, unique, whole)


class FtpCrawl:
    """The walk over folders and files of one capture."""

    def __init__(
        self,
        ctx: JobContext,
        opts: StorageFtpOptions,
        session: FtpSession,
        state: FtpState,
        package: PackageWriter,
        recorder: WarcRecorder,
        unchanged: Unchanged,
    ) -> None:
        self.ctx = ctx
        self.unchanged = unchanged
        self.opts = opts
        self.session = session
        self.target = session.target
        self.state = state
        self.package = package
        self.recorder = recorder
        self.types = TypeFilter(opts.skip_types, opts.accept_types)
        self.errors = 0
        self.downloads = package.tmp / "ftp"
        self.downloads.mkdir(exist_ok=True)
        # counters kept in memory: counting the table after every file is slow on big servers
        self.tally = state.counts()
        self.bytes_done = state.saved_bytes()

    def _move(self, kind: str, to: str) -> None:
        self.tally[(kind, "queued")] -= 1
        self.tally[(kind, to)] += 1

    async def run(self) -> RunOutput:
        kind: str | None = None
        try:
            await self.session.open()
            if self.state.meta("start") is None:
                kind = await self.session.probe(self.target.path)
        except NETWORK_ERRORS as exc:
            raise connect_failure(self.target, exc) from exc
        if kind is not None:
            start = self.target.path
            if kind == "folder":
                self.state.add(start, "", "dir", 0, None)
            else:
                name = posixpath.basename(start.rstrip("/")) or "download"
                self.state.add(start, name, "file", 0, None)
            self.state.set_meta("start", kind)
            self.state.set_meta(NOTES_UNREAD, "1")
            self.tally = self.state.counts()
            self.ctx.events.emit(
                "log", level="info", message=f"FTP {kind}: {self.target.url(start)}"
            )
        elif self.ctx.resume:
            self.ctx.events.emit("log", level="info", message="FTP: continuing the saved crawl")

        stop: str | None = None
        while True:
            stop = self._limit_reached()
            if stop:
                break
            file_item = self.state.next("file")
            if file_item is not None:
                await self._with_retries(file_item, self._download)
                continue
            folder = self.state.next("dir")
            if folder is None:
                break
            await self._with_retries(folder, self._list)

        written = self._write_log()
        if written:
            self.package.register(written, "log", "text/tab-separated-values")
        return self._output(stop)

    def _limit_reached(self) -> str | None:
        if not (self.tally[("file", "queued")] or self.tally[("dir", "queued")]):
            return None
        if self.opts.max_files is not None and self.tally[("file", "done")] >= self.opts.max_files:
            return "max_files"
        if self.opts.max_total_bytes is not None and self.bytes_done >= self.opts.max_total_bytes:
            return "max_total_bytes"
        return None

    async def _with_retries(self, item: Item, step: Callable[[Item], Awaitable[None]]) -> None:
        try:
            await step(item)
        except ftplib.error_perm as exc:
            # 550 and other permanent replies concern this item only
            self.errors += 1
            self.state.fail(item, f"ftp_{reply_code(exc) or 'error'}")
            self._move(item.kind, "failed")
            self.ctx.events.warning(f"{self.target.url(item.path)}: {exc}")
        except NETWORK_ERRORS as exc:
            attempts = self.state.bump(item)
            if attempts > self.opts.retries:
                self.errors += 1
                self.state.fail(item, "network")
                self._move(item.kind, "failed")
                self.ctx.events.warning(
                    f"{self.target.url(item.path)}: {describe(exc)}; gave up after "
                    f"{attempts} attempts"
                )
            else:
                self.ctx.events.emit(
                    "log",
                    level="info",
                    message=f"{self.target.url(item.path)}: {describe(exc)}; retrying",
                )
            await self._reconnect()

    async def _reconnect(self) -> None:
        for attempt in range(1, self.opts.retries + 2):
            try:
                await self.session.reconnect(attempt)
                return
            except NETWORK_ERRORS as exc:
                if attempt > self.opts.retries:
                    raise connect_failure(self.target, exc, nothing_saved=False) from exc

    async def _list(self, folder: Item) -> None:
        url = self._folder_url(folder.path)
        self.session.client.conversation.clear()
        listing = await self.session.list_folder(folder.path)
        entries = listing.entries
        conversation = list(self.session.client.conversation)
        ip = self.session.client.peer_ip
        ids = self.recorder.write_resource(url, "text/plain", listing.raw, ip_address=ip)
        self.recorder.write_metadata(
            url,
            [
                ("ftp-listing-format", listing.format),
                ("ftp-entries", len(entries)),
                *self._conversation_fields(conversation),
            ],
            concurrent_to=ids["resource"],
        )
        if listing.unique:
            # a link back to this folder from below is a loop
            self.state.set_unique(folder, listing.unique)
        added = 0
        for entry in entries:
            added += self._queue(folder, entry)
        entity = folder_entity(
            self.ctx,
            folder.entity_id,
            folder.path,
            url,
            parent=folder.parent_entity,
            encoding=self.opts.encoding,
            listing=listing.raw,
            listing_format=listing.format,
            entries=len(entries),
            warc_file=ids["file"],
            record_id=ids["resource"],
        )
        self.state.done(folder, entity, reason=None if listing.whole else PARTLY_READ)
        self._move("dir", "done")
        self.ctx.events.progress(
            "list",
            done=self.tally[("dir", "done")],
            total=self.tally[("dir", "done")] + self.tally[("dir", "queued")],
            current=url,
            message=f"{len(entries)} entries, {added} queued",
        )

    def _queue(self, folder: Item, entry: Entry) -> int:
        if "/" in entry.name or entry.name in ("", ".", ".."):
            return 0
        path = posixpath.join(folder.path, entry.name)
        rel = posixpath.join(folder.rel, entry.name) if folder.rel else entry.name
        depth = folder.depth + 1
        parent = folder.entity_id
        reason, held = None, None
        if entry.kind == "dir":
            if self._excluded(rel):
                reason = "exclude"
            elif folder.depth >= self.opts.max_depth:
                reason = "max_depth"
            elif entry.unique and self.state.seen_unique(entry.unique):
                reason = "loop"
        elif entry.kind == "file":
            reason = self._file_reason(rel, entry.size)
            if reason is None:
                held = self.unchanged.capture_of(self.target.url(path), listed_mark(entry))
        elif entry.kind == "link":
            reason = "symlink"
        else:
            reason = "not_a_file"
        kind = "dir" if entry.kind == "dir" else "file"
        state = "same" if held else "skipped" if reason else "queued"
        if not self.state.add(
            path, rel, kind, depth, parent, entry, state=state, reason=held or reason
        ):
            return 0
        self.tally[(kind, state)] += 1
        return 1 if state == "queued" else 0

    def _excluded(self, rel: str) -> bool:
        return any(fnmatch.fnmatchcase(rel, pattern) for pattern in self.opts.exclude)

    def _file_reason(self, rel: str, size: int | None) -> str | None:
        if self._excluded(rel):
            return "exclude"
        if self.opts.include and not any(
            fnmatch.fnmatchcase(rel, pattern) for pattern in self.opts.include
        ):
            return "include"
        type_reason = self.types.by_url("ftp://host/" + posixpath.basename(rel))
        if type_reason:
            return type_reason
        limit = self.opts.max_file_bytes
        if size is not None and limit is not None and size > limit:
            return "max_file_bytes"
        return None

    async def _download(self, item: Item) -> None:
        await self.session.pace()
        client = self.session.client
        part = self.downloads / f"{item.id}.part"
        # an ``OSError`` of the disk is not one of the network: no other server would help
        writes = self.package.writes
        offset = part.stat().st_size if part.exists() else 0
        if item.size is not None and offset > item.size:
            with writes.to(part):
                part.unlink()
            offset = 0
        client.conversation.clear()

        def fetch(rest: int) -> None:
            with writes.opened(part, "ab") as write:
                client.retrieve(f"RETR {item.path}", write, binary=True, rest=rest or None)

        try:
            await self.session.call(lambda: fetch(offset))
        except ftplib.error_perm as exc:
            if not offset or reply_code(exc) not in _REST_UNSUPPORTED:
                raise
            # the server cannot continue a transfer: start the file again
            with writes.to(part):
                part.unlink()
            offset = 0
            await self.session.call(lambda: fetch(0))
        if offset:
            self.ctx.events.emit(
                "log",
                level="info",
                message=f"{self.target.url(item.path)}: continued from byte {offset}",
            )
        conversation = list(client.conversation)
        ip = client.peer_ip
        size = part.stat().st_size
        digest = sha256_file(part)
        url = self.target.url(item.path)
        if item.size is not None and size != item.size:
            self.ctx.events.warning(
                f"{url}: received {size} bytes, the listing said {item.size}; "
                "the file may have changed during the download"
            )
        policy = choose_policy(
            self.package, self.opts.payload_policy, self.opts.payload_threshold, size, digest
        )
        mime = guess_mime(item.path, self.opts.encoding)
        local = None
        if policy in ("both", "files-only"):
            local = self._local_path(item)
            if policy == "files-only":
                self.package.move_file(local, part)
            else:
                self.package.save_file(local, part)
            self.package.register(local, "file", mime, sha256=digest)
        fields: list[tuple[str, Any]] = [
            ("payload-sha256", digest),
            ("payload-length", size),
            *([("ftp-listed-size", item.size)] if item.size is not None else []),
            *([("ftp-modified", item.modified)] if item.modified else []),
            *([("ftp-listed-date", item.listed_date)] if item.listed_date else []),
            *([("ftp-restarted-at", offset)] if offset else []),
            *([("server-ip-address", ip)] if ip else []),
        ]
        if policy in ("both", "warc-only"):
            with part.open("rb") as payload:
                ids = self.recorder.write_resource(
                    url,
                    mime or "application/octet-stream",
                    payload,
                    length=size,
                    ip_address=ip,
                )
            record_id = ids["resource"]
            self.recorder.write_metadata(
                url, [*fields, *self._conversation_fields(conversation)], concurrent_to=record_id
            )
            warc_file = ids["file"]
        else:
            fields.append(("payload-stored-at", f"data/{local}"))
            record_id = self.recorder.write_metadata(
                url, [*fields, *self._conversation_fields(conversation)]
            )
            warc_file = self.recorder.files[-1].name
        with writes.to(part):
            part.unlink(missing_ok=True)
        entity = file_entity(
            self.ctx,
            item.entity_id,
            item.path,
            url,
            parent=item.parent_entity,
            encoding=self.opts.encoding,
            listed=item.listed,
            body=SavedBody(local, size, mime, digest, warc_file, record_id),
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

    def _local_path(self, item: Item) -> str:
        """``files/<path relative to the start folder>`` with safe names (FR-STO-12)."""
        if item.local:
            return item.local
        local = next(
            name
            for name in numbered_names(local_name(item.rel, self.opts.encoding))
            if not self.state.local_taken(name, item) and not self._exists_other(name)
        )
        self.state.set_local(item, local)
        return local

    def _exists_other(self, local: str) -> bool:
        # a case-insensitive file system makes README and readme one file
        return (self.package.data / local).exists()

    def _conversation_fields(self, conversation: list[str]) -> list[tuple[str, str]]:
        return [("ftp-control", printable(line, self.opts.encoding)) for line in conversation]

    def _write_log(self) -> str | None:
        rows = self.state.not_saved()
        if not rows:
            return None
        relpath = "logs/skipped.tsv"
        with self.package.path(relpath).open("w", encoding="utf-8", newline="") as fh:
            fh.write("\t".join(SKIPPED_LOG_HEADER) + "\n")
            for path, reason in rows:
                cells = (printable(path, self.opts.encoding), self.target.url(path), reason)
                fh.write("\t".join(c.replace("\t", " ") for c in cells) + "\n")
        return relpath

    def _folder_url(self, path: str) -> str:
        return self.target.url(path.rstrip("/") + "/")

    def _checked(self, stop: str | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """What was named and not saved, and the area that was listed (FR-VER-04)."""
        lines = []
        unread = [self._folder_url(path) for path in self.state.partly_read()]
        for path, kind, state, reason in self.state.without_entity():
            why = f"failed:{reason}" if state == "failed" else reason or stop or state
            if kind == "dir":
                lines.append(present("folder", self._folder_url(path), why))
            else:
                lines.append(present("file", self.target.url(path), why))
            if kind == "dir" or reason in ("symlink", "not_a_file"):  # these may be folders too
                unread.append(self._folder_url(path))
        for path, size, modified, capture in self.state.unchanged():
            url = self.target.url(path)
            folder = self._folder_url(posixpath.dirname(path))
            lines.append(
                same(
                    *("file", url, capture, ("folder", folder)),
                    title=printable(posixpath.basename(path), self.opts.encoding),
                    url=url,
                    size=size,
                    created_at=modified,
                )
            )
        listed = (
            self.state.meta("start") == "folder"
            and self.state.meta(NOTES_UNREAD) is not None
            and not self.tally[("dir", "queued")]
        )
        return lines, area(self._folder_url(self.target.path), unread) if listed else []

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
        if failed and not entities:
            # the start folder or file itself failed: there is no capture of it (exit code 8)
            reasons = ", ".join(str(item["reason"]) for item in failed)
            raise Unavailable(f"{self.target.url(self.target.path)}: nothing was saved ({reasons})")
        partial = stop is not None or bool(failed)
        coverage: dict[str, Any] = {
            "complete": not partial,
            "start": self.state.meta("start"),
            "listing_format": self.session.listing_format,
            "skipped": skipped + failed,
        }
        if stop:
            coverage["stopped_by"] = stop
            coverage["folders_left"] = counts[("dir", "queued")]
            coverage["files_left"] = counts[("file", "queued")]
        checked, coverage["checked"] = self._checked(stop)
        self.session._count()
        output = RunOutput(
            entities=entities,
            stats={
                "entities": dict(Counter(str(e["kind"]) for e in entities)),
                "folders": counts[("dir", "done")],
                "files": counts[("file", "done")],
                "bytes": self.state.saved_bytes(),
                "errors": self.errors,
                "requests": self.session.commands,
            },
            coverage=coverage,
            status="partial" if partial else "complete",
            checked=checked,
            parent_capture_id=self.ctx.previous.parent,
            mode=self.ctx.previous.mode,
        )
        messages = []
        if stop:
            messages.append(
                f"stopped: {stop}; {coverage['files_left']} files and "
                f"{coverage['folders_left']} folders left; raise the limit in the strategy "
                "options to save more"
            )
        if failed:
            total = sum(int(item["count"]) for item in failed)
            none = ", no file was saved" if not counts[("file", "done")] else ""
            messages.append(
                f"{total} folders or files could not be saved{none}: see logs/skipped.tsv"
            )
        if messages:
            output.message = "; ".join(messages)
        return output


def guess_mime(path: str, encoding: str) -> str | None:
    """FTP says nothing about the type of a file: its name does."""
    return mimetypes.guess_type(printable(posixpath.basename(path), encoding))[0]


def local_name(rel: str, encoding: str, safe: Callable[[str], str] = safe_filename) -> str:
    """``files/<path relative to the start folder>`` with safe names, before it is numbered."""
    segments = [
        safe(printable(segment, encoding, "replace")) for segment in rel.split("/") if segment
    ]
    return "files/" + "/".join(segments or ["download"])


def first_line(text: str | None) -> str:
    lines = (text or "").splitlines()
    return lines[0] if lines else ""


def connect_failure(
    target: FtpTarget, exc: BaseException, *, nothing_saved: bool = True
) -> ConnectionLost | Unreachable:
    """The error of a server that cannot be reached or does not answer (FR-JOB-07).

    The runner keeps the partial capture on both, so the next run continues it (FR-JOB-06).
    ``nothing_saved``: this run got nothing yet, so only what an earlier one began is kept.
    """
    where = target.url("/")
    error: ConnectionLost | Unreachable
    if isinstance(exc, OSError) and not isinstance(exc, HUNG_UP):
        # DNS, refused, unreachable network: the server cannot be reached (exit code 8)
        error = Unreachable(f"cannot connect to {where}: {describe(exc)}")
    else:
        error = ConnectionLost(f"network error for {where}: {describe(exc)}")
    error.nothing_saved = nothing_saved
    return error


def describe(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, EOFError):
        return "connection closed by the server"
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


__all__ = ["FtpState", "StorageFtp", "StorageFtpOptions"]
