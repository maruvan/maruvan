"""Strategy ``import.warc``: the web archives of other programs (FR-IMP-02, ADR-0059).

The source is ``target.path``: a WARC or WACZ file, or a folder with them. The WARC files go to
``web/archive/`` as they are. One that is not compressed by record, such as a ``.warc.xz``, is
compressed again, with the same content. The index is made from the records, the pages come from
the lists of the WACZ files or are found among the records, and the package opens, exports and is
searched like a crawled site. What else a WACZ has goes to ``raw/warc/``. Nothing is sent over the
network. State lives in ``.tmp/warc.sqlite``: an interrupted import goes on with the next file.
"""

from __future__ import annotations

import itertools
import json
import shutil
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from typing import IO, Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from maruvan_core.context import JobContext
from maruvan_core.errors import UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import sha256_file
from maruvan_core.plugin_api import (
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
)
from maruvan_core.warc import mask_url
from maruvan_core.web import WebIndex

from ..file_http import safe_filename
from ..formats import WEB_ARCHIVE_FORMATS, extra_schema
from .entities import WebArchiveEntities
from .records import (
    CHUNK,
    Hashing,
    NotByRecord,
    Unpacked,
    Unxz,
    is_gzip,
    is_xz,
    per_record,
    scan,
)
from .sources import DamagedArchive, Source, Wacz, sources_at
from .state import ImportState, saved_entities

FILES = "raw/warc/files.jsonl"
"""Where each WARC file came from, and its checksum there."""
SPACE_MARGIN = 1_000_000_000
"""Free space kept on the disk besides the archive itself (FR-JOB-09)."""
PROGRESS_BYTES = 256 * 1024 * 1024
XZ_GROWTH = 2
"""How much larger the records of an XZ file are at most, when each is compressed on its own."""
DAMAGED_LOG = "logs/damaged.tsv"
DAMAGED_LOG_HEADER = ("source", "file", "offset", "reason")

Opener = Callable[[], AbstractContextManager[IO[bytes]]]


class ImportWarcOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detect_pages: bool = Field(
        default=False,
        description=(
            "Find pages among the records of a WACZ file too, besides those in its list. A "
            "WARC file has no list: its pages are always found."
        ),
    )


