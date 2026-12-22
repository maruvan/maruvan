"""Strategy ``cloud.gdrive.public``: a public Google Drive file, folder or document (catalog 1.8).

Two ways in, both without signing in (spec section 20, prototype item 3):

- ``web`` (no key): the folder list of ``embeddedfolderview``, files from
  ``drive.usercontent.google.com/download`` (the "can't scan for viruses" page of a large file
  is confirmed the way a person presses "Download anyway"), Google documents from the export
  endpoints of Docs, Sheets, Slides and Drawings. These pages are not an API: Google may change
  them, sizes and checksums are not known before the download.
- ``api_key``: Drive API v3 with an API key (``api_key:NAME`` in ``credentials``, the key in the
  OS keyring or ``MARUVAN_CRED_<NAME>``): complete paged listings with sizes and
  MD5/SHA-1/SHA-256, which are checked, ``alt=media`` downloads, ``files.export`` (over 10 MB
  the web export instead).
  The key travels as ``key=`` and is masked in WARC and messages (FR-REC-02).

Every exchange goes to ``data/api/gdrive-*.warc.gz``; files go to ``files/`` in the folder
structure (FR-REC-04 decides about bodies in WARC); Google documents are exported to the formats
of ``export_formats`` (catalog defaults: DOCX/XLSX/PPTX and PDF, SVG and PNG for drawings).
An item that needs a sign-in, a download the owner disabled or a type Drive cannot export is
not saved and is listed with its reason (FR-STR-09); access checks are never bypassed.
State lives in ``.tmp/gdrive.sqlite``: an interrupted capture continues where it stopped.
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import json
import posixpath
import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal
from urllib.parse import unquote, urlencode, urlsplit

from pydantic import BaseModel, ByteSize, ConfigDict, Field, field_validator, model_validator

from maruvan_core.context import JobContext
from maruvan_core.credentials import API_KEY, parse_ref
from maruvan_core.errors import AccessDenied, QuotaExceeded, Unavailable, UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import Captured, refusal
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
from maruvan_core.warc import mask_headers, mask_url

from ..file_http import filename_from, safe_filename
from ..filetypes import TypeFilter, check_rule
from ..formats import GDRIVE_FORMATS, extra_schema
from . import links
from .links import (
    DEFAULT_FORMATS,
    DOC_KINDS,
    EXPORT_MIME,
    FORMATS,
    ODF_FORMATS,
    DriveLink,
    kind_of_mime,
    web_url,
)
from .pages import MAX_PAGE_BYTES, parse_api_error, parse_download_page, parse_folder_view

DEFAULT_RPS = {"api_key": 2.0, "web": 1.0}
"""Requests per second when the project sets no ``per_host_rps``; the web pages of Drive ask
for ``Crawl-delay: 1`` in robots.txt."""
MAX_REDIRECTS = 10
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_JSON_BYTES = 50_000_000
RATE_LIMIT_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
QUOTA_REASONS = RATE_LIMIT_REASONS | {
    "dailyLimitExceeded",
    "dailyLimitExceededUnreg",
    "quotaExceeded",
    "RATE_LIMIT_EXCEEDED",
}
"""The quota of the API key is used up (FR-JOB-15). ``downloadQuotaExceeded`` is not here: it
is the quota of one file, which is tried again while the others are saved."""
RATE_LIMIT_RETRIES = 4
RATE_LIMIT_WAIT = 5.0
"""Seconds before the first retry of a rate-limited API call; doubles each time."""
PAGE_SIZE = 1000
FILE_FIELDS = (
    "id,name,mimeType,size,md5Checksum,sha1Checksum,sha256Checksum,createdTime,modifiedTime,"
    "description,resourceKey,shortcutDetails,capabilities(canDownload),owners(displayName)"
)
VERIFIED = ("md5", "sha1", "sha256")
WEB_HEADERS = {"Accept-Language": "en-US,en;q=0.5"}
"""The texts of Drive pages (a quota error) are read in English."""
SKIPPED_LOG_HEADER = ("path", "url", "reason")
INVENTORY = "raw/gdrive/inventory.jsonl"
RETRYABLE = ("quota_exceeded",)
PLATFORM = "google_drive"
WEB_LISTING_NOTE = (
    "the folder list comes from a web page of Google Drive, not from an API; it has no sizes "
    "or checksums and Google may change it. An API key (mode api_key) gives complete listings"
)

Mode = Literal["web", "api_key"]


_API_KEY_REF = re.compile(rf"{API_KEY}:[A-Za-z0-9][A-Za-z0-9_.-]*")


class CloudGdrivePublicOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    mode: Literal["auto", "api_key", "web"] = Field(
        default="auto",
        description=(
            "web: public web endpoints, no key; api_key: Drive API v3 with an API key "
            "(api_key:NAME in credentials); auto: api_key when a key is given, else web."
        ),
    )
    api_key: str | None = Field(
        default=None,
        description=(
            "Credential reference api_key:NAME, also listed in credentials; the key itself "
            "comes from the OS keyring, where `maruvan auth add api_key` saves it, or from "
            "MARUVAN_CRED_<NAME>. Without it, auto mode takes the only api_key "
            "reference of credentials, if there is one."
        ),
    )
    export_formats: dict[
        Literal["document", "spreadsheet", "presentation", "drawing"], list[str]
    ] = Field(
        default_factory=dict,
        description=(
            "Formats of Google documents by kind, replacing the defaults of that kind: "
            "document docx+pdf, spreadsheet xlsx+pdf, presentation pptx+pdf, drawing "
            "svg+png. An empty list skips that kind."
        ),
    )
    odf: bool = Field(
        default=False, description="Also export documents, sheets and slides to ODT, ODS, ODP."
    )
    follow_shortcuts: bool = Field(
        default=True, description="Save what a shortcut points to (api_key mode lists them)."
    )
    metadata_only: bool = Field(
        default=False, description="List folders and keep metadata, download nothing."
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
    quota_retries: int = Field(
        default=1,
        ge=0,
        le=10,
        description=(
            "Times a file whose download quota is exceeded is tried again at the end of the run."
        ),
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

    @field_validator("api_key")
    @classmethod
    def _api_key(cls, value: str | None) -> str | None:
        # the message never repeats the value: a pasted key would land in the output
        if value is not None and not _API_KEY_REF.fullmatch(value):
            raise ValueError(f"api_key must be a reference {API_KEY}:NAME, not the key itself")
        return value

    @model_validator(mode="after")
    def _formats(self) -> CloudGdrivePublicOptions:
        for kind, formats in self.export_formats.items():
            unknown = [f for f in formats if f not in FORMATS[kind]]
            if unknown:
                raise ValueError(
                    f"{kind} cannot be exported to {', '.join(unknown)}; "
                    f"choose from {', '.join(FORMATS[kind])}"
                )
        return self

    def formats_for(self, kind: str) -> list[str]:
        if kind not in DEFAULT_FORMATS:
            return []
        chosen = list(self.export_formats.get(kind, DEFAULT_FORMATS[kind]))  # type: ignore[call-overload]
        odf = ODF_FORMATS.get(kind)
        if self.odf and odf and odf not in chosen and chosen:
            chosen.append(odf)
        return list(dict.fromkeys(chosen))


@dataclass
class Child:
    """An item named by a listing or by the start link."""

    drive_id: str
    gkind: str
    name: str | None
    resource_key: str | None = None
    mime: str | None = None
    size: int | None = None
    checksums: dict[str, str] = field(default_factory=dict)
    created: str | None = None
    modified: str | None = None
    info: dict[str, Any] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        return "folder" if self.gkind == "folder" else "file"

    @classmethod
    def from_api(cls, doc: dict[str, Any], *, follow_shortcuts: bool) -> Child:
        mime = str(doc.get("mimeType") or "") or None
        gkind = kind_of_mime(mime)
        drive_id = str(doc.get("id") or "")
        resource_key = doc.get("resourceKey") or None
        info: dict[str, Any] = {}
        if doc.get("description"):
            info["description"] = str(doc["description"])
        owners = [
            str(o["displayName"])
            for o in doc.get("owners") or []
            if isinstance(o, dict) and o.get("displayName")
        ]
        if owners:
            info["owners"] = owners
        can_download = (doc.get("capabilities") or {}).get("canDownload")
        if can_download is False:
            info["can_download"] = False
        if gkind == "shortcut":
            details = doc.get("shortcutDetails") or {}
            info["shortcut_id"] = drive_id
            if follow_shortcuts and details.get("targetId"):
                mime = details.get("targetMimeType") or None
                gkind = kind_of_mime(mime)
                drive_id = str(details["targetId"])
                resource_key = details.get("targetResourceKey") or None
        size = doc.get("size")
        checksums = {
            name: str(doc[key]).lower()
            for name, key in (("md5", "md5Checksum"), ("sha1", "sha1Checksum"))
            if doc.get(key)
        }
        if doc.get("sha256Checksum"):
            checksums["sha256"] = str(doc["sha256Checksum"]).lower()
        return cls(
            drive_id=drive_id,
            gkind=gkind,
            name=str(doc.get("name") or "") or None,
            resource_key=resource_key,
            mime=mime,
            size=int(size) if isinstance(size, (int, str)) and str(size).isdigit() else None,
            checksums=checksums if gkind == "file" else {},
            created=doc.get("createdTime") or None,
            modified=doc.get("modifiedTime") or None,
            info=info,
        )


@dataclass(frozen=True)
class Item:
    id: int
    drive_id: str
    kind: str
    gkind: str
    name: str | None
    rel: str
    depth: int
    parent_entity: str | None
    entity_id: str
    resource_key: str | None
    mime: str | None
    size: int | None
    checksums: dict[str, str]
    created: str | None
    modified: str | None
    info: dict[str, Any]
    attempts: int
    listing: dict[str, str]
    """WARC file and record of the listing that named the item."""

    @property
    def url(self) -> str:
        return web_url(self.drive_id, self.gkind, self.resource_key)


class DriveState:
    """Durable state of a Drive capture: mode, folders, files and local paths."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, drive_id TEXT UNIQUE,"
        " kind TEXT, gkind TEXT, name TEXT, rel TEXT, depth INTEGER, parent_entity TEXT,"
        " entity_id TEXT, resource_key TEXT, mime TEXT, size INTEGER, checksums TEXT,"
        " created TEXT, modified TEXT, info TEXT, attempts INTEGER DEFAULT 0, listing TEXT,"
        " state TEXT DEFAULT 'queued', reason TEXT, bytes INTEGER DEFAULT 0, entities TEXT)",
        "CREATE INDEX IF NOT EXISTS items_state ON items (kind, state)",
        "CREATE TABLE IF NOT EXISTS locals (path TEXT PRIMARY KEY, item INTEGER, variant TEXT,"
        " UNIQUE (item, variant))",
    )
    COLUMNS = (
        "id, drive_id, kind, gkind, name, rel, depth, parent_entity, entity_id, resource_key,"
        " mime, size, checksums, created, modified, info, attempts, listing"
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
        child: Child,
        rel: str,
        depth: int,
        parent_entity: str | None,
        listing: dict[str, str] | None = None,
        *,
        state: str = "queued",
        reason: str | None = None,
    ) -> bool:
        if child.kind == "folder" and rel:
            rel = self._free_rel(rel)
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO items (drive_id, kind, gkind, name, rel, depth, parent_entity,"
            " entity_id, resource_key, mime, size, checksums, created, modified, info, listing,"
            " state, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                child.drive_id,
                child.kind,
                child.gkind,
                child.name,
                rel,
                depth,
                parent_entity,
                new_id("ent"),
                child.resource_key,
                child.mime,
                child.size,
                json.dumps(child.checksums),
                child.created,
                child.modified,
                json.dumps(child.info, ensure_ascii=False),
                json.dumps(listing or {}),
                state,
                reason,
            ),
        )
        return cursor.rowcount > 0

    def _free_rel(self, rel: str) -> str:
        """Drive allows two folders of one name side by side: the second gets `` (2)``."""
        candidate, counter = rel, 1
        while self.db.execute(
            "SELECT 1 FROM items WHERE kind = 'folder' AND rel = ?", (candidate,)
        ).fetchone():
            counter += 1
            candidate = f"{rel} ({counter})"
        return candidate

    def _item(self, row: tuple[Any, ...]) -> Item:
        values = list(row)
        values[12] = json.loads(values[12] or "{}")
        values[15] = json.loads(values[15] or "{}")
        values[17] = json.loads(values[17] or "{}")
        return Item(*values)

    def next(self, kind: str) -> Item | None:
        row = self.db.execute(
            f"SELECT {self.COLUMNS} FROM items WHERE kind = ? AND state = 'queued'"
            " ORDER BY id LIMIT 1",
            (kind,),
        ).fetchone()
        return None if row is None else self._item(row)

    def get(self, item_id: int) -> Item:
        row = self.db.execute(f"SELECT {self.COLUMNS} FROM items WHERE id = ?", (item_id,))
        return self._item(row.fetchone())

    def start(self) -> tuple[Item, str, str | None]:
        row = self.db.execute(
            f"SELECT {self.COLUMNS}, state, reason FROM items ORDER BY id LIMIT 1"
        ).fetchone()
        return self._item(row[:-2]), str(row[-2]), row[-1]

    def update(self, item: Item, **values: Any) -> None:
        names = ", ".join(f"{name} = ?" for name in values)
        self.db.execute(f"UPDATE items SET {names} WHERE id = ?", (*values.values(), item.id))

    def local(self, item: Item, variant: str, desired: str, exists: Callable[[str], bool]) -> str:
        """A free ``files/…`` path for one body of an item, kept across a resume."""
        row = self.db.execute(
            "SELECT path FROM locals WHERE item = ? AND variant = ?", (item.id, variant)
        ).fetchone()
        if row is not None:
            return str(row[0])
        stem, dot, ext = desired.rpartition(".")
        if not dot or "/" in ext:
            stem, ext = desired, ""
        local, counter = desired, 1
        while self.db.execute("SELECT 1 FROM locals WHERE path = ?", (local,)).fetchone() or exists(
            local
        ):
            local = f"{stem}-{counter}.{ext}" if ext else f"{stem}-{counter}"
            counter += 1
        self.db.execute(
            "INSERT INTO locals (path, item, variant) VALUES (?, ?, ?)", (local, item.id, variant)
        )
        return local

    def done(
        self, item: Item, entities: list[dict[str, Any]], size: int = 0, reason: str | None = None
    ) -> None:
        self.db.execute(
            "UPDATE items SET state = 'done', entities = ?, bytes = ?, reason = ? WHERE id = ?",
            (json.dumps(entities, ensure_ascii=False), size, reason, item.id),
        )

    def set_state(self, item: Item, state: str, reason: str | None) -> None:
        self.db.execute(
            "UPDATE items SET state = ?, reason = ? WHERE id = ?", (state, reason, item.id)
        )

    def requeue_deferred(self, max_attempts: int) -> int:
        """Deferred items with attempts left go back to the queue; the rest fail."""
        self.db.execute(
            "UPDATE items SET state = 'failed' WHERE state = 'deferred' AND attempts > ?",
            (max_attempts,),
        )
        cursor = self.db.execute("UPDATE items SET state = 'queued' WHERE state = 'deferred'")
        return cursor.rowcount

    def counts(self) -> Counter[tuple[str, str]]:
        rows = self.db.execute("SELECT kind, state, COUNT(*) FROM items GROUP BY kind, state")
        return Counter({(kind, state): count for kind, state, count in rows})

    def saved_bytes(self) -> int:
        row = self.db.execute(
            "SELECT COALESCE(SUM(bytes), 0) FROM items WHERE state = 'done'"
        ).fetchone()
        return int(row[0])

    def reasons(self, state: str) -> Counter[str]:
        rows = self.db.execute(
            "SELECT reason, COUNT(*) FROM items WHERE state = ? GROUP BY reason", (state,)
        )
        return Counter({str(reason): count for reason, count in rows})

    def rows(self) -> list[tuple[Item, str, str | None, list[dict[str, Any]]]]:
        result = []
        for row in self.db.execute(
            f"SELECT {self.COLUMNS}, state, reason, entities FROM items ORDER BY id"
        ):
            result.append(
                (self._item(row[:-3]), str(row[-3]), row[-2], json.loads(row[-1] or "[]"))
            )
        return result


