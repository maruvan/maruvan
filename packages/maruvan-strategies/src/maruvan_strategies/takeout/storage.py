"""Strategy ``import.google.takeout``: an export of a Google account (catalog 1.14).

The export is read from ``target.path`` (format 1.1): one archive, the parts of a multi-part
export, or an unpacked folder. Every file is copied to ``files/<service folder>/…`` with its
sha256; the archives themselves are described in the manifest with their sizes and sha256,
so the package proves what it was made from. Google Photos metadata (time taken, place,
people, description) from the JSON next to each photo or video becomes part of the media
entity. Nothing is sent over the network. State lives in ``.tmp/takeout.sqlite``: an
interrupted import continues and does not copy saved files again.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import mimetypes
import posixpath
import shutil
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from maruvan_core.context import JobContext
from maruvan_core.errors import UsageError
from maruvan_core.ids import new_id
from maruvan_core.package import PackageWriter, sha256_file
from maruvan_core.plugin_api import (
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
)

from ..file_http import safe_filename
from ..formats import TAKEOUT_FORMATS, extra_schema
from ..saved_files import Owner
from .archive import ExportReader, Member, find_parts, known_size
from .services import (
    MEDIA_KINDS,
    SERVICES,
    PhotoMeta,
    is_sidecar_name,
    parse_json,
    parse_photo_meta,
    service_of,
    split_path,
)

SPACE_MARGIN = 1_000_000_000
"""Free space kept on the disk besides the export itself (FR-JOB-09)."""
MAX_SIDECAR_BYTES = 1_000_000
CHUNK = 1 << 20
SKIPPED_LOG_HEADER = ("part", "path", "reason")
FILES = "raw/takeout/files.jsonl"
"""What the package keeps nowhere else: the archive each file came from, and its path there,
which a safe name in ``files/`` may differ from."""


class ImportGoogleTakeoutOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    services: list[str] = Field(
        default_factory=list,
        description=(
            "Services to import, such as photos, drive, mail, youtube, blogger, calendar, "
            "contacts, keep, chrome, maps; empty imports all. Unknown folders are named by a "
            "slug of their name."
        ),
    )
    exclude: list[str] = Field(
        default_factory=list,
        description=(
            "Glob patterns (fnmatch) for paths inside Takeout/, such as 'Google Photos/Trash/*': "
            "matching files are skipped."
        ),
    )
    hash_archives: bool = Field(
        default=True,
        description=(
            "Compute the sha256 of each archive for the manifest. Large exports take one "
            "more read of every archive."
        ),
    )
    photos_metadata: bool = Field(
        default=True,
        description="Read the JSON of Google Photos into the media entities.",
    )


class TakeoutState:
    """Durable state of an import: copied files, folders, Photos metadata."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS files (key TEXT PRIMARY KEY, part TEXT, path TEXT,"
        " service TEXT, folder TEXT, local TEXT UNIQUE, size INTEGER, sha256 TEXT, mime TEXT,"
        " parent_entity TEXT, entity_id TEXT, state TEXT, reason TEXT, seq INTEGER)",
        "CREATE TABLE IF NOT EXISTS folders (path TEXT PRIMARY KEY, entity_id TEXT,"
        " parent_entity TEXT, service TEXT, title TEXT, seq INTEGER)",
        "CREATE TABLE IF NOT EXISTS sidecars (folder TEXT, title TEXT, meta TEXT,"
        " path TEXT, PRIMARY KEY (folder, title))",
    )

    def __init__(
        self, path: Path, folder_id: Callable[[str], str] = lambda _native_id: new_id("ent")
    ) -> None:
        self.folder_id = folder_id
        """Gives the id of a new folder entity by its ``native_id``."""
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        for statement in self.SCHEMA:
            self.db.execute(statement)
        self._seq = int(
            self.db.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM (SELECT seq FROM files UNION ALL"
                " SELECT seq FROM folders)"
            ).fetchone()[0]
        )

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def close(self) -> None:
        self.db.close()

    def meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    def status(self, key: str) -> tuple[str, str | None] | None:
        """``(state, local)`` of a member seen before: done, skipped or pending."""
        row = self.db.execute("SELECT state, local FROM files WHERE key = ?", (key,)).fetchone()
        return None if row is None else (str(row[0]), row[1])

    def local_taken(self, local: str, key: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM files WHERE local = ? AND key != ?", (local, key)
        ).fetchone()
        return row is not None

    def folder(self, path: str) -> str | None:
        row = self.db.execute("SELECT entity_id FROM folders WHERE path = ?", (path,)).fetchone()
        return None if row is None else str(row[0])

    def add_folder(self, path: str, service: str) -> str:
        """The folder entity of ``path``, made with its parents when it is new."""
        known = self.folder(path)
        if known is not None:
            return known
        parent = self.add_folder(posixpath.dirname(path), service) if path else None
        title = posixpath.basename(path) or "Google Takeout"
        service = service if path else ""
        entity_id = self.folder_id(native_folder_id(path))
        self.db.execute(
            "INSERT INTO folders (path, entity_id, parent_entity, service, title, seq)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (path, entity_id, parent, service, title, self.next_seq()),
        )
        return entity_id

    def add_file(self, row: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO files (key, part, path, service, folder, local, size, sha256,"
            " mime, parent_entity, entity_id, state, reason, seq) VALUES (:key, :part, :path,"
            " :service, :folder, :local, :size, :sha256, :mime, :parent_entity, :entity_id,"
            " :state, :reason, :seq)",
            {**row, "seq": self.next_seq()},
        )

    def add_sidecar(self, path: str, meta: PhotoMeta | None) -> None:
        if meta is None:
            return  # a JSON file of something else
        self.db.execute(
            "INSERT OR REPLACE INTO sidecars (folder, title, meta, path) VALUES (?, ?, ?, ?)",
            (
                posixpath.dirname(path),
                meta.title,
                json.dumps(meta.__dict__, ensure_ascii=False),
                path,
            ),
        )

    def sidecar(self, folder: str, title: str) -> tuple[dict[str, Any], str] | None:
        row = self.db.execute(
            "SELECT meta, path FROM sidecars WHERE folder = ? AND title = ?", (folder, title)
        ).fetchone()
        return None if row is None else (json.loads(row[0]), str(row[1]))

    def files(self, state: str) -> list[sqlite3.Row]:
        self.db.row_factory = sqlite3.Row
        try:
            return list(
                self.db.execute("SELECT * FROM files WHERE state = ? ORDER BY seq", (state,))
            )
        finally:
            self.db.row_factory = None

    def folders(self) -> list[sqlite3.Row]:
        self.db.row_factory = sqlite3.Row
        try:
            return list(self.db.execute("SELECT * FROM folders ORDER BY seq"))
        finally:
            self.db.row_factory = None

    def reasons(self) -> Counter[str]:
        rows = self.db.execute(
            "SELECT reason, COUNT(*) FROM files WHERE state = 'skipped' GROUP BY reason"
        )
        return Counter({str(reason): count for reason, count in rows})


class ImportGoogleTakeout:
    id: ClassVar[str] = "import.google.takeout"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Импорт Google Takeout",
        "en": "Google Takeout import",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Импорт экспорта аккаунта Google из архивов или распакованной папки: файлы по "
            "службам с контрольными суммами, метаданные Google Фото, sha256 исходных архивов"
        ),
        "en": (
            "Import a Google account export from archives or an unpacked folder: files by "
            "service with checksums, Google Photos metadata, sha256 of the source archives"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Файлы всех служб Google с контрольными суммами, метаданные Google Фото",
            "Работает без сети и без доступа к аккаунту",
        ),
        "en": (
            "Files of every Google service with checksums, the metadata of Google Photos",
            "Works without the network and without access to the account",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Экспорт нужно сначала заказать и скачать на takeout.google.com",),
        "en": ("The export has to be ordered and downloaded at takeout.google.com first",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"export.google_takeout"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset()
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file", "folder", "media"}),
        platform="google_takeout",
        extra_schema=extra_schema("import.google.takeout"),
        formats=TAKEOUT_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = ImportGoogleTakeoutOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if not candidate.resource_type.startswith("export.google_takeout"):
            return Assessment(applicable=False)
        return Assessment(
            applicable=True, rating=Rating(completeness=0.95, speed=1, reliability=0.9)
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = ImportGoogleTakeoutOptions.model_validate(options.model_dump())
        parts = find_parts(_source(candidate))
        size = known_size(parts)
        services: Counter[str] = Counter()
        for part in parts:
            if part.is_dir() or part.name.lower().endswith(".zip"):
                for member in ExportReader(part).members():
                    folder, _ = split_path(member.path)
                    services[service_of(folder) if folder else "root"] += 1
        warnings = []
        if size is None:
            warnings.append("TGZ archives are read in full to learn their size")
        if opts.services:
            unknown = sorted(set(opts.services) - set(SERVICES) - set(services))
            if unknown:
                warnings.append(f"services not in this export: {', '.join(unknown)}")
        return {
            "parts": [p.name for p in parts],
            "services": dict(sorted(services.items())),
            "estimate": {"files": sum(services.values()) or None, "bytes": size, "requests": 0},
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = ImportGoogleTakeoutOptions.model_validate(options.model_dump())
        package = ctx.require_package()
        state = TakeoutState(package.tmp / "takeout.sqlite")
        try:
            return TakeoutImport(ctx, opts, _source(candidate), state, package).run()
        finally:
            state.close()


def _source(candidate: ResourceCandidate) -> Path:
    path = candidate.attributes.get("path")
    if not path:
        raise UsageError(
            'import.google.takeout reads a local export: set target.path (maruvan: "1.1") '
            "to the archive, a part of it or the unpacked folder"
        )
    return Path(str(path))


class TakeoutImport:
    def __init__(
        self,
        ctx: JobContext,
        opts: ImportGoogleTakeoutOptions,
        source: Path,
        state: TakeoutState,
        package: PackageWriter,
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        self.source = source
        self.state = state
        self.package = package
        self.copied = 0
        self.bytes = 0

    def run(self) -> RunOutput:
        try:
            parts = find_parts(self.source)
        except ValueError as exc:
            raise UsageError(str(exc)) from None
        self._check_space(parts)
        sources = self._describe_parts(parts)
        self.state.add_folder("", "")
        unsafe: list[tuple[str, str]] = []
        for part in parts:
            reader = ExportReader(part)
            self.ctx.events.emit("log", level="info", message=f"Takeout: reading {reader.name}")
            for member, stream in reader.iterate():
                self._import(member, stream)
            unsafe += [(reader.name, name) for name in reader.unsafe]
        for part_name, name in unsafe:
            self.ctx.events.warning(f"{part_name}: skipped {name!r}: it would leave the export")
        entities = list(iter_entities(self.ctx, self.state))
        self._write_rows()
        written = self._write_log(unsafe)
        if written:
            self.package.register(written, "log", "text/tab-separated-values")
        return self._output(entities, sources, len(unsafe))

    def _check_space(self, parts: list[Path]) -> None:
        size = known_size(parts)
        if size is None:
            return
        free = shutil.disk_usage(self.package.data).free
        if size + SPACE_MARGIN > free:
            raise UsageError(
                f"the export unpacks to {size} bytes, but only {free} are free where the "
                "package is written; free some space or move the storage (FR-JOB-09)"
            )

    def _describe_parts(self, parts: list[Path]) -> list[dict[str, Any]]:
        """Name, size and sha256 of each archive, computed once per capture."""
        saved = self.state.meta("parts")
        if saved is not None:
            described: list[dict[str, Any]] = json.loads(saved)
            return described
        described = []
        for part in parts:
            if part.is_dir():
                described.append({"name": part.name, "kind": "folder"})
                continue
            entry: dict[str, Any] = {"name": part.name, "bytes": part.stat().st_size}
            if self.opts.hash_archives:
                self.ctx.events.progress("hash", current=part.name, message="sha256 of the archive")
                entry["sha256"] = sha256_file(part)
            described.append(entry)
        self.state.set_meta("parts", json.dumps(described))
        return described

    def _import(self, member: Member, stream: IO[bytes]) -> None:
        key = f"{member.part}\x00{member.path}"
        seen = self.state.status(key)
        if seen is not None and seen[0] in ("done", "skipped"):
            return  # handled before an interruption
        folder_name, inner = split_path(member.path)
        service = service_of(folder_name) if folder_name else "root"
        rel = f"{folder_name}/{inner}" if folder_name else inner
        reason = self._reason(service, rel)
        row: dict[str, Any] = {
            "key": key,
            "part": member.part,
            "path": rel,
            "service": service,
            "folder": posixpath.dirname(rel),
            "local": None,
            "size": member.size,
            "sha256": None,
            "mime": None,
            "parent_entity": None,
            "entity_id": new_id("ent"),
            "state": "skipped" if reason else "done",
            "reason": reason,
        }
        if reason:
            self.state.add_file(row)
            return
        # the path is reserved before copying: a copy cut by an interruption is
        # overwritten on resume instead of leaving a stray file in the package
        local = seen[1] if seen is not None and seen[1] else self._local_path(rel, key)
        self.state.add_file({**row, "local": local, "state": "pending"})
        target = self.package.path(local)
        digest, size = _copy(stream, target)
        if size != member.size:
            target.unlink(missing_ok=True)
            raise UsageError(
                f"{member.part}: {member.path} has {size} bytes, the archive says {member.size}; "
                "the archive may be damaged"
            )
        mime = mimetypes.guess_type(target.name)[0]
        self.package.register(local, "file", mime, sha256=digest)
        row.update(
            local=local,
            size=size,
            sha256=digest,
            mime=mime,
            parent_entity=self.state.add_folder(posixpath.dirname(rel), service),
        )
        if service == "photos" and self.opts.photos_metadata and is_sidecar_name(target.name):
            self.state.add_sidecar(rel, read_sidecar(target))
        self.state.add_file(row)
        self.copied += 1
        self.bytes += size
        if self.copied % 100 == 0:
            self.ctx.events.progress(
                "import", done=self.copied, bytes_=self.bytes, current=member.path
            )

    def _reason(self, service: str, rel: str) -> str | None:
        if self.opts.services and service != "root" and service not in self.opts.services:
            return "service"
        if any(fnmatch.fnmatchcase(rel, pattern) for pattern in self.opts.exclude):
            return "exclude"
        return None

    def _local_path(self, rel: str, key: str) -> str:
        """``files/<path inside Takeout>`` with safe names (FR-STO-12), unique."""
        segments = [safe_filename(s) for s in rel.split("/") if s] or ["download"]
        local = "files/" + "/".join(segments)
        stem, dot, ext = local.rpartition(".")
        if not dot or "/" in ext:
            stem, ext = local, ""
        counter = 1
        while self.state.local_taken(local, key) or (self.package.data / local).exists():
            local = f"{stem}-{counter}.{ext}" if ext else f"{stem}-{counter}"
            counter += 1
        return local

    def _write_rows(self) -> None:
        """``raw/takeout/files.jsonl``: with ``files/``, all that the entities are made from."""
        with self.package.path(FILES).open("w", encoding="utf-8") as fh:
            for row in self.state.files("done"):
                line = {
                    "part": row["part"],
                    "path": row["path"],
                    "file": f"data/{row['local']}",
                    "size": row["size"],
                    "sha256": row["sha256"],
                }
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        self.package.register(FILES, "raw", "application/jsonl")

    def _write_log(self, unsafe: list[tuple[str, str]]) -> str | None:
        skipped = [
            (row["part"], row["path"], f"skipped:{row['reason']}")
            for row in self.state.files("skipped")
        ] + [(part, name, "skipped:unsafe_path") for part, name in unsafe]
        if not skipped:
            return None
        relpath = "logs/skipped.tsv"
        with self.package.path(relpath).open("w", encoding="utf-8", newline="") as fh:
            fh.write("\t".join(SKIPPED_LOG_HEADER) + "\n")
            for cells in skipped:
                fh.write("\t".join(c.replace("\t", " ").replace("\n", " ") for c in cells) + "\n")
        return relpath

    def _output(
        self, entities: list[dict[str, Any]], sources: list[dict[str, Any]], unsafe: int
    ) -> RunOutput:
        done = self.state.files("done")
        services: dict[str, dict[str, int]] = {}
        for row in done:
            entry = services.setdefault(row["service"], {"files": 0, "bytes": 0})
            entry["files"] += 1
            entry["bytes"] += int(row["size"] or 0)
        skipped: list[dict[str, Any]] = [
            {"reason": reason, "count": count}
            for reason, count in sorted(self.state.reasons().items())
        ]
        if unsafe:
            skipped.append({"reason": "unsafe_path", "count": unsafe})
        with_meta = sum(1 for e in entities if e["kind"] == "media" and "sidecar" in e["extra"])
        coverage: dict[str, Any] = {
            "complete": not unsafe,
            "source": {"parts": sources},
            "services": dict(sorted(services.items())),
            "photos_with_metadata": with_meta,
            "skipped": skipped,
        }
        output = RunOutput(
            entities=entities,
            stats={
                "entities": dict(Counter(str(e["kind"]) for e in entities)),
                "files": len(done),
                "bytes": sum(int(row["size"] or 0) for row in done),
                "errors": unsafe,
            },
            coverage=coverage,
        )
        if unsafe:
            output.message = (
                f"{unsafe} archive entries were skipped: their paths would leave the export; "
                "see logs/skipped.tsv"
            )
        return output


def native_folder_id(path: str) -> str:
    """``native_id`` of a folder of the export."""
    return f"takeout:{path}/" if path else "takeout:/"


def read_sidecar(file: Path) -> PhotoMeta | None:
    """The metadata of Google Photos in a JSON file, for the media next to it."""
    if file.stat().st_size > MAX_SIDECAR_BYTES:
        return None
    return parse_photo_meta(parse_json(file.read_bytes()))


def sidecar_titles(name: str) -> Iterator[str]:
    """What the JSON of a media file may have as its title: the name of the file, or that of
    the original of an ``-edited`` copy."""
    yield name
    stem, _, ext = name.rpartition(".")
    for suffix in ("-edited", "-изменено"):
        if stem.endswith(suffix):
            yield f"{stem[: -len(suffix)]}.{ext}"


def _photo_meta(state: TakeoutState, row: sqlite3.Row) -> tuple[dict[str, Any], str] | None:
    """The sidecar of a media file."""
    titles = sidecar_titles(posixpath.basename(row["path"]))
    found = (state.sidecar(row["folder"], title) for title in titles)
    return next((sidecar for sidecar in found if sidecar is not None), None)


def iter_entities(owner: Owner, state: TakeoutState) -> Iterator[dict[str, Any]]:
    """The folders, then the files. A file that nothing refers to has the id of its row."""
    for folder in state.folders():
        path = folder["path"]
        yield _entity(
            owner,
            entity_id=folder["entity_id"],
            kind="folder",
            native_id=native_folder_id(path),
            parent=folder["parent_entity"],
            title=folder["title"],
            extra={"service": folder["service"] or None, "path": path},
            content=f"takeout:{path}".encode(),
        )
    for row in state.files("done"):
        name = posixpath.basename(row["path"])
        mime = row["mime"] or ""
        media = row["service"] == "photos" and mime.startswith(MEDIA_KINDS)
        if row["service"] == "photos" and is_sidecar_name(name):
            continue  # its data is in the media entity; the file stays in files/
        extra: dict[str, Any] = {"service": row["service"], "path": row["path"]}
        found = _photo_meta(state, row) if media else None
        created_at = text = url = None
        if found is not None:
            meta, sidecar = found
            created_at = meta.get("taken_at") or meta.get("created_at")
            text = meta.get("description")
            url = meta.get("url")
            extra["sidecar"] = sidecar
            for key in ("geo", "people", "views"):
                if meta.get(key):
                    extra[key] = meta[key]
        yield _entity(
            owner,
            entity_id=row["entity_id"],
            kind="media" if media else "file",
            native_id=url or f"takeout:{row['path']}",
            parent=row["parent_entity"],
            title=name,
            extra=extra,
            file={
                "path": f"data/{row['local']}",
                "size": row["size"],
                "mime": row["mime"],
                "sha256": row["sha256"],
                "source_checksums": {},
                "checksum_match": None,
            },
            created_at=created_at,
            text=text,
            url=url,
            locator=f"{row['part']}:{row['path']}",
            artifact=f"data/{row['local']}",
            sha256=row["sha256"],
        )


def _entity(
    owner: Owner,
    *,
    entity_id: str,
    kind: str,
    native_id: str,
    parent: str | None,
    title: str,
    extra: dict[str, Any],
    file: dict[str, Any] | None = None,
    created_at: str | None = None,
    text: str | None = None,
    url: str | None = None,
    locator: str = "",
    artifact: str = "",
    sha256: str | None = None,
    content: bytes = b"",
) -> dict[str, Any]:
    entity: dict[str, Any] = {
        "id": entity_id,
        "project_id": owner.project_id,
        "kind": kind,
        "platform": "google_takeout",
        "native_id": native_id,
        "url": url,
        "parent_id": parent,
        "author": None,
        "created_at": created_at,
        "title": title,
        "file": file,
        "extra": {k: v for k, v in extra.items() if v is not None},
        "raw_ref": {
            "capture_id": owner.capture_id,
            "artifact": artifact or "data/files",
            "locator": locator or native_id,
        },
        "first_seen_capture_id": owner.capture_id,
        "last_seen_capture_id": owner.capture_id,
        "deleted_detected_at": None,
        "content_hash": f"sha256:{sha256 or hashlib.sha256(content).hexdigest()}",
    }
    if text is not None:
        entity["text"] = text
    return entity


def _copy(stream: IO[bytes], target: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with target.open("wb") as out:
        while chunk := stream.read(CHUNK):
            digest.update(chunk)
            size += len(chunk)
            out.write(chunk)
    return digest.hexdigest(), size


__all__ = [
    "FILES",
    "ImportGoogleTakeout",
    "ImportGoogleTakeoutOptions",
    "TakeoutState",
    "iter_entities",
    "native_folder_id",
    "read_sidecar",
    "sidecar_titles",
]