class ImportWarc:
    id: ClassVar[str] = "import.warc"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {"ru": "Импорт WARC и WACZ", "en": "WARC and WACZ import"}
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Импорт веб-архивов других программ: записи без изменений, новый индекс, страницы и "
            "документы для поиска, SHA-256 исходных файлов"
        ),
        "en": (
            "Import the web archives of other programs: the records unchanged, a new index, "
            "pages and documents for the search, sha256 of the source files"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Архивы wget, grab-site, Heritrix, Browsertrix и ArchiveWeb.page без изменений",
            "Работает без сети, повреждённый файл читается до конца",
        ),
        "en": (
            "Archives of wget, grab-site, Heritrix, Browsertrix and ArchiveWeb.page, unchanged",
            "Works without the network, and reads a damaged file to its end",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Cookies и пароли, которые записала другая программа, остаются в архиве",),
        "en": ("Cookies and passwords that another program recorded stay in the archive",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"export.warc"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset()
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"page", "file"}),
        platform=None,
        extra_schema=extra_schema("import.warc"),
        formats=WEB_ARCHIVE_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = ImportWarcOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type != "export.warc":
            return Assessment(applicable=False)
        return Assessment(
            applicable=True, rating=Rating(completeness=0.95, speed=1, reliability=0.95)
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        sources = sources_at(_path(candidate))
        pages = 0
        listed = True
        warnings = [f"{source.name} is not read" for source in sources if source.kind == "unread"]
        for source in sources:
            if source.kind != "wacz":
                listed = False
                continue
            try:
                with Wacz(source.path) as wacz:
                    found = sum(1 for _ in wacz.pages())
                    warnings += [f"{source.name}: {name} is not read" for name in wacz.unread]
            except DamagedArchive as exc:
                warnings.append(str(exc))
                found = 0
            pages += found
            listed = listed and found > 0
        if not listed:
            warnings.append("the pages are counted when the records are read")
        return {
            "sources": [
                {"name": source.name, "bytes": source.path.stat().st_size}
                for source in sources
                if source.kind != "unread"
            ],
            "estimate": {
                "pages": pages if listed else None,
                "bytes": _size(sources),
                "requests": 0,
            },
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = ImportWarcOptions.model_validate(options.model_dump())
        path = ctx.require_package().tmp / "warc.sqlite"
        state = ImportState(path)
        try:
            output = WarcImport(ctx, opts, candidate, state).run()
        finally:
            state.close()
        output.entities = saved_entities(path)
        return output


def _path(candidate: ResourceCandidate) -> Path:
    path = candidate.attributes.get("path")
    if not path:
        raise UsageError(
            'import.warc reads local files: set target.path (maruvan: "1.1") to a WARC or WACZ '
            "file, or to a folder with them"
        )
    return Path(str(path))


def _size(sources: list[Source]) -> int:
    return sum(source.path.stat().st_size for source in sources if source.kind != "unread")


def _space(source: Source) -> int:
    """What the files of a source take in the package. Those of a WACZ may be compressed there."""
    if source.kind == "wacz":
        try:
            with Wacz(source.path) as wacz:
                return sum(info.file_size for info in wacz.members.values())
        except DamagedArchive:
            return 0  # nothing is read of it
    if source.kind == "unread":
        return 0
    return source.path.stat().st_size * (XZ_GROWTH if is_xz(source.path) else 1)


class WarcImport:
    def __init__(
        self,
        ctx: JobContext,
        opts: ImportWarcOptions,
        candidate: ResourceCandidate,
        state: ImportState,
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        self.candidate = candidate
        self.state = state
        self.package = ctx.require_package()
        self.read = 0
        self.told = 0

    def run(self) -> RunOutput:
        sources = sources_at(_path(self.candidate))
        self._check_space([one for one in sources if not self.state.is_done(one.name)])
        for source in sources:
            if not self.state.is_done(source.name):
                self._import(source)
        if not self.state.record_counts():
            raise DamagedArchive("the files have no WARC records that can be read")
        self.ctx.events.progress("index", message="the index and the list of pages")
        with self.state.batch():
            self.state.settle_requests()
            listed = self.state.settle_pages(self.opts.detect_pages)
        title, main_page = self.state.only_source()
        written = WebIndex(self.package.data / "web").write(
            title=title or self.ctx.warc_info.get("description", "Web archive"),
            main_page=main_page or self.state.first_page() or None,
            entries=self.state.index(),
            pages=self.state.page_lines(),
        )
        roles = {"pages.jsonl": "pages", "index.cdxj": "cdxj"}
        for path in written:
            name = path.relative_to(self.package.data).as_posix()
            self.package.register(name, roles.get(path.name, "raw"))
        self._write_rows(FILES, self.state.files())
        self._write_damage()
        entities = WebArchiveEntities(
            CaptureReader.running(self.ctx, mask_url(self.candidate.canonical_url))
        )
        try:
            with self.state.batch():
                counts = self.state.set_entities(self._told(entities.read()))
        finally:
            entities.close()
        return self._output(counts, entities, *listed)

    def _check_space(self, sources: list[Source]) -> None:
        size = sum(_space(source) for source in sources)
        free = shutil.disk_usage(self.package.data).free
        if size + SPACE_MARGIN > free:
            raise UsageError(
                f"the web archive has {size} bytes, but only {free} are free where the package "
                "is written; free some space or move the storage (FR-JOB-09)"
            )

    # --- one source -------------------------------------------------------------------------

    def _import(self, source: Source) -> None:
        self.ctx.events.emit("log", level="info", message=f"reading {source.name}")
        line = {"name": source.name, "bytes": source.path.stat().st_size, "kind": source.kind}
        if source.kind == "unread":
            self._skip(source, line, "format")
            return
        stem = safe_filename(source.path.name)
        with self.state.batch():
            folder = f"raw/warc/{self.state.begin(source.name, stem)}"
        if source.kind == "warc":
            self._import_file(source, "", lambda: source.path.open("rb"), source.path.name, folder)
            with self.state.batch():
                sha256 = self.state.checksum_of(source.name)
                self.state.finish(source.name, {**line, "sha256": sha256})
            return
        try:
            self._import_wacz(source, folder, line)
        except DamagedArchive as exc:
            self.ctx.events.warning(str(exc))
            self._skip(source, line, "damaged")

    def _skip(self, source: Source, line: dict[str, Any], reason: str) -> None:
        """A file that cannot be read, or not to its end: what was read of it stays."""
        if reason == "format":
            self.ctx.events.warning(f"{source.name} is not read: convert it to .warc.gz first")
        with self.state.batch():
            self.state.begin(source.name, safe_filename(source.path.name))
            self.state.add_damage(source.name, "", None, reason)
            self.state.finish(source.name, line)

    def _import_wacz(self, source: Source, folder: str, line: dict[str, Any]) -> None:
        line["sha256"] = sha256_file(source.path)
        with Wacz(source.path) as wacz:
            for name in wacz.unread:
                self.ctx.events.warning(
                    f"{source.name}: {name} is not read; unpack it and import the folder"
                )
            for name in wacz.warcs():
                self._import_file(
                    source,
                    name,
                    lambda name=name: wacz.open(name),  # type: ignore[misc]
                    name,
                    folder,
                    wacz.checksum(name),
                )
            taken: set[str] = set()
            for name in wacz.others():
                inner = "/".join(safe_filename(part) for part in name.split("/"))
                # two names may be one on some disks, or once their characters are safe
                inner = next(one for one in _numbered(inner) if one.lower() not in taken)
                taken.add(inner.lower())
                with wacz.open(name) as stream:
                    self.package.save_file(f"{folder}/{inner}", _chunks(stream))
                self.package.register(f"{folder}/{inner}", "raw")
            with self.state.batch():
                self.state.add_listed(source.name, wacz.pages())
                for name in wacz.unread:
                    self.state.add_damage(source.name, name, None, "format")
                self.state.finish(source.name, line, wacz.title, wacz.main_page)

    def _import_file(
        self,
        source: Source,
        member: str,
        opened: Opener,
        file_name: str,
        folder: str,
        expected: str | None = None,
    ) -> None:
        """One WARC file: into the package, and its records into the index."""
        if self.state.has_file(source.name, member):
            return
        name = self.state.free_name(_warc_name(file_name))
        relpath = f"web/archive/{name}"
        line: dict[str, Any] = {
            "source": source.name,
            **({"member": member} if member else {}),
            "file": f"data/{relpath}",
        }
        packed = not member and is_xz(source.path)
        if packed:
            line |= self._unpack_xz(source, relpath, f"{folder}/{safe_filename(file_name)}")
        else:
            with opened() as stream:
                hashed = Hashing(stream)
                self.package.save_file(relpath, self._counted(hashed.chunks(), source.name))
            line |= {"bytes": hashed.size, "sha256": hashed.sha256}
        if not packed and not is_gzip(self.package.path(relpath)):
            line |= self._pack(opened, relpath, whole=False)
        other = expected is not None and expected != hashed.sha256
        try:
            self._index(source, member, name, line, other)
        except NotByRecord:
            line |= self._pack(opened, relpath, whole=True)
            if line.pop("broken", False):  # not all of it could be unpacked: keep the file too
                with opened() as stream:
                    self.package.save_file(f"{folder}/{safe_filename(file_name)}", _chunks(stream))
                self.package.register(f"{folder}/{safe_filename(file_name)}", "raw")
            self._index(source, member, name, line, other)
        if other:
            self.ctx.events.warning(
                f"{source.name}: {member} is not the file that datapackage.json describes"
            )

    def _index(
        self, source: Source, member: str, name: str, line: dict[str, Any], other: bool
    ) -> None:
        """The records of a file, and ``other``: its checksum is not that of the archive."""
        path = self.package.path(f"web/archive/{name}")
        with path.open("rb") as stream, self.state.batch():
            file = self.state.add_file(source.name, member, name, line)
            damage = self.state.add_records(file, name, scan(stream))
            if other:
                self.state.add_damage(source.name, member, None, "checksum")
            for one in damage:
                self.state.add_damage(source.name, member, one.offset, one.reason)
        if damage:
            places = f"{len(damage)} damaged places" if len(damage) > 1 else "a damaged place"
            self.ctx.events.warning(
                f"{source.name}{f' ({member})' if member else ''} has {places}, the first at byte "
                f"{damage[0].offset}"
            )
        self.package.register(f"web/archive/{name}", "warc", "application/warc")

    def _unpack_xz(self, source: Source, relpath: str, kept: str) -> dict[str, Any]:
        """The content of an XZ file with every record compressed on its own (FR-IMP-08). A
        damaged file stays in the package too, at ``kept``."""
        with source.path.open("rb") as stream:
            hashed = Hashing(stream)
            inner = Unxz(hashed)  # type: ignore[arg-type]
            content = Hashing(inner)  # type: ignore[arg-type]
            self.package.save_file(relpath, self._counted(per_record(content), source.name))
            hashed.to_end()
        if inner.problem:
            self.ctx.events.warning(f"{source.name} is not unpacked to its end: {inner.problem}")
            with self.state.batch():
                self.state.add_damage(source.name, "", None, "damaged")
            self.package.save_file(kept, source.path)
            self.package.register(kept, "raw")
        return {
            "bytes": hashed.size,
            "sha256": hashed.sha256,
            "repacked": True,
            "content_bytes": content.size,
            "content_sha256": content.sha256,
        }

    def _pack(self, opened: Opener, relpath: str, *, whole: bool) -> dict[str, Any]:
        """Compress every record of a WARC file on its own."""
        with opened() as stream:
            inner = Unpacked(stream) if whole else None
            content = Hashing(inner or stream)  # type: ignore[arg-type]
            self.package.save_file(relpath, self._counted(per_record(content), relpath))
        return {
            "repacked": True,
            "content_bytes": content.size,
            "content_sha256": content.sha256,
            **({"broken": True} if inner is not None and inner.broken else {}),
        }

    # --- output -----------------------------------------------------------------------------

    def _counted(self, chunks: Iterable[bytes], name: str) -> Iterator[bytes]:
        for chunk in chunks:
            yield chunk
            self.read += len(chunk)
            if self.read - self.told >= PROGRESS_BYTES:
                self.told = self.read
                self.ctx.events.progress("import", bytes_=self.read, current=name)

    def _told(self, entities: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        for n, entity in enumerate(entities, 1):
            yield entity
            if n % 500 == 0:
                self.ctx.events.progress("pages", done=n, current=entity["url"])

    def _write_rows(self, name: str, rows: Iterable[dict[str, Any]]) -> None:
        lines = (json.dumps(row, ensure_ascii=False).encode() + b"\n" for row in rows)
        self.package.save_file(name, lines)
        self.package.register(name, "raw", "application/jsonl")

    def _write_damage(self) -> None:
        rows = self.state.damage()
        if not rows:
            return
        with self.package.path(DAMAGED_LOG).open("w", encoding="utf-8", newline="") as file:
            for row in (DAMAGED_LOG_HEADER, *rows):
                cells = ("" if cell is None else str(cell) for cell in row)
                file.write("\t".join(" ".join(cell.split()) for cell in cells) + "\n")
        self.package.register(DAMAGED_LOG, "log", "text/tab-separated-values")

    def _output(
        self,
        counts: dict[str, int],
        entities: WebArchiveEntities,
        listed: int,
        missing: int,
        unlisted: int,
    ) -> RunOutput:
        reasons = Counter(reason for *_, reason in self.state.damage())
        unread = reasons["format"]
        mismatches = reasons["checksum"] + reasons["digest"]
        damaged = reasons["damaged"] + reasons["cut"]
        pages = sum(1 for _ in self.state.page_lines())
        recorded = self.state.recorded()
        private = self.state.noted("logins")
        records = self.state.record_counts()
        coverage: dict[str, Any] = {
            "complete": not (unread or damaged or mismatches),
            "source": {"files": self.state.sources()},
            "records": records,
            "not_indexed": self.state.noted("no_address"),
            **({"recorded": {"from": recorded[0], "to": recorded[1]}} if recorded else {}),
            "pages": {
                "listed": listed,
                "recorded": pages,
                "without_record": missing,
                "unlisted": unlisted,
                "without_text": entities.without_text,
            },
            "without_content": entities.without_content,
            "requests_with_logins": private,
            "skipped": [
                {"reason": reason, "count": count} for reason, count in sorted(reasons.items())
            ],
        }
        messages = []
        if unread:
            messages.append(f"files in a format that is not read: {unread}")
        if damaged:
            messages.append(f"damaged places in the files: {damaged}")
        if mismatches:
            messages.append(f"checksums that are not those of the archive: {mismatches}")
        if messages:
            messages.append(f"see {DAMAGED_LOG}")
        if missing:
            self.ctx.events.warning(f"pages of the list without a record in the archive: {missing}")
        if unlisted and not self.opts.detect_pages:
            self.ctx.events.warning(
                f"answers that look like pages and are not in the list of the WACZ: {unlisted}. "
                "The option detect_pages adds them to the pages"
            )
        if entities.without_content:
            self.ctx.events.warning(
                f"pages and documents without content: {entities.without_content}. They repeat "
                "records that the archive does not have: import it together with the files that "
                "have them"
            )
        if entities.without_text:
            self.ctx.events.warning(
                f"pages without a text for the search: {entities.without_text}. Maruvan does "
                "not read their compression"
            )
        if private:
            self.ctx.events.warning(
                f"recorded requests with cookies or a login: {private}. They stay in the "
                "package: look at it before you give it to somebody"
            )
        output = RunOutput(
            stats={
                "entities": counts,
                "pages": counts.get("page", 0),
                "records": sum(records.values()),
                "bytes": sum(
                    path.stat().st_size
                    for path in (self.package.data / "web" / "archive").iterdir()
                    if path.is_file()
                ),
                "errors": damaged + mismatches,
            },
            coverage=coverage,
            status="complete" if coverage["complete"] else "partial",
            message="; ".join(messages) or None,
        )
        if mismatches:
            output.exit_code = int(ExitCode.INVALID)
        return output


def _warc_name(name: str) -> str:
    """The name of a WARC file in the package: every one is compressed there."""
    name = safe_filename(name)
    lower = name.lower()
    for ending in (".open", ".gz", ".xz", ".warc"):
        if lower.endswith(ending):
            name, lower = name[: -len(ending)], lower[: -len(ending)]
    return safe_filename(f"{name or 'archive'}.warc.gz")


def _numbered(name: str) -> Iterator[str]:
    """``name``, ``1-name``, ``2-name``…, in the same folder."""
    folder, slash, last = name.rpartition("/")
    yield name
    yield from (f"{folder}{slash}{n}-{last}" for n in itertools.count(1))


def _chunks(stream: IO[bytes]) -> Iterator[bytes]:
    while chunk := stream.read(CHUNK):
        yield chunk


__all__ = ["ImportWarc", "ImportWarcOptions"]
