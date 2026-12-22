"""Strategy ``cloud.yandex_disk.public``: a public file or folder of Yandex Disk (catalog 1.7).

Three steps:

1. **Listing.** Maruvan walks the resource over the public API without authorization
   (``api.py``): pages of 1000 items, every folder. The answers go to
   ``data/api/yadisk-api-*.warc.gz``; the listing is kept in ``.tmp/`` for a resumed capture.
2. **Download.** ydiskarc (``ydiskarc.py``) saves the files and its ``_metadata.json`` files
   into ``data/raw/ydiskarc/`` in the folder structure of the resource; a resumed capture runs
   it with ``--update`` after removing files cut by the interruption.
3. **Check.** Every listed file is looked up in the output of ydiskarc; its size, MD5 and
   SHA-256 are compared with the API (ydiskarc checks nothing). Files move to ``data/files/``
   in the same structure; by ``payload_policy`` (FR-REC-04) the WARC gets a ``resource`` record
   with the body or a ``metadata`` record with the digest and the path. The inventory with the
   results is ``data/raw/yadisk/inventory.jsonl``; files ydiskarc did not save are listed in
   ``data/logs/skipped.tsv`` and make the capture partial.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import posixpath
from collections import Counter, deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ByteSize, ConfigDict, Field

from maruvan_core.context import JobContext
from maruvan_core.exitcodes import ExitCode
from maruvan_core.ids import new_id
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    NEEDS_INSTALL,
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
from maruvan_core.tools import ToolResult

from ..file_http import safe_filename
from ..formats import YANDEX_DISK_FORMATS, extra_schema
from .api import (
    WARC_PREFIX,
    ApiResponse,
    PublicApi,
    item_url,
    public_link,
    raise_for,
)
from .ydiskarc import METADATA_FILE, TOOL_LIST_LIMIT, Ydiskarc, finished

PLATFORM = "yandex_disk"
RAW_TOOL_DIR = "raw/ydiskarc"
INVENTORY = "raw/yadisk/inventory.jsonl"
SKIPPED_LOG = "logs/skipped.tsv"
SKIPPED_LOG_HEADER = ("path", "url", "reason")
LISTING_STATE = "yadisk-listing.json"
SAVED_STATE = "yadisk-saved.jsonl"
CHECKED = ("md5", "sha256")
"""Checksums of the API compared with the saved files."""
ITEM_FIELDS = (
    "name",
    "path",
    "type",
    "size",
    "created",
    "modified",
    "md5",
    "sha256",
    "mime_type",
    "media_type",
    "resource_id",
    "public_key",
    "public_url",
    "antivirus_status",
    "revision",
)
"""Fields of an API item kept in the listing; the temporary download link is dropped."""


class CloudYandexDiskPublicOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metadata_only: bool = Field(
        default=False,
        description=(
            "Save the structure and the metadata only: the API answers in WARC, entities "
            "and the inventory; no files (ydiskarc sync --nofiles)."
        ),
    )
    verify_checksums: bool = Field(
        default=True,
        description=(
            "Compare MD5 and SHA-256 of every saved file with the API; a mismatch ends "
            "with exit code 5."
        ),
    )
    parallel: int | None = Field(
        default=None,
        ge=1,
        le=16,
        description=(
            "Parallel downloads (ydiskarc --parallel, version 1.2 and newer); ydiskarc 1.1 "
            "downloads one file at a time and the option is ignored."
        ),
    )
    payload_policy: Literal["auto", "files-only", "warc-only", "both"] = Field(
        default="auto",
        description=(
            "Where file bodies go: files/ and a WARC resource record (both), only one of "
            "them, or auto: both up to payload_threshold, files-only above it (FR-REC-04)."
        ),
    )
    payload_threshold: ByteSize = Field(default=ByteSize(100_000_000))


@dataclass
class Entry:
    """A folder or a file of the public resource, as the API listed it."""

    path: str
    """Path inside the resource: ``/`` for the link itself, ``/Docs/a.pdf`` inside it."""
    kind: str
    name: str
    parent: str | None
    entity_id: str
    item: dict[str, Any]
    ref: dict[str, str]
    """WARC file and record of the API answer that described the entry."""
    total: int | None = None
    """Items of a folder, as the API counts them."""
    local: str | None = None
    """``files/<path>`` of a file in the package."""


@dataclass
class Listing:
    link: str
    start: str
    entries: list[Entry] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    """Folders that could not be listed: path and reason."""

    def save(self, path: Path) -> None:
        data = {
            "link": self.link,
            "start": self.start,
            "entries": [asdict(e) for e in self.entries],
            "failed": self.failed,
        }
        tmp = path.with_suffix(".part")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> Listing | None:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            str(data["link"]),
            str(data["start"]),
            [Entry(**e) for e in data["entries"]],
            [(str(p), str(r)) for p, r in data.get("failed", [])],
        )

    @property
    def files(self) -> list[Entry]:
        return [e for e in self.entries if e.kind == "file"]

    @property
    def folders(self) -> list[Entry]:
        return [e for e in self.entries if e.kind == "folder"]


class CloudYandexDiskPublic:
    id: ClassVar[str] = "cloud.yandex_disk.public"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Публичный файл или папка Яндекс.Диска",
        "en": "Public file or folder of Yandex Disk",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Опись публичного ресурса через API без авторизации (ответы в WARC), загрузка "
            "файлов утилитой ydiskarc в исходной структуре папок, сверка размера, MD5 и "
            "SHA-256 с API, продолжение после остановки"
        ),
        "en": (
            "List a public resource over the API without authorization (answers in WARC), "
            "download its files with ydiskarc in the folder structure, compare size, MD5 and "
            "SHA-256 with the API, resume after a stop"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Все файлы с папками; размер, MD5 и SHA-256 сверяются с API",
            "Ответы API сохраняются в WARC",
        ),
        "en": (
            "Every file with its folders; size, MD5 and SHA-256 are checked against the API",
            "The answers of the API are kept in WARC",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Нужна внешняя программа ydiskarc",
            "Ссылка на папку внутри открытой папки не поддерживается",
        ),
        "en": (
            "Needs the external program ydiskarc",
            "A link to a folder inside a public folder is not supported",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"cloud.yandex_disk"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"warc_output", "resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ("tool:ydiskarc",)
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:client_cert"})
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file", "folder"}),
        platform="yandex_disk",
        extra_schema=extra_schema("cloud.yandex_disk.public"),
        formats=YANDEX_DISK_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = CloudYandexDiskPublicOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type != "cloud.yandex_disk":
            return Assessment(applicable=False)
        warnings: list[Text] = []
        status = Ydiskarc.status()
        access = NEEDS_NOTHING if status.usable else NEEDS_INSTALL
        if not status.usable:
            warnings.append(status.message)
        if candidate.access.get("level") == "unavailable":
            access = 0
            warnings.append(
                {
                    "ru": (
                        "Публичный API не описывает эту ссылку: ресурс мог быть удалён или "
                        "закрыт, либо владелец запретил скачивание"
                    ),
                    "en": (
                        "the public API does not describe this link: the resource may be deleted, "
                        "closed, or the owner forbade downloads"
                    ),
                }
            )
        estimate = dict(candidate.estimate)
        if isinstance(estimate.get("bytes"), int):
            estimate["requests"] = 2  # one file: its description and the file
        return Assessment(
            applicable=True,
            rating=Rating(completeness=0.95, speed=0.8, access=access, reliability=0.9),
            warnings=warnings,
            estimate=estimate,
            requires=["tool:ydiskarc"],
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = CloudYandexDiskPublicOptions.model_validate(options.model_dump())
        link = public_link(candidate.canonical_url)
        api = PublicApi(ctx, record=False)
        doc = raise_for(await api.resource(link), link)
        warnings: list[str] = []
        if doc.get("type") != "dir":
            size = doc.get("size") if isinstance(doc.get("size"), int) else None
            return {
                "kind": "file",
                "title": doc.get("name"),
                "estimate": {"files": 1, "bytes": 0 if opts.metadata_only else size},
                "warnings": warnings,
            }
        items, total = _embedded(doc)
        files = [i for i in items if i.get("type") != "dir"]
        folders = [i for i in items if i.get("type") == "dir"]
        if total is not None and total > TOOL_LIST_LIMIT:
            warnings.append(
                f"the folder has {total} items; ydiskarc 1.1 downloads only the first "
                f"{TOOL_LIST_LIMIT} of a folder, the rest will be listed but not saved"
            )
        return {
            "kind": "folder",
            "title": doc.get("name"),
            "top_level": {
                "items": total if total is not None else len(items),
                "files": len(files),
                "folders": len(folders),
                "bytes": sum(int(i.get("size") or 0) for i in files),
            },
            # the API reports no size of a folder: the whole tree is known after the listing
            "estimate": {"files": None, "bytes": None, "requests": None},
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = CloudYandexDiskPublicOptions.model_validate(options.model_dump())
        link = public_link(candidate.canonical_url)
        tool = Ydiskarc.require()
        package = ctx.require_package()
        ctx.start_warc("api", prefix=WARC_PREFIX)
        capture = YandexDiskCapture(ctx, opts, link, tool, package)
        return await capture.run()


def _embedded(doc: dict[str, Any]) -> tuple[list[dict[str, Any]], int | None]:
    embedded = doc.get("_embedded")
    if not isinstance(embedded, dict):
        return [], None
    items = [i for i in embedded.get("items") or [] if isinstance(i, dict)]
    total = embedded.get("total")
    return items, total if isinstance(total, int) else None


def _item(raw: dict[str, Any]) -> dict[str, Any]:
    return {k: raw[k] for k in ITEM_FIELDS if raw.get(k) is not None}


class YandexDiskCapture:
    def __init__(
        self,
        ctx: JobContext,
        opts: CloudYandexDiskPublicOptions,
        link: str,
        tool: Ydiskarc,
        package: PackageWriter,
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        self.link = link
        self.tool = tool
        self.package = package
        self.api = PublicApi(ctx)
        self.raw = package.path(f"{RAW_TOOL_DIR}/.keep").parent
        self.errors = 0

    async def run(self) -> RunOutput:
        listing = await self._listing()
        tool_result = await self._download(listing)
        saved = self._check(listing, tool_result)
        return self._output(listing, saved, tool_result)

    # --- 1. listing ------------------------------------------------------------------------

    async def _listing(self) -> Listing:
        state = self.package.tmp / LISTING_STATE
        listing = Listing.load(state) if self.ctx.resume else None
        if listing is not None and listing.link == self.link:
            self.ctx.events.emit("log", level="info", message="listing: continuing the saved one")
            return listing
        listing = await self._walk()
        _assign_local(listing)
        listing.save(state)
        return listing

    async def _walk(self) -> Listing:
        first = await self.api.resource(self.link)
        doc = raise_for(first, self.link)
        is_dir = doc.get("type") == "dir"
        root = Entry(
            "/",
            "folder" if is_dir else "file",
            str(doc.get("name") or self.link),
            None,
            new_id("ent"),
            _item(doc),
            first.record,
        )
        listing = Listing(self.link, root.kind, [root])
        self.ctx.events.emit(
            "log", level="info", message=f"public {root.kind} {self.link}: {root.name}"
        )
        if not is_dir:
            return listing
        queue: deque[tuple[Entry, ApiResponse | None]] = deque([(root, first)])
        while queue:
            folder, response = queue.popleft()
            await self._list_folder(listing, folder, response, queue)
        return listing

    async def _list_folder(
        self,
        listing: Listing,
        folder: Entry,
        response: ApiResponse | None,
        queue: deque[tuple[Entry, ApiResponse | None]],
    ) -> None:
        offset = 0
        while True:
            if response is None:
                response = await self.api.resource(self.link, folder.path, offset=offset)
            if response.status != 200 or response.document is None:
                reason = f"listing: {response.error}"
                listing.failed.append((folder.path, reason))
                self.errors += 1
                self.ctx.events.warning(f"{item_url(self.link, folder.path)}: {reason}")
                return
            if offset == 0 and folder.path != "/":
                folder.ref = response.record
            items, total = _embedded(response.document)
            folder.total = total
            for raw in items:
                entry = self._entry(folder, raw, response.record)
                listing.entries.append(entry)
                if entry.kind == "folder":
                    queue.append((entry, None))
            offset += len(items)
            self.ctx.events.progress(
                "list",
                done=len(listing.entries),
                current=item_url(self.link, folder.path),
                message=f"{offset} of {total if total is not None else '?'} items",
            )
            if not items or total is None or offset >= total:
                return
            response = None

    def _entry(self, folder: Entry, raw: dict[str, Any], ref: dict[str, str]) -> Entry:
        name = str(raw.get("name") or "")
        path = str(raw.get("path") or "")
        if not path.startswith("/"):
            path = posixpath.join(folder.path, name)
        return Entry(
            path,
            "folder" if raw.get("type") == "dir" else "file",
            name or posixpath.basename(path),
            folder.path,
            new_id("ent"),
            _item(raw),
            ref,
        )

    # --- 2. download -----------------------------------------------------------------------

    async def _download(self, listing: Listing) -> ToolResult | None:
        previous = finished(self.ctx) if self.ctx.resume else None
        if previous == 0:
            self.ctx.events.emit("log", level="info", message="ydiskarc: finished before")
            return None
        if listing.start == "file" and self.opts.metadata_only:
            return None  # the API answer is the metadata; there is nothing to download
        if self.ctx.resume:
            self._drop_cut_files(listing)
        if listing.start == "file":
            root = listing.entries[0]
            args = self.tool.full_args(self.link, self.raw, _raw_name(root.name))
        else:
            if self.opts.parallel is not None and not self.tool.parallel_supported:
                self.ctx.events.warning(
                    f"ydiskarc {self.tool.version or '?'} has no --parallel: files are "
                    "downloaded one at a time"
                )
            args = self.tool.sync_args(
                self.link,
                self.raw,
                update=self.ctx.resume,
                nofiles=self.opts.metadata_only,
                parallel=self.opts.parallel,
            )
        return await self.tool.run(self.ctx, args, self.raw)

    def _drop_cut_files(self, listing: Listing) -> None:
        """Remove files of an interrupted ydiskarc run whose size is not the listed one.

        ydiskarc 1.1 writes a file under its final name while downloading, and ``--update``
        skips every file that exists, so a cut file would stay cut.
        """
        for entry in listing.files:
            path = self._raw_path(listing, entry)
            size = entry.item.get("size")
            if path.is_file() and isinstance(size, int) and path.stat().st_size != size:
                path.unlink()

    # --- 3. check --------------------------------------------------------------------------

    def _check(self, listing: Listing, result: ToolResult | None) -> dict[str, dict[str, Any]]:
        """Check and place every listed file; returns the result of each file by its path."""
        saved = _load_saved(self.package.tmp / SAVED_STATE)
        log = (self.package.tmp / SAVED_STATE).open("a", encoding="utf-8")
        try:
            done = sum(1 for e in listing.files if e.path in saved)
            total = len(listing.files)
            for entry in listing.files:
                if entry.path in saved:
                    continue
                outcome = self._check_file(listing, entry)
                saved[entry.path] = outcome
                log.write(json.dumps({"path": entry.path, **outcome}, ensure_ascii=False) + "\n")
                log.flush()
                done += 1
                self.ctx.events.progress(
                    "check",
                    done=done,
                    total=total,
                    current=item_url(self.link, entry.path),
                    message=outcome["state"],
                )
        finally:
            log.close()
        return saved

    def _raw_path(self, listing: Listing, entry: Entry) -> Path:
        """Where ydiskarc writes the file: its path inside the resource, or ``-f <name>``."""
        if listing.start == "file":
            return self.raw / _raw_name(entry.name)
        segments = [s.rstrip() for s in entry.path.split("/") if s.strip()]
        return self.raw.joinpath(*segments)

    def _check_file(self, listing: Listing, entry: Entry) -> dict[str, Any]:
        url = item_url(self.link, entry.path)
        if self.opts.metadata_only:
            return {"state": "metadata_only"}
        assert entry.local is not None
        raw = self._raw_path(listing, entry)
        target = self.package.data / entry.local
        source = raw if raw.is_file() and not raw.is_symlink() else None
        if source is None and target.is_file():
            source = target  # moved before an interruption
        if source is None:
            self.ctx.events.warning(f"{url}: ydiskarc did not save the file")
            return {"state": "not_downloaded"}
        size, digests = _digests(source)
        listed = entry.item.get("size")
        expected = {a: str(entry.item[a]).lower() for a in CHECKED if entry.item.get(a)}
        match: bool | None = None
        if self.opts.verify_checksums and expected:
            match = all(digests[a] == v for a, v in expected.items())
            if not match:
                self.ctx.events.warning(f"{url}: the file does not match the checksums of the API")
        if isinstance(listed, int) and size != listed:
            self.ctx.events.warning(
                f"{url}: saved {size} bytes, the API listed {listed}; "
                "the file may be cut or changed"
            )
        mime = entry.item.get("mime_type") or mimetypes.guess_type(entry.name)[0]
        policy = self.opts.payload_policy
        if policy == "auto":
            policy = "both" if size <= self.opts.payload_threshold else "files-only"
        recorder = self.ctx.recorder
        assert recorder is not None
        fields: list[tuple[str, Any]] = [
            ("payload-sha256", digests["sha256"]),
            ("payload-length", size),
            *[(f"yandex-{a}", v) for a, v in expected.items()],
            *([("yandex-size", listed)] if isinstance(listed, int) else []),
            ("downloaded-by", f"ydiskarc {self.tool.version or 'unknown'}"),
        ]
        if policy in ("both", "warc-only"):
            with source.open("rb") as payload:
                ids = recorder.write_resource(
                    url, str(mime or "application/octet-stream"), payload, length=size
                )
            record_id, warc_file = ids["resource"], ids["file"]
            recorder.write_metadata(url, fields, concurrent_to=record_id)
        else:
            fields.append(("payload-stored-at", f"data/{entry.local}"))
            record_id = recorder.write_metadata(url, fields)
            warc_file = recorder.files[-1].name
        local: str | None = None
        if policy in ("both", "files-only"):
            local = entry.local
            if source != target:
                target.parent.mkdir(parents=True, exist_ok=True)
                source.replace(target)
        elif source == raw:
            raw.unlink()
        return {
            "state": "saved",
            "local": local,
            "size": size,
            "mime": mime,
            "sha256": digests["sha256"],
            "md5": digests["md5"],
            "expected": expected,
            "checksum_match": match,
            "warc_file": warc_file,
            "record_id": record_id,
        }

    # --- output ----------------------------------------------------------------------------

    def _output(
        self, listing: Listing, saved: dict[str, dict[str, Any]], result: ToolResult | None
    ) -> RunOutput:
        for outcome in saved.values():
            if outcome.get("local"):
                self.package.register(str(outcome["local"]), "file", outcome.get("mime"))
        self._register_native()
        self._write_inventory(listing, saved)
        entities = self._entities(listing, saved)
        states = Counter(str(o["state"]) for o in saved.values())
        not_saved = [
            (e.path, "not_downloaded")
            for e in listing.files
            if saved[e.path]["state"] == "not_downloaded"
        ]
        skipped_rows = [*listing.failed, *not_saved]
        if skipped_rows:
            self._write_skipped(skipped_rows)
        mismatches = sum(1 for o in saved.values() if o.get("checksum_match") is False)
        files_saved = states["saved"]
        error = result.error() if result is not None else None
        if error is not None and not files_saved and not self.opts.metadata_only:
            raise error  # ydiskarc saved nothing: the capture failed
        skipped: list[dict[str, Any]] = []
        if not_saved:
            skipped.append({"reason": "not_downloaded", "count": len(not_saved)})
        if listing.failed:
            skipped.append({"reason": "failed:listing", "count": len(listing.failed)})
        complete = not skipped and error is None
        coverage: dict[str, Any] = {
            "complete": complete,
            "start": listing.start,
            "listed": {
                "folders": len(listing.folders),
                "files": len(listing.files),
                "bytes": sum(int(e.item.get("size") or 0) for e in listing.files),
            },
            "metadata_only": self.opts.metadata_only,
            "skipped": skipped,
        }
        if mismatches:
            coverage["checksum_mismatches"] = mismatches
        if result is not None:
            coverage["tool_exit_code"] = result.returncode
        saved_bytes = sum(int(o.get("size") or 0) for o in saved.values() if o["state"] == "saved")
        output = RunOutput(
            entities=entities,
            stats={
                "entities": dict(Counter(str(e["kind"]) for e in entities)),
                "folders": len(listing.folders),
                "files": files_saved,
                "listed_files": len(listing.files),
                "bytes": saved_bytes,
                "requests": self.api.requests,
                "errors": self.errors + len(not_saved),
            },
            coverage=coverage,
            status="complete" if complete else "partial",
        )
        problems = []
        if error is not None:
            problems.append(str(error))
        if not_saved:
            problems.append(f"ydiskarc did not save {len(not_saved)} of {len(listing.files)} files")
        if listing.failed:
            problems.append(f"{len(listing.failed)} folders could not be listed")
        if problems:
            output.message = "; ".join(problems) + f": see data/{SKIPPED_LOG}"
            if any((e.total or 0) > TOOL_LIST_LIMIT for e in listing.folders):
                output.message += (
                    f"; ydiskarc 1.1 downloads only the first {TOOL_LIST_LIMIT} items of a folder"
                )
        if mismatches:
            output.exit_code = int(ExitCode.INVALID)
            output.message = (
                f"{mismatches} files do not match the checksums of the API; they are saved, "
                "check the source"
            )
        return output

    def _register_native(self) -> None:
        for path in sorted(self.raw.rglob(METADATA_FILE)):
            rel = path.relative_to(self.package.data).as_posix()
            self.package.register(rel, "raw", "application/json")

    def _metadata_ref(self, listing: Listing, folder_path: str | None) -> str | None:
        """``data/raw/ydiskarc/<folder>/_metadata.json`` that describes a folder, if written."""
        if listing.start == "file":
            path = self.raw / METADATA_FILE
        else:
            segments = [s.rstrip() for s in (folder_path or "/").split("/") if s.strip()]
            path = self.raw.joinpath(*segments, METADATA_FILE)
        if not path.is_file():
            return None
        return "data/" + path.relative_to(self.package.data).as_posix()

    def _write_inventory(self, listing: Listing, saved: dict[str, dict[str, Any]]) -> None:
        path = self.package.path(INVENTORY)
        with path.open("w", encoding="utf-8") as fh:
            for entry in listing.entries:
                row: dict[str, Any] = {
                    "path": entry.path,
                    "type": "dir" if entry.kind == "folder" else "file",
                    "name": entry.name,
                }
                for key in ("size", "created", "modified", "md5", "sha256", "mime_type"):
                    row[key] = entry.item.get(key)
                row["resource_id"] = entry.item.get("resource_id")
                if entry.kind == "file":
                    outcome = saved.get(entry.path, {})
                    local = outcome.get("local")
                    row.update(
                        {
                            "local": f"data/{local}" if local else None,
                            "computed_size": outcome.get("size"),
                            "computed_md5": outcome.get("md5"),
                            "computed_sha256": outcome.get("sha256"),
                            "checksum_match": outcome.get("checksum_match"),
                            "state": outcome.get("state"),
                        }
                    )
                else:
                    row["items_total"] = entry.total
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.package.register(INVENTORY, "raw", "application/jsonl")

    def _write_skipped(self, rows: list[tuple[str, str]]) -> None:
        with self.package.path(SKIPPED_LOG).open("w", encoding="utf-8", newline="") as fh:
            fh.write("\t".join(SKIPPED_LOG_HEADER) + "\n")
            for path, reason in rows:
                cells = (path, item_url(self.link, path), reason)
                fh.write("\t".join(c.replace("\t", " ").replace("\n", " ") for c in cells) + "\n")
        self.package.register(SKIPPED_LOG, "log", "text/tab-separated-values")

    # --- entities --------------------------------------------------------------------------

    def _native_id(self, entry: Entry) -> str:
        """``<link>#resource_id=<id>`` when the API gives one (stable on renames), else the
        address of the item."""
        resource_id = entry.item.get("resource_id")
        if resource_id:
            return f"{self.link}#resource_id={resource_id}"
        return item_url(self.link, entry.path)

    def _raw_ref(self, ref: dict[str, str]) -> dict[str, str]:
        return {
            "capture_id": self.ctx.capture_id,
            "artifact": f"data/api/{ref.get('file', '')}",
            "locator": ref.get("response", ""),
        }

    def _entities(self, listing: Listing, saved: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        ids = {e.path: e.entity_id for e in listing.entries}
        result = []
        for entry in listing.entries:
            native = self._native_id(entry)
            extra: dict[str, Any] = {"path": entry.path}
            for key in ("resource_id", "modified", "public_url", "revision"):
                if entry.item.get(key) is not None:
                    extra[key] = entry.item[key]
            meta_folder = entry.path if entry.kind == "folder" else entry.parent
            metadata = self._metadata_ref(listing, meta_folder)
            if metadata:
                extra["ydiskarc_metadata"] = metadata
            file_info = None
            ref = entry.ref
            if entry.kind == "folder":
                extra["items_total"] = entry.total
                content_hash = hashlib.sha256(
                    f"{native} {entry.item.get('modified') or ''}".encode()
                ).hexdigest()
            else:
                outcome = saved.get(entry.path, {"state": "not_downloaded"})
                for key in ("size", "md5", "sha256", "mime_type", "media_type"):
                    if entry.item.get(key) is not None:
                        extra[f"api_{key}" if key in ("size", "md5", "sha256") else key] = (
                            entry.item[key]
                        )
                extra["state"] = outcome["state"]
                sha256 = outcome.get("sha256")
                if outcome["state"] == "saved":
                    ref = {"file": outcome["warc_file"], "response": outcome["record_id"]}
                    if outcome.get("local"):
                        file_info = {
                            "path": f"data/{outcome['local']}",
                            "size": outcome["size"],
                            "mime": outcome.get("mime"),
                            "sha256": sha256,
                            "source_checksums": outcome.get("expected") or {},
                            "checksum_match": outcome.get("checksum_match"),
                        }
                if not sha256:
                    sha256 = (
                        entry.item.get("sha256")
                        or hashlib.sha256(
                            f"{native} {entry.item.get('modified') or ''}".encode()
                        ).hexdigest()
                    )
                content_hash = str(sha256)
            result.append(
                {
                    "id": entry.entity_id,
                    "project_id": self.ctx.project_id,
                    "kind": entry.kind,
                    "platform": PLATFORM,
                    "native_id": native,
                    "url": item_url(self.link, entry.path),
                    "parent_id": ids.get(entry.parent) if entry.parent else None,
                    "author": None,
                    "created_at": entry.item.get("created"),
                    "edited_at": entry.item.get("modified"),
                    "title": entry.name,
                    "file": file_info,
                    "extra": extra,
                    "raw_ref": self._raw_ref(ref),
                    "first_seen_capture_id": self.ctx.capture_id,
                    "last_seen_capture_id": self.ctx.capture_id,
                    "deleted_detected_at": None,
                    "content_hash": f"sha256:{content_hash}",
                }
            )
        return result


def _raw_name(name: str) -> str:
    """The ``-f`` name of a single file: safe on every platform."""
    return safe_filename(name)


def _assign_local(listing: Listing) -> None:
    """``files/<path inside the resource>`` with safe names (FR-STO-12), unique in the listing.

    Assigned once after the listing, so a resumed capture finds files it moved before.
    """
    taken: set[str] = set()
    for entry in listing.files:
        if listing.start == "file":
            segments = [safe_filename(entry.name)]
        else:
            segments = [safe_filename(s) for s in entry.path.split("/") if s.strip()]
        local = "files/" + "/".join(segments or ["download"])
        stem, dot, ext = local.rpartition(".")
        if not dot or "/" in ext:
            stem, ext = local, ""
        counter = 1
        while local in taken:
            local = f"{stem}-{counter}.{ext}" if ext else f"{stem}-{counter}"
            counter += 1
        taken.add(local)
        entry.local = local


def _load_saved(path: Path) -> dict[str, dict[str, Any]]:
    saved: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return saved
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a line cut by the interruption
        if isinstance(row, dict) and isinstance(row.get("path"), str):
            saved[row.pop("path")] = row
    return saved


def _digests(path: Path) -> tuple[int, dict[str, str]]:
    sha256 = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False)
    size = 0
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            size += len(chunk)
            sha256.update(chunk)
            md5.update(chunk)
    return size, {"sha256": sha256.hexdigest(), "md5": md5.hexdigest()}


__all__ = ["CloudYandexDiskPublic", "CloudYandexDiskPublicOptions", "Entry", "Listing"]
