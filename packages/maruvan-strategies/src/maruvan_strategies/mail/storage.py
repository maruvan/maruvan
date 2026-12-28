"""Strategy ``import.mail``: mail from mbox, EML, EMLX, Maildir and PST files (catalog 1.15).

The source is ``target.path`` (format 1.1, ADR-0020): one file or a folder with mail, such as
a Thunderbird profile, a Maildir, an Apple Mail folder or a Pipermail archive. Every message
is saved as it was, one EML file per message under ``mail/<folder>/``; mbox and PST files are
also kept whole in ``source/``, so the package proves what it was made from. Each message
becomes a ``message`` entity: sender, recipients, subject, date, text, thread and the list of
attachments. Nothing is sent over the network. State lives in ``.tmp/mail.sqlite``: an
interrupted import continues where it stopped, in the middle of an mbox too.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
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
from maruvan_core.tools import ToolMissing

from ..file_http import safe_filename
from ..formats import MAIL_FORMATS, extra_schema
from ..saved_files import Owner
from .message import (
    MAX_PARSE_BYTES,
    Attachment,
    ParsedMessage,
    iso_date,
    parse_message,
    summary,
)
from .readpst import INSTALL_HINT, ReadPst, converted_messages
from .sources import MboxReader, Scan, Source, emlx_span, folder_name, open_source, scan

SPACE_MARGIN = 1_000_000_000
"""Free space kept on the disk besides the mail itself (FR-JOB-09)."""
CHUNK = 1 << 20
SKIPPED_LOG_HEADER = ("path", "reason")
FOLDERS = "raw/mail/folders.jsonl"
MESSAGES = "raw/mail/messages.jsonl"
"""What the package keeps nowhere else: names that were made safe, the place of a message in
its source, the flags of Maildir and the ``From`` lines of mbox."""
PRIVACY_WARNING = "Письма содержат персональные данные третьих лиц: храните пакет как личный архив"
PRIVACY_WARNING_EN = (
    "the messages hold personal data of other people: keep the package as a private archive"
)
ERROR_REASONS = frozenset({"unreadable", "readpst_missing", "readpst_failed", "missing"})


class ImportMailOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folders: list[str] = Field(
        default_factory=list,
        description=(
            "Mail folders to import, as glob patterns (fnmatch) such as 'Inbox' or 'Archive/*'; "
            "a pattern takes the subfolders too. Empty imports all."
        ),
    )
    exclude: list[str] = Field(
        default_factory=list,
        description=(
            "Glob patterns (fnmatch) for file paths inside the source folder, such as "
            "'Trash*' or '*/Junk': matching files are skipped."
        ),
    )
    keep_source: bool = Field(
        default=True,
        description=(
            "Keep mbox and PST files whole in source/ besides the EML of each message. Off "
            "halves the size of the package; the sha256 of the files stays in the manifest."
        ),
    )
    extract_attachments: bool = Field(
        default=False,
        description=(
            "Save attachments as separate files next to each message, with file entities. "
            "They stay inside the EML in any case."
        ),
    )


class MailState:
    """Durable state of an import: sources, folders and messages."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS sources (rel TEXT PRIMARY KEY, kind TEXT, bytes INTEGER,"
        " sha256 TEXT, copy TEXT, compressed INTEGER, offset INTEGER DEFAULT 0,"
        " count INTEGER DEFAULT 0, done INTEGER DEFAULT 0, error TEXT)",
        "CREATE TABLE IF NOT EXISTS folders (path TEXT PRIMARY KEY, entity_id TEXT,"
        " parent_entity TEXT, title TEXT, local_dir TEXT UNIQUE, count INTEGER DEFAULT 0,"
        " seq INTEGER)",
        "CREATE TABLE IF NOT EXISTS messages (key TEXT PRIMARY KEY, seq INTEGER, source TEXT,"
        " folder TEXT, local TEXT UNIQUE, state TEXT, size INTEGER, sha256 TEXT,"
        " message_id TEXT, in_reply_to TEXT, refs TEXT, entity_id TEXT, data TEXT)",
        "CREATE INDEX IF NOT EXISTS messages_by_id ON messages (message_id)",
        "CREATE TABLE IF NOT EXISTS skipped (rel TEXT PRIMARY KEY, reason TEXT)",
    )

    def __init__(self, path: Path) -> None:
        self.path = path
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        # a state lost with the last transactions is safe: the counters live in the same
        # database, so the messages are reserved and written again at the same paths
        self.db.execute("PRAGMA synchronous=NORMAL")
        for statement in self.SCHEMA:
            self.db.execute(statement)
        self._seq = int(
            self.db.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM (SELECT seq FROM messages UNION ALL"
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

    def source(self, source: Source) -> sqlite3.Row:
        self.db.execute(
            "INSERT OR IGNORE INTO sources (rel, kind, bytes, compressed) VALUES (?, ?, ?, ?)",
            (source.rel, source.kind, source.path.stat().st_size, int(source.compressed)),
        )
        return self._row("SELECT * FROM sources WHERE rel = ?", (source.rel,))

    def update_source(self, rel: str, **values: Any) -> None:
        columns = ", ".join(f"{name} = :{name}" for name in values)
        self.db.execute(f"UPDATE sources SET {columns} WHERE rel = :rel", {**values, "rel": rel})

    def sources(self) -> list[sqlite3.Row]:
        return self._rows("SELECT * FROM sources ORDER BY rel", ())

    def folder(self, path: str) -> sqlite3.Row | None:
        rows = self._rows("SELECT * FROM folders WHERE path = ?", (path,))
        return rows[0] if rows else None

    def add_folder(
        self,
        path: str,
        parent: str | None,
        title: str,
        local_dir: str,
        entity_id: str | None = None,
    ) -> str:
        entity_id = entity_id or new_id("ent")
        self.db.execute(
            "INSERT INTO folders (path, entity_id, parent_entity, title, local_dir, seq)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (path, entity_id, parent, title, local_dir, self.next_seq()),
        )
        return entity_id

    def local_dir_taken(self, local_dir: str) -> bool:
        found = self.db.execute("SELECT 1 FROM folders WHERE local_dir = ?", (local_dir,))
        return found.fetchone() is not None

    def bump_folder(self, path: str) -> int:
        self.db.execute("UPDATE folders SET count = count + 1 WHERE path = ?", (path,))
        return int(
            self.db.execute("SELECT count FROM folders WHERE path = ?", (path,)).fetchone()[0]
        )

    def message(self, key: str) -> tuple[str, str | None] | None:
        """``(state, local)`` of a message seen before: done or pending."""
        row = self.db.execute("SELECT state, local FROM messages WHERE key = ?", (key,)).fetchone()
        return None if row is None else (str(row[0]), row[1])

    def reserve(
        self, key: str, source: str, folder: str, local: str, entity_id: str | None = None
    ) -> None:
        self.db.execute(
            "INSERT INTO messages (key, seq, source, folder, local, state, entity_id)"
            " VALUES (?, ?, ?, ?, ?, 'pending', ?)",
            (key, self.next_seq(), source, folder, local, entity_id or new_id("ent")),
        )

    def finish(self, key: str, **values: Any) -> None:
        self.db.execute(
            "UPDATE messages SET state = 'done', size = :size, sha256 = :sha256,"
            " message_id = :message_id, in_reply_to = :in_reply_to, refs = :refs,"
            " data = :data WHERE key = :key",
            {**values, "key": key},
        )

    def entity_id(self, key: str) -> str:
        row = self.db.execute("SELECT entity_id FROM messages WHERE key = ?", (key,)).fetchone()
        return str(row[0])

    def skip(self, rel: str, reason: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO skipped (rel, reason) VALUES (?, ?)", (rel, reason))

    def skipped(self) -> list[tuple[str, str]]:
        rows = self.db.execute("SELECT rel, reason FROM skipped ORDER BY rel")
        return [(str(rel), str(reason)) for rel, reason in rows]

    def folder_rows(self) -> Iterator[dict[str, Any]]:
        for path, title, local in self.db.execute(
            "SELECT path, title, local_dir FROM folders ORDER BY seq"
        ):
            yield {"path": path, "title": title, "directory": f"data/{local}"}

    def message_rows(self) -> Iterator[dict[str, Any]]:
        for local, size, sha256, data in self.db.execute(
            "SELECT local, size, sha256, data FROM messages WHERE state = 'done' ORDER BY seq"
        ):
            extra = json.loads(data)["extra"]
            yield {
                "source": extra["source"],
                "folder": extra["folder"],
                "file": f"data/{local}",
                "size": size,
                "sha256": sha256,
                "flags": extra.get("flags") or [],
                "mbox_from": extra.get("mbox_from"),
            }

    def scalar(self, query: str) -> int:
        return int(self.db.execute(query).fetchone()[0] or 0)

    def folder_counts(self) -> dict[str, int]:
        rows = self.db.execute(
            "SELECT folder, COUNT(*) FROM messages WHERE state = 'done' GROUP BY folder"
            " ORDER BY folder"
        )
        return {str(folder): int(count) for folder, count in rows}

    def _row(self, query: str, params: tuple[Any, ...]) -> sqlite3.Row:
        return self._rows(query, params)[0]

    def _rows(self, query: str, params: tuple[Any, ...]) -> list[sqlite3.Row]:
        self.db.row_factory = sqlite3.Row
        try:
            return list(self.db.execute(query, params))
        finally:
            self.db.row_factory = None


class ImportMail:
    id: ClassVar[str] = "import.mail"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {"ru": "Импорт почты", "en": "Mail import"}
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Импорт почты из файлов mbox, EML, EMLX, Maildir и PST (через readpst): каждое "
            "письмо в EML, исходные файлы целиком, сущности писем с цепочками и вложениями"
        ),
        "en": (
            "Import mail from mbox, EML, EMLX, Maildir and PST files (through readpst): each "
            "message as EML, the source files whole, message entities with threads and "
            "attachments"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Читает mbox, EML, EMLX, Maildir и PST без доступа к сети",
            "Письма со связями в переписках, вложения отдельными файлами",
        ),
        "en": (
            "Reads mbox, EML, EMLX, Maildir and PST without the network",
            "Messages with their threads, attachments as separate files",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Нужен экспорт почты на диске: из почтового ящика письма не забираются",
            "Для PST и OST нужна программа readpst",
        ),
        "en": (
            "Needs a mail export on the disk: nothing is fetched from a mailbox",
            "PST and OST need the program readpst",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"export.mail"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset()
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file", "folder", "message"}),
        platform="mail",
        extra_schema=extra_schema("import.mail"),
        formats=MAIL_FORMATS,
    )
    optional_requires: ClassVar[tuple[str, ...]] = ("tool:readpst",)
    """readpst converts PST and OST files; other mail needs no external tool."""
    Options: ClassVar[type[BaseModel]] = ImportMailOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if not candidate.resource_type.startswith("export.mail"):
            return Assessment(applicable=False)
        return Assessment(
            applicable=True,
            rating=Rating(completeness=0.95, speed=1, reliability=0.9),
            warnings=[{"ru": PRIVACY_WARNING, "en": PRIVACY_WARNING_EN}],
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = ImportMailOptions.model_validate(options.model_dump())
        found = _scan(_source(candidate), opts)
        kept = []
        for source in found.sources:
            # the run skips an mbox or a message outside ``folders`` whole; PST folders are
            # known only after readpst, so a PST counts in full
            if source.kind == "pst" or _wanted(source.folder, opts.folders):
                kept.append(source)
            else:
                found.skipped.append((source.rel, "folder"))
        found.sources = kept
        kinds: Counter[str] = Counter(s.kind for s in found.sources)
        size = sum(s.path.stat().st_size for s in found.sources)
        warnings = [PRIVACY_WARNING]
        if kinds["pst"] and ReadPst.find() is None:
            warnings.append(INSTALL_HINT)
        if any(s.compressed for s in found.sources):
            warnings.append("gzip files unpack to more than their size")
        countable = kinds["eml"] + kinds["emlx"]
        return {
            "sources": dict(sorted(kinds.items())),
            "skipped": len(found.skipped),
            "estimate": {
                "messages": countable if countable == len(found.sources) else None,
                "bytes": size,
                "requests": 0,
            },
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = ImportMailOptions.model_validate(options.model_dump())
        package = ctx.require_package()
        state = MailState(package.tmp / "mail.sqlite")
        try:
            return MailImport(ctx, opts, _source(candidate), state, package).run()
        finally:
            state.close()


def _source(candidate: ResourceCandidate) -> Path:
    path = candidate.attributes.get("path")
    if not path:
        raise UsageError(
            'import.mail reads local mail: set target.path (maruvan: "1.1") to an mbox, EML '
            "or PST file or to a folder with mail"
        )
    return Path(str(path))


def _scan(root: Path, opts: ImportMailOptions) -> Scan:
    try:
        found = scan(root)
    except ValueError as exc:
        raise UsageError(str(exc)) from None
    kept = []
    for source in found.sources:
        if any(fnmatch.fnmatchcase(source.rel, pattern) for pattern in opts.exclude):
            found.skipped.append((source.rel, "exclude"))
        else:
            kept.append(source)
    found.sources = kept
    return found


def _wanted(folder: str, patterns: list[str]) -> bool:
    """Whether a mail folder is imported: a pattern of ``folders`` takes the subfolders too."""
    if not patterns:
        return True
    return any(
        fnmatch.fnmatchcase(folder, pattern) or fnmatch.fnmatchcase(folder, f"{pattern}/*")
        for pattern in patterns
    )


class _Sink:
    """Writes a message to its file while hashing it; without a file it only hashes."""

    def __init__(self, out: IO[bytes] | None = None) -> None:
        self.out = out
        self.digest = hashlib.sha256()
        self.size = 0

    def write(self, chunk: bytes) -> None:
        if self.out is not None:
            self.out.write(chunk)
        self.digest.update(chunk)
        self.size += len(chunk)


class MailImport:
    def __init__(
        self,
        ctx: JobContext,
        opts: ImportMailOptions,
        root: Path,
        state: MailState,
        package: PackageWriter,
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        self.root = root
        self.state = state
        self.package = package
        self.done = 0
        self.readpst: ReadPst | None = None
        self.root_entity = ""

    def run(self) -> RunOutput:
        found = _scan(self.root, self.opts)
        if not found.sources:
            raise UsageError(
                f"no mail found in {self.root.name}: mbox, EML, EMLX, Maildir or PST files "
                "are expected"
            )
        for rel, reason in found.skipped:
            self.state.skip(rel, reason)
        self._check_space(found.sources)
        sources = self._prepare_pst(found.sources)
        root = self.state.folder("")
        self.root_entity = (
            root["entity_id"] if root else self.state.add_folder("", None, self.root.name, "mail")
        )
        for source in sources:
            try:
                if source.kind == "mbox":
                    self._mbox(source)
                elif source.kind == "pst":
                    self._pst(source)
                else:
                    self._single(source)
            except OSError as exc:
                self.ctx.events.warning(f"{source.rel}: cannot be read: {exc}")
                self.state.skip(source.rel, "unreadable")
        self._write_rows()
        log = self._write_log()
        if log:
            self.package.register(log, "log", "text/tab-separated-values")
        if (self.package.data / "logs/readpst.log").exists():  # a run before a restart
            self.package.register("logs/readpst.log", "log", "text/plain")
        return self._output()

    def _check_space(self, sources: list[Source]) -> None:
        if self.state.meta("space_checked"):
            return
        need = 0
        for source in sources:
            size = source.path.stat().st_size
            whole = source.kind in ("mbox", "pst") and self.opts.keep_source
            need += size * 2 if whole else size
        free = shutil.disk_usage(self.package.data).free
        if need + SPACE_MARGIN > free:
            raise UsageError(
                f"the mail takes about {need} bytes in the package, but only {free} are free "
                "where it is written; free some space, set keep_source: false or move the "
                "storage (FR-JOB-09)"
            )
        self.state.set_meta("space_checked", "1")

    def _prepare_pst(self, sources: list[Source]) -> list[Source]:
        pst = [s for s in sources if s.kind == "pst"]
        if not pst:
            return sources
        self.readpst = ReadPst.find()
        if self.readpst is not None:
            return sources
        if len(pst) == len(sources):
            raise ToolMissing(INSTALL_HINT, tool="readpst")
        for source in pst:
            self.ctx.events.warning(f"{source.rel}: skipped: {INSTALL_HINT}")
            self.state.skip(source.rel, "readpst_missing")
        return [s for s in sources if s.kind != "pst"]

    # sources

    def _mbox(self, source: Source) -> None:
        row = self.state.source(source)
        if row["done"]:
            return
        if not _wanted(source.folder, self.opts.folders):
            self.state.skip(source.rel, "folder")
            self.state.update_source(source.rel, done=1)
            return
        self._describe(source, row)
        self.ctx.events.emit("log", level="info", message=f"mail: reading {source.rel}")
        count = int(row["count"])
        with open_source(source) as stream:
            reader = MboxReader(stream, int(row["offset"]))
            while reader.next_offset is not None:
                count += 1
                key = f"{source.rel}#{count}"
                seen = self.state.message(key)
                if seen is not None and seen[0] == "done":
                    reader.read(lambda _chunk: None)  # finished before an interruption
                else:
                    local = self._reserve(key, source.folder, source.rel, seen)
                    with self.package.path(local).open("wb") as out:
                        sink = _Sink(out)
                        entry = reader.read(sink.write)
                    envelope = entry[1] if entry else b""
                    self._finish(key, local, sink, source, envelope=envelope)
                self.state.update_source(source.rel, offset=reader.next_offset or 0, count=count)
        self.state.update_source(source.rel, done=1)

    def _single(self, source: Source) -> None:
        key = source.rel
        seen = self.state.message(key)
        if seen is not None and seen[0] == "done":
            return
        if not _wanted(source.folder, self.opts.folders):
            self.state.skip(source.rel, "folder")
            return
        local = self._reserve(key, source.folder, source.rel, seen)
        with open_source(source) as stream, self.package.path(local).open("wb") as out:
            sink = _Sink(out)
            remaining: int | None = None
            if source.kind == "emlx":
                span = emlx_span(stream.read(64))
                if span is None:
                    raise OSError("not an EMLX file")
                stream.seek(span[0])
                remaining = span[1]
            while remaining is None or remaining > 0:
                chunk = stream.read(CHUNK if remaining is None else min(CHUNK, remaining))
                if not chunk:
                    break
                sink.write(chunk)
                if remaining is not None:
                    remaining -= len(chunk)
        self._finish(key, local, sink, source)

    def _pst(self, source: Source) -> None:
        assert self.readpst is not None
        row = self.state.source(source)
        if row["done"]:
            return
        self._describe(source, row)
        self.ctx.events.emit("log", level="info", message=f"mail: readpst {source.rel}")
        out = self.package.tmp / "readpst" / hashlib.sha1(source.rel.encode()).hexdigest()[:16]
        code = self.readpst.convert(self.ctx, source.path, out)
        messages = converted_messages(out)
        if code != 0:
            self.ctx.events.warning(
                f"{source.rel}: readpst ended with code {code}; see logs/readpst.log"
            )
            self.state.skip(source.rel, "readpst_failed")
            if not messages:
                self.state.update_source(source.rel, done=1, error=f"exit code {code}")
                return
        for inner, path in messages:
            key = f"{source.rel}!{inner}"
            seen = self.state.message(key)
            if seen is not None and seen[0] == "done":
                continue
            folder = folder_name(posixpath.join(source.folder, posixpath.dirname(inner)))
            if not _wanted(folder, self.opts.folders):
                self.state.skip(key, "folder")
                continue
            local = self._reserve(key, folder, source.rel, seen)
            target = self.package.path(local)
            if path.exists():
                os.replace(path, target)  # the same disk: moved, not copied
            elif not target.exists():
                self.state.skip(key, "missing")
                continue
            sink = _hash(target)
            self._finish(key, local, sink, source, folder=folder, locator=key)
        self.state.update_source(source.rel, done=1)

    def _describe(self, source: Source, row: sqlite3.Row) -> None:
        """sha256 of an mbox or PST file, and its copy in ``source/``, once per capture."""
        if row["sha256"]:
            return
        if self.opts.keep_source:
            segments = [safe_filename(s) for s in source.rel.split("/") if s]
            copy = "source/" + "/".join(segments)
            target = self.package.path(copy)
            with source.path.open("rb") as stream, target.open("wb") as out:
                sink = _Sink(out)
                while chunk := stream.read(CHUNK):
                    sink.write(chunk)
            digest = sink.digest.hexdigest()
            self.package.register(copy, "raw", _source_mime(source), sha256=digest)
            self.state.update_source(source.rel, sha256=digest, copy=copy)
        else:
            self.state.update_source(source.rel, sha256=sha256_file(source.path))

    # messages

    def _reserve(
        self, key: str, folder: str, source: str, seen: tuple[str, str | None] | None
    ) -> str:
        """Path of a message in the package, reserved before it is written.

        A message cut by an interruption is written again to the same path on resume.
        """
        if seen is not None and seen[1]:
            return seen[1]
        local_dir = self._folder(folder)
        number = self.state.bump_folder(folder)
        local = f"{local_dir}/{number:06d}.eml"
        self.state.reserve(key, source, folder, local)
        return local

    def _folder(self, path: str) -> str:
        """``local_dir`` of a mail folder, created with its parents."""
        row = self.state.folder(path)
        if row is not None:
            return str(row["local_dir"])
        parent = posixpath.dirname(path)
        parent_dir = self._folder(parent)
        parent_row = self.state.folder(parent)
        assert parent_row is not None
        name = posixpath.basename(path)
        local_dir = f"{parent_dir}/{safe_filename(name)}"
        counter = 1
        while self.state.local_dir_taken(local_dir):
            local_dir = f"{parent_dir}/{safe_filename(name)}-{counter}"
            counter += 1
        self.state.add_folder(path, parent_row["entity_id"], name, local_dir)
        return local_dir

    def _finish(
        self,
        key: str,
        local: str,
        sink: _Sink,
        source: Source,
        *,
        envelope: bytes = b"",
        folder: str | None = None,
        locator: str | None = None,
    ) -> None:
        parsed = read_message(self.package.path(local), sink.size)
        row: dict[str, Any] = {
            "source": locator or key,
            "folder": source.folder if folder is None else folder,
            "size": sink.size,
            "sha256": sink.digest.hexdigest(),
            "flags": list(source.flags),
            "mbox_from": envelope.decode("utf-8", "replace").strip() or None,
        }
        attachments = self._attachments(parsed, local)
        self.package.register(local, "file", "message/rfc822")
        self.state.finish(key, **message_values(parsed, row, attachments))
        self.done += 1
        if self.done % 100 == 0:
            self.ctx.events.progress("import", done=self.done, current=row["source"])

    def _attachments(self, parsed: ParsedMessage, local: str) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for item, path, entry in attachments_of(parsed, local):
            if self.opts.extract_attachments:
                self.package.path(path).write_bytes(item.data)
                self.package.register(path, "file", item.mime)
                entry.update(local=path, entity_id=new_id("ent"))
            result.append(entry)
        return result

    # results

    def _write_rows(self) -> None:
        """``raw/mail/``: with the EML files, all that the entities are made from."""
        for name, rows in (
            (FOLDERS, self.state.folder_rows()),
            (MESSAGES, self.state.message_rows()),
        ):
            with self.package.path(name).open("w", encoding="utf-8") as fh:
                fh.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
            self.package.register(name, "raw", "application/jsonl")

    def _write_log(self) -> str | None:
        skipped = self.state.skipped()
        if not skipped:
            return None
        relpath = "logs/skipped.tsv"
        with self.package.path(relpath).open("w", encoding="utf-8", newline="") as fh:
            fh.write("\t".join(SKIPPED_LOG_HEADER) + "\n")
            for cells in skipped:
                fh.write("\t".join(c.replace("\t", " ").replace("\n", " ") for c in cells) + "\n")
        return relpath

    def _output(self) -> RunOutput:
        state = self.state
        skipped = state.skipped()
        reasons = Counter(reason for _, reason in skipped)
        errors = sum(count for reason, count in reasons.items() if reason in ERROR_REASONS)
        messages = state.scalar("SELECT COUNT(*) FROM messages WHERE state = 'done'")
        size = state.scalar("SELECT SUM(size) FROM messages WHERE state = 'done'")
        folders = state.scalar("SELECT COUNT(*) FROM folders")
        attachments = extracted = 0
        for (data,) in state.db.execute("SELECT data FROM messages WHERE state = 'done'"):
            items = json.loads(data)["attachments"]
            attachments += len(items)
            extracted += sum(1 for item in items if item.get("local"))
        duplicates = state.scalar(
            "SELECT COUNT(*) - COUNT(DISTINCT message_id) FROM messages"
            " WHERE state = 'done' AND message_id IS NOT NULL"
        )
        sources = [
            {
                "path": row["rel"],
                "kind": row["kind"],
                "bytes": row["bytes"],
                "sha256": row["sha256"],
                "messages": row["count"] if row["kind"] == "mbox" else None,
                **({"compressed": True} if row["compressed"] else {}),
                **({"copy": f"data/{row['copy']}"} if row["copy"] else {}),
                **({"error": row["error"]} if row["error"] else {}),
            }
            for row in state.sources()
        ]
        coverage: dict[str, Any] = {
            "complete": errors == 0,
            "source": {
                "files": sources,
                "message_files": state.scalar(
                    "SELECT COUNT(*) FROM messages WHERE state = 'done'"
                    " AND source NOT IN (SELECT rel FROM sources)"
                ),
            },
            "messages": messages,
            "folders": state.folder_counts(),
            "duplicates": duplicates,
            "attachments": attachments,
            "skipped": [{"reason": r, "count": c} for r, c in sorted(reasons.items())],
        }
        kinds = {"folder": folders, "message": messages}
        if extracted:
            kinds["file"] = extracted
        output = RunOutput(
            entities=iter_entities(self.ctx, state.path, self.root_entity),
            stats={"entities": kinds, "files": messages, "bytes": size, "errors": errors},
            coverage=coverage,
            status="partial" if errors else "complete",
        )
        if self.readpst is not None:
            output.software = [{"name": "readpst", "version": self.readpst.version or "unknown"}]
        if errors:
            output.message = f"{errors} sources could not be read; see logs/skipped.tsv"
        return output


def read_message(path: Path, size: int) -> ParsedMessage:
    """A saved message; one too large to be parsed is read for its headers only."""
    large = size > MAX_PARSE_BYTES
    with path.open("rb") as fh:
        return parse_message(fh.read(1024 * 1024 if large else size), headers_only=large)


def attachments_of(
    parsed: ParsedMessage, local: str, safe: Callable[[str], str] = safe_filename
) -> Iterator[tuple[Attachment, str, dict[str, Any]]]:
    """The attachments of the message saved as ``local``: each one, the path it has when it is
    saved as a file, and what the entity of the message says about it."""
    folder = local.removesuffix(".eml")
    names: set[str] = set()
    for item in parsed.attachments:
        name = safe(item.name)
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        counter = 1
        while name in names:
            name = f"{stem}-{counter}.{ext}" if ext else f"{stem}-{counter}"
            counter += 1
        names.add(name)
        entry: dict[str, Any] = {
            "name": item.name,
            "mime": item.mime,
            "size": len(item.data),
            "sha256": hashlib.sha256(item.data).hexdigest(),
        }
        if item.inline:
            entry["inline"] = True
        yield item, f"{folder}/{name}", entry


def message_values(
    parsed: ParsedMessage, row: dict[str, Any], attachments: list[dict[str, Any]]
) -> dict[str, Any]:
    """The columns of a message in the state, from its file and its line in ``MESSAGES``."""
    extra = summary(parsed)
    extra["folder"] = row["folder"]
    extra["source"] = row["source"]
    if row["flags"]:
        extra["flags"] = row["flags"]
    created_at = parsed.date
    if line := row["mbox_from"]:
        extra["mbox_from"] = line
        if created_at is None:  # From sender@host Wed May 01 10:00:00 2024
            created_at = iso_date(line.split(" ", 2)[2] if line.count(" ") >= 2 else None)
    if attachments:
        extra["attachments"] = [
            {k: v for k, v in item.items() if k not in ("local", "entity_id")}
            for item in attachments
        ]
    return {
        "size": row["size"],
        "sha256": row["sha256"],
        "message_id": parsed.message_id,
        "in_reply_to": parsed.in_reply_to,
        "refs": json.dumps(parsed.references),
        "data": json.dumps(
            {
                "title": parsed.subject,
                "author": parsed.author,
                "created_at": created_at,
                "text": parsed.text,
                "html": parsed.html,
                "extra": extra,
                "attachments": attachments,
            },
            ensure_ascii=False,
        ),
    }


def folder_id(path: str) -> str:
    """``native_id`` of a mail folder."""
    return f"mail:{path}/" if path else "mail:/"


def message_id(parsed_id: str | None, sha256: str) -> str:
    """``native_id`` of a message: its ``Message-ID``, or its bytes when it has none."""
    return parsed_id or f"sha256:{sha256}"


def attachment_id(message: str, name: str) -> str:
    """``native_id`` of an attachment saved as a file."""
    return f"{message}#{name}"


def iter_entities(owner: Owner, db_path: Path, root_entity: str) -> Iterator[dict[str, Any]]:
    """Folder, message and attachment entities, read from the state as they are written.

    The runner writes them after the import, so a large mailbox is never held in memory.
    """
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    try:
        for folder in db.execute("SELECT * FROM folders ORDER BY seq"):
            path = folder["path"]
            yield _entity(
                owner,
                entity_id=folder["entity_id"],
                kind="folder",
                native_id=folder_id(path),
                parent_id=folder["parent_entity"],
                title=folder["title"],
                extra={"path": path, "local": f"data/{folder['local_dir']}"},
                artifact=f"data/{folder['local_dir']}",
                content_hash=hashlib.sha256(f"mail:{path}".encode()).hexdigest(),
            )
        lookup = db.cursor()

        def first(message_id: str | None) -> tuple[str, str] | None:
            if not message_id:
                return None
            row = lookup.execute(
                "SELECT entity_id, key FROM messages WHERE message_id = ? AND state = 'done'"
                " ORDER BY seq LIMIT 1",
                (message_id,),
            ).fetchone()
            return None if row is None else (str(row[0]), str(row[1]))

        folders = {
            str(row["path"]): str(row["entity_id"])
            for row in db.execute("SELECT path, entity_id FROM folders")
        }
        rows = db.execute("SELECT * FROM messages WHERE state = 'done' ORDER BY seq")
        for row in rows:
            data = json.loads(row["data"])
            extra = data["extra"]
            own = row["entity_id"]
            earlier = first(row["message_id"])
            if earlier is not None and earlier[0] != own:
                extra["duplicate_of"] = earlier[0]
            reply = first(row["in_reply_to"])
            refs = json.loads(row["refs"] or "[]")
            thread = None
            for candidate in [*refs, row["in_reply_to"]]:
                found = first(candidate)
                if found is not None and found[0] != own:
                    thread = found[0]
                    break
            links = []
            for item in data["attachments"]:
                if not item.get("local"):
                    continue
                links.append(
                    {
                        "entity_id": item["entity_id"],
                        "role": "inline" if item.get("inline") else "attachment",
                    }
                )
            artifact = f"data/{row['local']}"
            entity = _entity(
                owner,
                entity_id=own,
                kind="message",
                native_id=message_id(row["message_id"], row["sha256"]),
                parent_id=folders.get(row["folder"], root_entity),
                title=data["title"],
                extra=extra,
                artifact=artifact,
                locator=extra.get("source"),
                content_hash=row["sha256"],
                file={
                    "path": artifact,
                    "size": row["size"],
                    "mime": "message/rfc822",
                    "sha256": row["sha256"],
                },
            )
            entity.update(
                thread_id=thread,
                reply_to_id=reply[0] if reply is not None and reply[0] != own else None,
                author=data["author"],
                created_at=data["created_at"],
                text=data["text"],
                content_html=data["html"],
                attachments=links,
            )
            yield entity
            for item in data["attachments"]:
                if not item.get("local"):
                    continue
                yield _entity(
                    owner,
                    entity_id=item["entity_id"],
                    kind="file",
                    native_id=attachment_id(entity["native_id"], item["name"]),
                    parent_id=own,
                    title=item["name"],
                    extra={"inline": True} if item.get("inline") else {},
                    artifact=f"data/{item['local']}",
                    content_hash=item["sha256"],
                    file={
                        "path": f"data/{item['local']}",
                        "size": item["size"],
                        "mime": item["mime"],
                        "sha256": item["sha256"],
                    },
                )
    finally:
        db.close()


def _entity(
    owner: Owner,
    *,
    entity_id: str,
    kind: str,
    native_id: str,
    parent_id: str | None,
    title: str | None,
    extra: dict[str, Any],
    artifact: str,
    content_hash: str,
    locator: str | None = None,
    file: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": entity_id,
        "project_id": owner.project_id,
        "kind": kind,
        "platform": "mail",
        "native_id": native_id,
        "url": None,
        "parent_id": parent_id,
        "author": None,
        "created_at": None,
        "title": title,
        "file": file,
        "extra": {k: v for k, v in extra.items() if v is not None},
        "raw_ref": {"capture_id": owner.capture_id, "artifact": artifact, "locator": locator},
        "first_seen_capture_id": owner.capture_id,
        "last_seen_capture_id": owner.capture_id,
        "deleted_detected_at": None,
        "content_hash": f"sha256:{content_hash}",
    }


def _hash(path: Path) -> _Sink:
    sink = _Sink()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            sink.write(chunk)
    return sink


def _source_mime(source: Source) -> str:
    if source.compressed:
        return "application/gzip"
    if source.kind == "pst":
        return "application/vnd.ms-outlook"
    return "application/mbox"


__all__ = [
    "FOLDERS",
    "MESSAGES",
    "ImportMail",
    "ImportMailOptions",
    "MailState",
    "attachment_id",
    "attachments_of",
    "folder_id",
    "iter_entities",
    "message_id",
    "message_values",
    "read_message",
]