class CloudGdrivePublic:
    id: ClassVar[str] = "cloud.gdrive.public"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Публичный файл или папка Google Drive",
        "en": "Public Google Drive file or folder",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Файлы и папки Google Drive, открытые по ссылке, без входа: без ключа через "
            "веб-страницы Drive, с ключом API через Drive API v3 со сверкой контрольных "
            "сумм. Документы Google экспортируются в DOCX/XLSX/PPTX и PDF (ODF по параметру), "
            "обмен в WARC, продолжение после остановки"
        ),
        "en": (
            "Google Drive files and folders shared by link, without signing in: the web pages "
            "of Drive without a key, or Drive API v3 with an API key and checked checksums. "
            "Google documents are exported to DOCX/XLSX/PPTX and PDF (ODF on request), "
            "exchanges in WARC, resume after a stop"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Все файлы открытой папки вместе с вложенными папками",
            "Документы Google экспортируются в DOCX/XLSX/PPTX и PDF",
            "С ключом API — полный список файлов и сверка контрольных сумм",
        ),
        "en": (
            "Every file of a public folder with its folders",
            "Google documents are exported to DOCX/XLSX/PPTX and PDF",
            "With an API key: complete listings and checked checksums",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Без ключа API список папки берётся с недокументированной веб-страницы",
            "То, что открывается только после входа, не сохраняется",
        ),
        "en": (
            "Without an API key the list of a folder comes from an undocumented web page",
            "Items that need a sign-in are not saved",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"cloud.gdrive"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"warc_output", "resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset(
        {
            "network",
            "credentials:api_key",
            "credentials:client_cert",
        }
    )
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file", "folder"}),
        platform="google_drive",
        extra_schema=extra_schema("cloud.gdrive.public"),
        formats=GDRIVE_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = CloudGdrivePublicOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if not candidate.resource_type.startswith("cloud.gdrive"):
            return Assessment(applicable=False)
        warnings: list[Text] = []
        level = candidate.access.get("level")
        if level == "needs_auth":
            warnings.append(
                {
                    "ru": (
                        "Google просит войти: доступ открыт не всем, у кого есть ссылка; "
                        "стратегия сохраняет только открытое"
                    ),
                    "en": (
                        "Google asks to sign in: the item is not shared with anyone who has the "
                        "link; this strategy saves only public items"
                    ),
                }
            )
        elif level == "unavailable":
            warnings.append(
                {
                    "ru": "Google отвечает, что такого объекта нет",
                    "en": "Google answers that the item does not exist",
                }
            )
        if candidate.attributes.get("kind") in ("form", "forms"):
            warnings.append(
                {
                    "ru": "Формы Google не экспортируются: сохраняется только ссылка",
                    "en": "Google Forms cannot be exported; only the link is kept",
                }
            )
        return Assessment(
            applicable=True,
            rating=Rating(
                completeness=0.85,
                speed=0.8,
                access=0 if level in ("needs_auth", "unavailable") else NEEDS_NOTHING,
                reliability=0.7,
            ),
            warnings=warnings,
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = CloudGdrivePublicOptions.model_validate(options.model_dump())
        link = _link(candidate.canonical_url)
        key = _api_key(ctx, opts)
        client = DriveClient(ctx, key, record=False, follow_shortcuts=opts.follow_shortcuts)
        start = await client.resolve(link)
        _check_start(start)
        mode = "api_key" if key else "web"
        warnings = [] if key else [WEB_LISTING_NOTE]
        if start.kind != "folder":
            return {
                "kind": start.gkind,
                "mode": mode,
                "estimate": {"files": 1, "bytes": start.size, "requests": None},
                "warnings": warnings,
            }
        children, error = await client.list_once(start)
        if error is not None:
            raise _start_error(start, error, proxied=ctx.http.proxied(link.web_url()))
        files = [c for c in children if c.kind == "file"]
        return {
            "kind": "folder",
            "mode": mode,
            "top_level": {
                "files": len(files),
                "folders": len(children) - len(files),
                "google_documents": sum(1 for c in files if c.gkind in DOC_KINDS),
                "bytes": sum(c.size or 0 for c in files) if key else None,
            },
            "estimate": {"files": None, "bytes": None, "requests": None},
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = CloudGdrivePublicOptions.model_validate(options.model_dump())
        link = _link(candidate.canonical_url)
        key = _api_key(ctx, opts)
        package = ctx.require_package()
        ctx.start_warc("api", prefix="gdrive")
        state = DriveState(package.tmp / "gdrive.sqlite")
        try:
            crawl = DriveCrawl(ctx, opts, link, state, package, key)
            return await crawl.run()
        finally:
            state.close()


def _link(url: str) -> DriveLink:
    link = DriveLink.from_url(url)
    if link is None:
        raise UsageError(
            "not a Google Drive link of a folder, a file or a document "
            f"(drive.google.com/drive/folders/<id>, /file/d/<id>, docs.google.com/…/d/<id>): {url}"
        )
    return link


def _api_key(ctx: JobContext, opts: CloudGdrivePublicOptions) -> str | None:
    if opts.mode == "web":
        return None
    ref = opts.api_key
    if ref is None:
        listed = [r for r in ctx.credentials.refs if parse_ref(r)[0] == API_KEY]
        if len(listed) == 1:
            ref = listed[0]
    if ref is None:
        if opts.mode == "api_key":
            raise UsageError(
                "mode api_key needs a key: add `credentials: [api_key:NAME]` to the project, "
                "and `api_key: api_key:NAME` if several keys are listed; the user saves the key "
                "with `maruvan auth add api_key --label NAME --host www.googleapis.com`"
            )
        return None
    return ctx.credentials.api_key(ref, urlsplit(links.endpoints().api).hostname)


def _check_start(start: Child) -> None:
    """A form or a Google site has no file to save: say so before a capture starts."""
    if start.gkind in ("form", "google_other"):
        what = "a Google Form" if start.gkind == "form" else f"a {start.mime or 'Google'} item"
        raise UsageError(
            f"{web_url(start.drive_id, start.gkind, start.resource_key)} is {what}; Drive "
            "cannot export it to a file. Save its page with web.page.browser instead"
        )


def _start_error(start: Child, reason: str, *, proxied: bool = False) -> Exception:
    url = web_url(start.drive_id, start.gkind, start.resource_key)
    if reason.startswith("needs_sign_in"):
        return AccessDenied(
            f"{url}: Google asks to sign in, the item is not shared with anyone who has the "
            "link; this strategy saves only public items and does not sign in"
        )
    if start.gkind == "folder" and reason == "http_403":
        return refusal(url, 403, proxied=proxied)  # a closed folder asks to sign in instead
    if reason.startswith(("not_found", "http_404")):
        return Unavailable(f"{url}: Google answers that the item does not exist ({reason})")
    return Unavailable(f"{url}: {reason}")


@dataclass
class Fetched:
    captured: Captured
    record_ids: dict[str, str] | None = None
    sign_in: bool = False
    """The answer redirects to Google's sign-in page; it is not followed."""

    @property
    def status(self) -> int:
        return self.captured.status

    def read(self, limit: int | None = None) -> bytes:
        if not self.captured.body_path.exists():
            return b""
        with self.captured.body_path.open("rb") as fh:
            return fh.read() if limit is None else fh.read(limit)

    def text(self, limit: int = MAX_PAGE_BYTES) -> str:
        return self.read(limit).decode("utf-8", errors="replace")

    def discard(self) -> None:
        self.captured.body_path.unlink(missing_ok=True)


class DriveClient:
    """Requests to Drive: paced, redirects followed and recorded, sign-in pages not entered."""

    def __init__(
        self,
        ctx: JobContext,
        key: str | None,
        *,
        record: bool = True,
        follow_shortcuts: bool = True,
    ) -> None:
        self.ctx = ctx
        self.key = key
        self.record_enabled = record
        self.follow_shortcuts = follow_shortcuts
        rps = float(ctx.network.get("per_host_rps") or DEFAULT_RPS["api_key" if key else "web"])
        self.interval = 1.0 / rps if rps > 0 else 0.0

    @property
    def mode(self) -> Mode:
        return "api_key" if self.key else "web"

    async def _turn(self, url: str) -> None:
        """The turn of the host of ``url``, shared with all of Maruvan (FR-NET-15)."""
        await self.ctx.pace(url, self.interval)

    def record(self, captured: Captured) -> dict[str, str] | None:
        recorder = self.ctx.recorder
        if recorder is None or not self.record_enabled or not captured.body_path.exists():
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
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
        record: bool = True,
        check: Callable[[Captured], str | None] | None = None,
    ) -> Fetched:
        """GET following redirects; hops are recorded, the answer when ``record``."""
        target = url
        for _ in range(MAX_REDIRECTS + 1):
            await self._turn(target)
            captured = await self.ctx.http.capture(
                target, headers=headers, max_bytes=max_bytes, check=check
            )
            location = captured.location
            if captured.status in REDIRECT_STATUSES and location:
                ids = self.record(captured)
                if links.endpoints().is_sign_in(location):
                    return Fetched(captured, ids, sign_in=True)
                captured.body_path.unlink(missing_ok=True)
                target = location
                continue
            if captured.status in (429, 451) and not self.key:
                self.record(captured)
                captured.body_path.unlink(missing_ok=True)
                raise self.ctx.http.refusal(target, captured.status)  # of Google, not of a file
            return Fetched(captured, self.record(captured) if record else None)
        raise Unavailable(f"too many redirects starting at {mask_url(url)}")

    def api_url(self, path: str, **params: str) -> str:
        assert self.key is not None
        return f"{links.endpoints().api}/{path}?{urlencode({**params, 'key': self.key})}"

    @staticmethod
    def key_headers(drive_id: str, resource_key: str | None) -> dict[str, str]:
        return {"X-Goog-Drive-Resource-Keys": f"{drive_id}/{resource_key}"} if resource_key else {}

    async def api(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = MAX_JSON_BYTES,
        record: bool = True,
        check: Callable[[Captured], str | None] | None = None,
    ) -> Fetched:
        """An API call; a 403 for the rate limit waits and repeats (429 is the session's).

        A quota that is used up raises :class:`QuotaExceeded`: no other request with this
        key would do better, and the next run goes on from here (FR-JOB-15).
        """
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            fetched = await self.request(
                url, headers=headers, max_bytes=max_bytes, record=record, check=check
            )
            if fetched.status not in (403, 429):
                return fetched
            error = parse_api_error(fetched.read(100_000))
            if fetched.status == 403 and error.reason not in QUOTA_REASONS:
                return fetched
            if fetched.record_ids is None:
                self.record(fetched.captured)
            fetched.discard()
            if attempt == RATE_LIMIT_RETRIES or error.reason not in RATE_LIMIT_REASONS:
                raise QuotaExceeded(
                    f"the Drive API quota of the API key is used up: {error.describe()}. It "
                    "comes back with time, a daily one within a day: run the same command "
                    "later, or ask Google for a higher quota in the Google Cloud console"
                )
            delay = RATE_LIMIT_WAIT * 2**attempt
            self.ctx.events.wait(delay, f"Drive API: {error.reason}, waiting")
            await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def resolve(self, link: DriveLink) -> Child:
        """What the start link names: metadata from the API, or the kind from the web."""
        if self.key:
            fetched = await self.api(
                self.api_url(f"files/{link.id}", fields=FILE_FIELDS, supportsAllDrives="true"),
                headers=self.key_headers(link.id, link.resource_key),
            )
            body = fetched.read()
            fetched.discard()
            if fetched.status == 200:
                doc = json.loads(body.decode("utf-8", errors="replace"))
                child = Child.from_api(doc, follow_shortcuts=True)
                if child.gkind == "shortcut":
                    raise Unavailable(f"{link.web_url()}: a shortcut without a target")
                child.resource_key = child.resource_key or link.resource_key
                return child
            error = parse_api_error(body)
            if fetched.status == 404:
                raise Unavailable(
                    f"{link.web_url()}: Drive API answers notFound; the item does not exist or "
                    "is not shared with anyone who has the link"
                )
            if error.reason in ("keyInvalid", "badRequest") or fetched.status == 400:
                raise UsageError(f"Drive API refuses the API key: {error.describe()}")
            if error.reason in ("accessNotConfigured", "SERVICE_DISABLED", "forbidden"):
                raise UsageError(
                    "Drive API is not enabled for the project of the API key, or the key "
                    f"is restricted: {error.describe()}"
                )
            raise AccessDenied(f"{link.web_url()}: Drive API: {error.describe()}")
        if link.kind != "unknown":
            return Child(link.id, link.kind, None, link.resource_key)
        # open?id= redirects to the page of the item: the address tells the kind
        fetched = await self.request(
            links.endpoints().open(link.id, link.resource_key),
            headers=WEB_HEADERS,
            max_bytes=MAX_PAGE_BYTES,
        )
        fetched.discard()
        if fetched.sign_in:
            raise _start_error(Child(link.id, "file", None, link.resource_key), "needs_sign_in")
        if fetched.status == 404:
            raise _start_error(Child(link.id, "file", None, link.resource_key), "not_found")
        found = DriveLink.from_url(fetched.captured.url, any_host=True)
        kind = found.kind if found is not None and found.kind != "unknown" else "file"
        return Child(link.id, kind, None, link.resource_key)

    async def list_once(self, folder: Child) -> tuple[list[Child], str | None]:
        """The first page of a folder, for a dry run."""
        if self.key:
            children, _, error, _ = await self.api_page(folder.drive_id, folder.resource_key, None)
            return children, error
        children, _, error, _ = await self.web_listing(folder.drive_id, folder.resource_key)
        return children, error

    async def api_page(
        self, drive_id: str, resource_key: str | None, token: str | None
    ) -> tuple[list[Child], str | None, str | None, dict[str, str]]:
        """One page of ``files.list``: children, the next token, an error, the record."""
        params = {
            "q": f"'{drive_id}' in parents and trashed = false",
            "fields": f"nextPageToken,files({FILE_FIELDS})",
            "pageSize": str(PAGE_SIZE),
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
            "orderBy": "folder,name",
        }
        if token:
            params["pageToken"] = token
        fetched = await self.api(
            self.api_url("files", **params), headers=self.key_headers(drive_id, resource_key)
        )
        body = fetched.read()
        fetched.discard()
        ids = fetched.record_ids or {}
        if fetched.status != 200:
            error = parse_api_error(body)
            reason = "not_found" if fetched.status == 404 else f"http_{fetched.status}"
            return [], None, f"{reason}: {error.describe()}", ids
        try:
            doc = json.loads(body.decode("utf-8", errors="replace"))
        except ValueError:
            return [], None, "listing: not JSON", ids
        children = [
            Child.from_api(item, follow_shortcuts=self.follow_shortcuts)
            for item in doc.get("files") or []
            if isinstance(item, dict) and item.get("id")
        ]
        return children, doc.get("nextPageToken") or None, None, ids

    async def web_listing(
        self, drive_id: str, resource_key: str | None
    ) -> tuple[list[Child], str | None, str | None, dict[str, str]]:
        """The ``embeddedfolderview`` page: children, the folder title, an error, the record."""
        fetched = await self.request(
            links.endpoints().folder_view(drive_id, resource_key),
            headers=WEB_HEADERS,
            max_bytes=MAX_PAGE_BYTES,
        )
        text = fetched.text()
        fetched.discard()
        ids = fetched.record_ids or {}
        if fetched.sign_in:
            return [], None, "needs_sign_in", ids
        if fetched.status == 404:
            return [], None, "not_found", ids
        if fetched.status != 200:
            return [], None, f"http_{fetched.status}", ids
        page = parse_folder_view(text)
        if page is None:
            return [], None, "listing: the answer is not a Drive folder list", ids
        children = [
            Child(
                drive_id=entry.id,
                gkind="file" if entry.kind == "unknown" else entry.kind,
                name=entry.name,
                resource_key=entry.resource_key,
                info={"listed_modified": entry.modified} if entry.modified else {},
            )
            for entry in page.entries
        ]
        return children, _folder_title(page.title), None, ids


def _folder_title(title: str | None) -> str | None:
    """``Name – Google Drive`` (or a bare name) as ``Name``."""
    if not title:
        return None
    cleaned = re.sub(r"\s*[-–—]\s*Google (?:Drive|Диск)\s*$", "", title).strip()
    return cleaned or None


@dataclass
class Body:
    """One saved body: a file, or one export of a Google document."""

    variant: str
    local: str | None
    size: int
    mime: str | None
    sha256: str
    warc_file: str
    record_id: str
    source_url: str
    checksum_match: bool | None = None
    expected: dict[str, str] = field(default_factory=dict)
    name: str | None = None


class DriveCrawl:
    def __init__(
        self,
        ctx: JobContext,
        opts: CloudGdrivePublicOptions,
        link: DriveLink,
        state: DriveState,
        package: PackageWriter,
        key: str | None,
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        self.link = link
        self.state = state
        self.package = package
        self.client = DriveClient(ctx, key, follow_shortcuts=opts.follow_shortcuts)
        self.types = TypeFilter(opts.skip_types, opts.accept_types)
        self.tally = state.counts()
        self.bytes_done = state.saved_bytes()
        self.errors = 0

    @property
    def mode(self) -> Mode:
        return self.client.mode

    async def run(self) -> RunOutput:
        saved_mode = self.state.meta("mode")
        if saved_mode is None:
            start = await self.client.resolve(self.link)
            _check_start(start)
            self.state.set_meta("mode", self.mode)
            self.state.set_meta("start", start.gkind)
            name = safe_filename(start.name.replace("/", "_")) if start.name else ""
            self.state.add(start, "" if start.kind == "folder" else name, 0, None)
            self.tally = self.state.counts()
            self.ctx.events.emit(
                "log",
                level="info",
                message=f"Google Drive {start.gkind} {start.drive_id} over {self.mode}",
            )
            if self.mode == "web":
                self.ctx.events.emit("log", level="info", message=WEB_LISTING_NOTE)
        else:
            if saved_mode != self.mode:
                raise UsageError(
                    f"this capture was started in mode {saved_mode}; continue it the same way "
                    "or add --fresh to start over"
                )
            self.ctx.events.emit(
                "log", level="info", message="Google Drive: continuing the saved walk"
            )

        stop: str | None = None
        while True:
            stop = self._limit_reached()
            if stop:
                break
            item = self.state.next("file")
            if item is not None:
                await self._fetch(item)
                continue
            folder = self.state.next("folder")
            if folder is not None:
                await self._list(folder)
                continue
            if self.state.requeue_deferred(self.opts.quota_retries):
                self.tally = self.state.counts()
                continue
            break
        self.tally = self.state.counts()

        first, first_state, first_reason = self.state.start()
        if first_state == "failed" and first_reason and not self.tally[("file", "done")]:
            raise _start_error(
                Child(first.drive_id, first.gkind, first.name, first.resource_key),
                first_reason,
                proxied=self.ctx.http.proxied(self.link.web_url()),
            )
        for written, role, mime in (
            (self._write_log(), "log", "text/tab-separated-values"),
            (self._write_inventory(), "raw", "application/jsonl"),
        ):
            if written:
                self.package.register(written, role, mime)
        return self._output(stop)

    # --- queue -------------------------------------------------------------------------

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

    def _fail(self, item: Item, reason: str) -> None:
        self.errors += 1
        self.state.set_state(item, "failed", reason)
        self._move(item.kind, "failed")
        self.ctx.events.warning(f"{item.url}: {reason}")

    def _defer(self, item: Item, reason: str) -> None:
        self.state.update(item, state="deferred", reason=reason, attempts=item.attempts + 1)
        self._move(item.kind, "deferred")
        self.ctx.events.warning(f"{item.url}: {reason}; it will be tried again later")

    async def _list(self, folder: Item) -> None:
        children: list[Child] = []
        records: list[dict[str, str]] = []
        title = None
        error = None
        if self.mode == "api_key":
            token = None
            while True:
                page, token, error, ids = await self.client.api_page(
                    folder.drive_id, folder.resource_key, token
                )
                children.extend(page)
                records.append(ids)
                if error or not token:
                    break
        else:
            children, title, error, ids = await self.client.web_listing(
                folder.drive_id, folder.resource_key
            )
            records.append(ids)
        listing = next((r for r in records if r), {})
        if error is not None:
            self._fail(folder, f"listing: {error}" if ":" not in error else error)
            return
        if folder.name is None and title:
            self.state.update(folder, name=title)
            folder = self.state.get(folder.id)
        added = sum(self._queue(folder, child, listing) for child in children)
        entity = self._folder_entity(folder, len(children), len(records), listing)
        self.state.done(folder, [entity])
        self._move("folder", "done")
        self.ctx.events.progress(
            "list",
            done=self.tally[("folder", "done")],
            total=self.tally[("folder", "done")] + self.tally[("folder", "queued")],
            current=folder.url,
            message=f"{len(children)} entries, {added} queued",
        )

    def _queue(self, folder: Item, child: Child, listing: dict[str, str]) -> int:
        if not child.drive_id:
            return 0
        name = safe_filename((child.name or child.drive_id).replace("/", "_"))
        rel = posixpath.join(folder.rel, name) if folder.rel else name
        reason = None
        if child.kind == "folder":
            if self._excluded(rel):
                reason = "exclude"
            elif folder.depth >= self.opts.max_depth:
                reason = "max_depth"
        else:
            reason = self._file_reason(child, rel)
        state = "skipped" if reason else "queued"
        if not self.state.add(
            child, rel, folder.depth + 1, folder.entity_id, listing, state=state, reason=reason
        ):
            return 0  # seen already: a second parent or a shortcut to a known item
        self.tally[(child.kind, state)] += 1
        return 0 if reason else 1

    def _excluded(self, rel: str) -> bool:
        return any(fnmatch.fnmatchcase(rel, pattern) for pattern in self.opts.exclude)

    def _file_reason(self, child: Child, rel: str) -> str | None:
        if child.gkind == "shortcut":
            return "shortcut"
        if child.gkind == "form":
            return "not_exportable:form"
        if child.gkind == "google_other":
            return f"not_exportable:{child.mime or 'google'}"
        if self._excluded(rel):
            return "exclude"
        if self.opts.include and not any(
            fnmatch.fnmatchcase(rel, pattern) for pattern in self.opts.include
        ):
            return "include"
        probe = posixpath.basename(rel)
        if child.gkind in DOC_KINDS:
            formats = self.opts.formats_for(child.gkind)
            if not formats:
                return "no_export_formats"
            probe = f"{probe}.{formats[0]}"
        type_reason = self.types.by_url("https://host/" + probe)
        if type_reason:
            return type_reason
        limit = self.opts.max_file_bytes
        if child.size is not None and limit is not None and child.size > limit:
            return "max_file_bytes"
        if self.opts.metadata_only:
            return "metadata_only"
        return None

    # --- files -------------------------------------------------------------------------

    async def _fetch(self, item: Item) -> None:
        if item.gkind in DOC_KINDS:
            await self._export(item)
        else:
            await self._download(item)

    def _check(self, captured: Captured) -> str | None:
        """Refuse a body over ``max_file_bytes`` by its ``Content-Length``, unread."""
        limit = self.opts.max_file_bytes
        declared = captured.header("content-length")
        if limit is not None and declared and declared.isdigit() and int(declared) > limit:
            return "max_file_bytes"
        return None

    def _max_bytes(self) -> int | None:
        limit = self.opts.max_file_bytes
        return int(limit) + 1 if limit is not None else None

    async def _download(self, item: Item) -> None:
        if self.mode == "api_key":
            url = self.client.api_url(
                f"files/{item.drive_id}", alt="media", supportsAllDrives="true"
            )
            fetched = await self.client.api(
                url,
                headers=self.client.key_headers(item.drive_id, item.resource_key),
                max_bytes=self._max_bytes(),
                record=False,
                check=self._check,
            )
        else:
            url = links.endpoints().download(item.drive_id, item.resource_key)
            fetched = await self.client.request(
                url,
                headers=WEB_HEADERS,
                max_bytes=self._max_bytes(),
                record=False,
                check=self._check,
            )
        try:
            if self.mode == "web" and _is_page(fetched):
                # an HTML page where a file was expected: the virus-scan notice or an error
                confirmed = await self._through_page(item, fetched)
                if confirmed is None:
                    return
                fetched = confirmed
            problem = self._problem(fetched, item)
            if problem is not None:
                if fetched.record_ids is None and not fetched.sign_in:
                    self.client.record(fetched.captured)
                self._settle(item, problem)
                return
            body = self._store(item, "file", fetched.captured, None)
            if item.name is None and body.name:
                # a start link has no name: Drive tells it in Content-Disposition
                self.state.update(item, name=body.name)
                item = self.state.get(item.id)
            self._finish(item, [self._file_entity(item, body)], body.size)
        finally:
            fetched.discard()

    def _page_reason(self, item: Item, fetched: Fetched) -> str:
        """Why an HTML page came instead of the file (it is recorded as provenance)."""
        page = parse_download_page(fetched.text(), fetched.captured.url)
        if fetched.record_ids is None:
            fetched.record_ids = self.client.record(fetched.captured)
        status = fetched.status
        if page.quota_exceeded:
            return "quota_exceeded: " + (page.error or "download quota exceeded")
        detail = page.error or page.title or "an HTML page instead of the file"
        if status == 404:
            return f"not_found: {detail}"
        if status == 403:
            return f"http_403: {detail} (downloads may be disabled by the owner)"
        if status != 200:
            return f"http_{status}: {detail}"
        return f"not_a_file: {detail}"

    def _settle(self, item: Item, reason: str) -> None:
        if reason.startswith(RETRYABLE):
            self._defer(item, reason)
        else:
            self._fail(item, reason)

    async def _through_page(self, item: Item, fetched: Fetched) -> Fetched | None:
        """Press "Download anyway" on the virus-scan notice; anything else is a reason."""
        page = parse_download_page(fetched.text(), fetched.captured.url)
        if page.confirm_url is None or fetched.status != 200:
            self._settle(item, self._page_reason(item, fetched))
            fetched.discard()
            return None
        if fetched.record_ids is None:
            self.client.record(fetched.captured)  # the notice is part of the provenance
        fetched.discard()
        self.ctx.events.emit(
            "log",
            level="debug",
            message=f"{item.url}: Google did not scan the file for viruses; downloading it",
        )
        confirmed = await self.client.request(
            page.confirm_url,
            headers=WEB_HEADERS,
            max_bytes=self._max_bytes(),
            record=False,
            check=self._check,
        )
        if _is_page(confirmed):
            self._settle(item, self._page_reason(item, confirmed))
            confirmed.discard()
            return None
        return confirmed

    def _problem(self, fetched: Fetched, item: Item) -> str | None:
        """Why the answer is not the file, or None."""
        captured = fetched.captured
        if fetched.sign_in:
            return "needs_sign_in"
        if captured.rejected:
            return captured.rejected
        if captured.status == 200 and captured.truncated:
            return "max_file_bytes" if captured.truncated == "length" else "truncated_time"
        if captured.status == 200:
            return None
        if self.mode == "api_key":
            error = parse_api_error(fetched.read(100_000))
            if error.reason == "downloadQuotaExceeded":
                return f"quota_exceeded: {error.describe()}"
            if error.reason == "cannotDownloadFile":
                return f"download_disabled: {error.describe()} (the owner disabled downloads)"
            if error.reason == "cannotDownloadAbusiveFile":
                return f"flagged_as_abusive: {error.describe()}"
            if captured.status == 404:
                return f"not_found: {error.describe()}"
            reason = f"http_{captured.status}: {error.describe()}"
        else:
            reason = f"http_{captured.status}"
            if captured.status == 404:
                return "not_found"
        if captured.status == 403:
            if item.info.get("can_download") is False:
                reason += " (the owner disabled downloads for viewers)"
            else:
                reason += " (downloads may be disabled by the owner)"
        return reason

    async def _export(self, item: Item) -> None:
        formats = self.opts.formats_for(item.gkind)
        bodies: list[Body] = []
        errors: dict[str, str] = {}
        for fmt in formats:
            fetched = await self._export_one(item, fmt)
            try:
                problem = self._page_reason(item, fetched) if _is_page(fetched) else None
                problem = problem or self._problem(fetched, item)
                if problem is not None:
                    if fetched.record_ids is None and not fetched.sign_in:
                        self.client.record(fetched.captured)
                    errors[fmt] = problem
                    if problem.startswith(("needs_sign_in", "not_found")):
                        break  # the other formats will not fare better
                    continue
                if item.name is None:
                    # a start link has no name: Docs tells it in Content-Disposition
                    title = disposition_name(fetched.captured.header("content-disposition"))
                    stem = title.removesuffix(f".{fmt}") if title else None
                    if stem:
                        rel = item.rel or safe_filename(stem.replace("/", "_"))
                        self.state.update(item, name=stem, rel=rel)
                        item = self.state.get(item.id)
                bodies.append(self._store(item, fmt, fetched.captured, fmt))
            finally:
                fetched.discard()
        if not bodies:
            self._settle(item, next(iter(errors.values()), "no_export_formats"))
            return
        reason = None
        if errors:
            reason = "partial_export: " + "; ".join(f"{f}={r}" for f, r in errors.items())
            self.ctx.events.warning(f"{item.url}: {reason}")
        entities = self._document_entities(item, bodies, errors)
        self._finish(item, entities, sum(b.size for b in bodies), reason)

    async def _export_one(self, item: Item, fmt: str) -> Fetched:
        assert item.gkind in DOC_KINDS
        kind = item.gkind
        web = links.endpoints().export(kind, item.drive_id, fmt, item.resource_key)
        if self.mode == "api_key":
            url = self.client.api_url(f"files/{item.drive_id}/export", mimeType=EXPORT_MIME[fmt])
            fetched = await self.client.api(
                url,
                headers=self.client.key_headers(item.drive_id, item.resource_key),
                max_bytes=self._max_bytes(),
                record=False,
                check=self._check,
            )
            if fetched.status != 403:
                return fetched
            error = parse_api_error(fetched.read(100_000))
            if error.reason != "exportSizeLimitExceeded":
                return fetched
            # files.export stops at 10 MB; the export of Docs itself has no such limit
            self.client.record(fetched.captured)
            fetched.discard()
            self.ctx.events.emit(
                "log", level="debug", message=f"{item.url}: over 10 MB, exporting {fmt} by the web"
            )
        return await self.client.request(
            web,
            headers=WEB_HEADERS,
            max_bytes=self._max_bytes(),
            record=False,
            check=self._check,
        )

    def _finish(
        self, item: Item, entities: list[dict[str, Any]], size: int, reason: str | None = None
    ) -> None:
        self.state.done(item, entities, size, reason)
        self._move("file", "done")
        self.bytes_done += size
        self.ctx.events.progress(
            "download",
            done=self.tally[("file", "done")],
            total=self.tally[("file", "done")] + self.tally[("file", "queued")],
            bytes_=self.bytes_done,
            current=item.url,
        )

    def _store(self, item: Item, variant: str, captured: Captured, fmt: str | None) -> Body:
        """Write one body to ``files/`` and WARC as the payload policy says (FR-REC-04)."""
        size = captured.size
        disposition = captured.header("content-disposition")
        name = item.name or disposition_name(disposition) or filename_from(captured.url, None)
        if fmt is None:
            desired = item.rel or safe_filename(name.replace("/", "_"))
            title = name
        else:
            base = item.rel or safe_filename((item.name or item.drive_id).replace("/", "_"))
            desired = f"{base}.{fmt}"
            title = f"{item.name or item.drive_id}.{fmt}"
        expected: dict[str, str] = {}
        checksum_match = None
        if fmt is None:
            expected = {a: v for a, v in item.checksums.items() if a in VERIFIED}
            if expected:
                computed = {"sha256": captured.sha256, "sha1": captured.sha1}
                if "md5" in expected:
                    computed["md5"] = _md5(captured.body_path)
                checksum_match = all(computed[a] == v for a, v in expected.items())
                if not checksum_match:
                    self.ctx.events.warning(
                        f"{item.url}: the content does not match the checksums of Drive"
                    )
            if item.size is not None and size != item.size:
                self.ctx.events.warning(
                    f"{item.url}: received {size} bytes, Drive said {item.size}; "
                    "the file may have changed"
                )
        mime = _mime(captured) or (EXPORT_MIME.get(fmt) if fmt else item.mime)
        policy = self.opts.payload_policy
        if policy == "auto":
            policy = "both" if size <= self.opts.payload_threshold else "files-only"
        local = None
        if policy in ("both", "files-only"):
            local = self.state.local(
                item,
                variant,
                "files/" + "/".join(s for s in desired.split("/") if s),
                lambda path: (self.package.data / path).exists(),
            )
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
        return Body(
            variant=variant,
            local=local,
            size=size,
            mime=mime,
            sha256=captured.sha256,
            warc_file=warc_file,
            record_id=record_id,
            source_url=mask_url(captured.url),
            checksum_match=checksum_match,
            expected=expected,
            name=title,
        )

    # --- entities ----------------------------------------------------------------------

    def _raw_ref(self, warc_file: str, record_id: str) -> dict[str, str]:
        return {
            "capture_id": self.ctx.capture_id,
            "artifact": f"data/api/{warc_file}" if warc_file else "data/api",
            "locator": record_id,
        }

    def _entity(self, item: Item, **fields: Any) -> dict[str, Any]:
        author = None
        owners = item.info.get("owners")
        if owners:
            author = {"native_id": None, "name": ", ".join(owners), "entity_id": None}
        entity: dict[str, Any] = {
            "id": item.entity_id,
            "project_id": self.ctx.project_id,
            "kind": "file",
            "platform": PLATFORM,
            "native_id": item.drive_id,
            "url": item.url,
            "parent_id": item.parent_entity,
            "author": author,
            "created_at": item.created,
            "edited_at": item.modified,
            "title": item.name or item.drive_id,
            "file": None,
        }
        entity.update(fields)
        return entity

    def _extra(self, item: Item) -> dict[str, Any]:
        extra: dict[str, Any] = {"drive_id": item.drive_id, "path": item.rel, "mode": self.mode}
        if item.gkind != "file":
            extra["google_type"] = item.gkind
        if item.mime:
            extra["mime_type"] = item.mime
        if item.resource_key:
            extra["resource_key"] = item.resource_key
        if item.size is not None:
            extra["listed_size"] = item.size
        if item.checksums:
            extra["drive_checksums"] = item.checksums
        for key in ("description", "listed_modified", "shortcut_id", "can_download"):
            if key in item.info:
                extra[key] = item.info[key]
        return extra

    def _file_info(self, body: Body) -> dict[str, Any] | None:
        if body.local is None:
            return None
        return {
            "path": f"data/{body.local}",
            "size": body.size,
            "mime": body.mime,
            "sha256": body.sha256,
            "source_checksums": body.expected,
            "checksum_match": body.checksum_match,
        }

    def _file_entity(self, item: Item, body: Body) -> dict[str, Any]:
        return self._entity(
            item,
            title=item.name or body.name,
            file=self._file_info(body),
            extra=self._extra(item),
            raw_ref=self._raw_ref(body.warc_file, body.record_id),
            first_seen_capture_id=self.ctx.capture_id,
            last_seen_capture_id=self.ctx.capture_id,
            deleted_detected_at=None,
            content_hash=f"sha256:{body.sha256}",
        )

    def _document_entities(
        self, item: Item, bodies: list[Body], errors: dict[str, str]
    ) -> list[dict[str, Any]]:
        """The document with its first export; each other export is an entity inside it."""
        main, *others = bodies
        others_ids = [new_id("ent") for _ in others]
        extra = self._extra(item)
        extra["exports"] = [
            {
                "format": b.variant,
                "path": f"data/{b.local}" if b.local else None,
                "size": b.size,
                "sha256": b.sha256,
                "mime": b.mime,
            }
            for b in bodies
        ]
        if errors:
            extra["export_errors"] = errors
        document = self._entity(
            item,
            file=self._file_info(main),
            attachments=[
                {"entity_id": i, "role": f"export:{b.variant}"}
                for i, b in zip(others_ids, others, strict=True)
            ],
            extra=extra,
            raw_ref=self._raw_ref(main.warc_file, main.record_id),
            first_seen_capture_id=self.ctx.capture_id,
            last_seen_capture_id=self.ctx.capture_id,
            deleted_detected_at=None,
            content_hash=f"sha256:{main.sha256}",
        )
        entities = [document]
        for entity_id, body in zip(others_ids, others, strict=True):
            entities.append(
                {
                    **self._entity(item),
                    "id": entity_id,
                    "native_id": f"{item.drive_id}#export={body.variant}",
                    "url": _export_url(item, body.variant),
                    "parent_id": item.entity_id,
                    "title": body.name,
                    "file": self._file_info(body),
                    "extra": {
                        "drive_id": item.drive_id,
                        "export_of": item.entity_id,
                        "format": body.variant,
                    },
                    "raw_ref": self._raw_ref(body.warc_file, body.record_id),
                    "first_seen_capture_id": self.ctx.capture_id,
                    "last_seen_capture_id": self.ctx.capture_id,
                    "deleted_detected_at": None,
                    "content_hash": f"sha256:{body.sha256}",
                }
            )
        return entities

    def _folder_entity(
        self, folder: Item, entries: int, pages: int, listing: dict[str, str]
    ) -> dict[str, Any]:
        extra = self._extra(folder)
        extra.pop("google_type", None)
        extra.update({"entries": entries, "listing": "api" if self.mode == "api_key" else "web"})
        if pages > 1:
            extra["pages"] = pages
        native = folder.drive_id
        return self._entity(
            folder,
            kind="folder",
            title=folder.name or folder.drive_id,
            extra=extra,
            raw_ref=self._raw_ref(listing.get("file", ""), listing.get("response", "")),
            first_seen_capture_id=self.ctx.capture_id,
            last_seen_capture_id=self.ctx.capture_id,
            deleted_detected_at=None,
            content_hash="sha256:"
            + hashlib.sha256(f"{native} {folder.modified or ''} {entries}".encode()).hexdigest(),
        )

    def _unsaved_entity(self, item: Item, state: str, reason: str | None) -> dict[str, Any]:
        """Metadata of an item that was not saved: it stays visible with its reason."""
        extra = self._extra(item)
        extra["not_saved"] = f"{state}:{reason}"
        listing = item.listing
        return self._entity(
            item,
            kind="folder" if item.kind == "folder" else "file",
            extra=extra,
            raw_ref=self._raw_ref(listing.get("file", ""), listing.get("response", "")),
            first_seen_capture_id=self.ctx.capture_id,
            last_seen_capture_id=self.ctx.capture_id,
            deleted_detected_at=None,
            content_hash="sha256:"
            + hashlib.sha256(f"{item.drive_id} {state}:{reason}".encode()).hexdigest(),
        )

    # --- output ------------------------------------------------------------------------

    def _write_log(self) -> str | None:
        rows = [
            (item.rel or item.drive_id, item.url, f"{state}:{reason}")
            for item, state, reason, _ in self.state.rows()
            if state in ("skipped", "failed", "deferred") or (state == "done" and reason)
        ]
        if not rows:
            return None
        relpath = "logs/skipped.tsv"
        with self.package.path(relpath).open("w", encoding="utf-8", newline="") as fh:
            fh.write("\t".join(SKIPPED_LOG_HEADER) + "\n")
            for cells in rows:
                fh.write("\t".join(c.replace("\t", " ").replace("\n", " ") for c in cells) + "\n")
        return relpath

    def _write_inventory(self) -> str:
        """One line per item: Drive metadata, saved bodies and the checksum check."""
        with self.package.path(INVENTORY).open("w", encoding="utf-8") as fh:
            for item, state, reason, entities in self.state.rows():
                bodies = [
                    {
                        "path": e["file"]["path"],
                        "size": e["file"]["size"],
                        "sha256": e["file"]["sha256"],
                        **({"format": e["extra"]["format"]} if "format" in e["extra"] else {}),
                    }
                    for e in entities
                    if e.get("file")
                ]
                main = entities[0]["file"] if entities and entities[0].get("file") else None
                line = {
                    "drive_id": item.drive_id,
                    "kind": item.gkind,
                    "name": item.name,
                    "path": item.rel,
                    "url": item.url,
                    "mime_type": item.mime,
                    "size": item.size,
                    "created": item.created,
                    "modified": item.modified,
                    "drive_checksums": item.checksums,
                    "state": state,
                    "reason": reason,
                    "files": bodies,
                    "checksum_match": main.get("checksum_match") if main else None,
                }
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        return INVENTORY

    def _output(self, stop: str | None) -> RunOutput:
        counts = self.state.counts()
        entities: list[dict[str, Any]] = []
        for item, state, reason, saved in self.state.rows():
            if saved:
                entities.extend(saved)
            elif state in ("skipped", "failed", "deferred"):
                entities.append(self._unsaved_entity(item, state, reason))
        skipped: list[dict[str, Any]] = [
            {"reason": reason, "count": count}
            for reason, count in sorted(self.state.reasons("skipped").items())
        ]
        failed_reasons = self.state.reasons("failed")
        failed: list[dict[str, Any]] = [
            {"reason": f"failed:{reason.split(':', 1)[0]}", "count": count}
            for reason, count in sorted(failed_reasons.items())
        ]
        partial_exports = sum(
            count for reason, count in self.state.reasons("done").items() if reason != "None"
        )
        if partial_exports:
            failed.append({"reason": "failed:partial_export", "count": partial_exports})
        mismatches = sum(
            1
            for e in entities
            if e["kind"] == "file" and e["file"] and e["file"]["checksum_match"] is False
        )
        retryable = sum(
            count for reason, count in failed_reasons.items() if reason.startswith(RETRYABLE)
        )
        coverage: dict[str, Any] = {
            "complete": stop is None and not failed,
            "mode": self.mode,
            "listing": "api" if self.mode == "api_key" else "web",
            "start": self.state.meta("start"),
            "skipped": _merge(skipped) + _merge(failed),
        }
        if self.mode == "web":
            coverage["note"] = WEB_LISTING_NOTE
        if mismatches:
            coverage["checksum_mismatches"] = mismatches
        if stop:
            coverage["stopped_by"] = stop
            coverage["folders_left"] = counts[("folder", "queued")]
            coverage["files_left"] = counts[("file", "queued")]
        exported = sum(
            1 for e in entities if e["kind"] == "file" and "exports" in (e.get("extra") or {})
        )
        output = RunOutput(
            entities=entities,
            stats={
                "entities": dict(Counter(str(e["kind"]) for e in entities)),
                "folders": counts[("folder", "done")],
                "files": counts[("file", "done")],
                "google_documents": exported,
                "bytes": self.state.saved_bytes(),
                "errors": self.errors,
            },
            coverage=coverage,
            status="partial" if stop or retryable else "complete",
        )
        if stop:
            output.message = (
                f"stopped: {stop}; {coverage['files_left']} files and "
                f"{coverage['folders_left']} folders left; raise the limit in the strategy "
                "options to save more"
            )
        elif retryable:
            output.message = (
                f"{retryable} files hit the download quota of Google Drive; run again later "
                "to save them (see logs/skipped.tsv)"
            )
        elif failed:
            total = sum(int(entry["count"]) for entry in failed)
            output.message = f"{total} folders or files could not be saved: see logs/skipped.tsv"
        if mismatches:
            output.exit_code = int(ExitCode.INVALID)
            output.message = (
                f"{mismatches} files do not match the checksums of Drive; they are saved, "
                "check the source"
            )
        return output


_FILENAME_STAR = re.compile(r"filename\*\s*=\s*([\w!#$%&+^`{}~-]*)'[^']*'([^;\s]+)", re.IGNORECASE)
_FILENAME = re.compile(r'filename\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;\s]+))', re.IGNORECASE)


def disposition_name(value: str | None) -> str | None:
    """The file name of ``Content-Disposition``, ``filename*`` first (RFC 6266).

    Drive puts the real title only there: its plain ``filename`` drops spaces and letters
    outside ASCII. The name is returned as sent; paths make it safe themselves.
    """
    if not value:
        return None
    match = _FILENAME_STAR.search(value)
    if match:
        charset = match.group(1) or "utf-8"
        try:
            name = unquote(match.group(2), encoding=charset, errors="replace")
        except LookupError:
            name = unquote(match.group(2))
        return name.strip() or None
    match = _FILENAME.search(value)
    if match:
        name = match.group(1) if match.group(1) is not None else match.group(2)
        return re.sub(r"\\(.)", r"\1", name).strip() or None
    return None


def _merge(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: Counter[str] = Counter()
    for entry in entries:
        merged[str(entry["reason"])] += int(entry["count"])
    return [{"reason": reason, "count": count} for reason, count in sorted(merged.items())]


def _export_url(item: Item, fmt: str) -> str:
    return links.CANONICAL.export(
        item.gkind,  # type: ignore[arg-type]
        item.drive_id,
        fmt,
        item.resource_key,
    )


def _is_page(fetched: Fetched) -> bool:
    """An HTML page, not a file: Google sends files with ``Content-Disposition: attachment``."""
    captured = fetched.captured
    if fetched.sign_in or captured.rejected or captured.status in REDIRECT_STATUSES:
        return False
    if "attachment" in (captured.header("content-disposition") or "").lower():
        return False
    return captured.mime in ("text/html", "application/xhtml+xml")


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


def _mime(captured: Captured) -> str | None:
    value = captured.header("content-type")
    return value.split(";", 1)[0].strip() if value else None


__all__ = ["CloudGdrivePublic", "CloudGdrivePublicOptions", "DriveState"]
