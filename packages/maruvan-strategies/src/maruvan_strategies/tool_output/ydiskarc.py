"""Strategy ``import.ydiskarc``: a public resource of Yandex Disk that ydiskarc saved
(FR-IMP-04, ADR-0061).

The source is ``target.path``: the folder that ``ydiskarc sync`` wrote, or ``ydiskarc full``
with ``-m``, or one that has a single such folder. The ``_metadata.json`` files, which are the
answers of the API, go to ``data/raw/ydiskarc/`` byte for byte and the files to ``data/files/``,
as ``cloud.yandex_disk.public`` has them, and the code of that strategy makes the entities.

ydiskarc compares nothing and keeps quiet about what it leaves out, so each file is compared
with the checksums of the API, and a folder with the number of its items there. The result is
``data/raw/yadisk/inventory.jsonl``. Nothing is sent over the network.
"""

from __future__ import annotations

import json
import mimetypes
import zipfile
from collections import Counter, deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from maruvan_core.context import JobContext
from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import fitted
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

from ..formats import YANDEX_DISK_FORMATS, extra_schema
from ..yandex_disk.api import item_url, public_link
from ..yandex_disk.entities import checksum_match, entities, native_id
from ..yandex_disk.listing import Entry, Listing, root_entry
from ..yandex_disk.storage import INVENTORY
from ..yandex_disk.ydiskarc import METADATA_FILE
from .copies import Copies, skipped_counts, times_of, write_skipped
from .sources import Tree, json_object, output_of
from .wparc import source_path

RAW = "raw/ydiskarc"
ARCHIVE = "dump.zip"
"""The name that ``ydiskarc full`` gives every file without ``-f``."""
KEY_FILE = ".ydiskarc"
"""Where ``ydiskarc configure`` keeps the API key of the user: never copied."""
ROW_FIELDS = ("size", "created", "modified", "md5", "sha256", "mime_type", "resource_id")

Document = dict[str, Any]


class ImportYdiskarcOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- what the API listed -------------------------------------------------------------------------


def segments(path: str) -> list[str]:
    """The names of the folders and the file of an item, as ydiskarc 1.1 writes them; 1.2 leaves
    out the spaces before a name too, and :meth:`.Tree.find` looks for both."""
    return [name.rstrip() for name in path.split("/") if name.strip()]


def link_of(document: Document, url: str | None) -> str:
    """The public link of the resource: that of the project, or the one the API gave."""
    if url and "://" in url:
        return public_link(url)
    try:
        return public_link(str(document.get("public_url") or ""))
    except UsageError:
        raise UsageError(
            f"{METADATA_FILE} does not have the link of the resource: write it into target.url "
            "of a project"
        ) from None


def read_listing(link: str, read: Callable[[str], Document | None]) -> Listing:
    """The items of a resource from the ``_metadata.json`` files, which ``read`` gives by the
    path of the folder."""
    first = read("/")
    if first is None:
        raise MaruvanError(f"no {METADATA_FILE} says what the resource is")
    root = root_entry(link, first, {})
    listing = Listing(link, root.kind, [root])
    queue = deque([root] if root.kind == "folder" else [])
    seen = {root.path}
    while queue:
        folder = queue.popleft()
        document = read(folder.path)
        if document is None:
            listing.failed.append((folder.path, "no_metadata"))
            continue
        for entry in listing.add_page(folder, document, {}):
            if entry.kind == "folder" and entry.path not in seen:
                seen.add(entry.path)
                queue.append(entry)
    return listing


# --- a first look --------------------------------------------------------------------------------


@dataclass
class Found:
    """What an output has, before a file is copied."""

    folder: Path
    listing: Listing
    places: dict[str, Path] = field(default_factory=dict)
    """The files and folders on the disk, by their paths in the resource."""
    metadata: dict[str, Path] = field(default_factory=dict)
    """The ``_metadata.json`` of each folder that has one."""
    not_listed: set[str] = field(default_factory=set)
    """Files and folders that no ``_metadata.json`` names."""
    unread: dict[str, int] = field(default_factory=dict)
    """Folders with more items than ydiskarc asked for, and how many more."""
    left_out: int = 0
    """Files beside the one of a link to a file: they are of another run of the tool."""
    as_archive: bool = False
    """The folder came as one ZIP file, whose files nobody listed."""

    @classmethod
    def of(cls, folder: Path, url: str | None) -> Found:
        tree = Tree(folder)
        metadata: dict[str, Path] = {}

        def read(path: str) -> Document | None:
            place = tree.find([*segments(path), METADATA_FILE])
            document = json_object(place) if place is not None else None
            if place is not None and document is not None:
                metadata[path] = place
            return document

        link = link_of(read("/") or {}, url)
        found = cls(folder, read_listing(link, read), metadata=metadata)
        listing = found.listing
        if listing.start == "file":
            found._one_file(tree)
            return found
        for entry in listing.entries:
            place = tree.find(segments(entry.path))
            if place is None or place == folder / KEY_FILE:
                continue
            if place.is_dir() == (entry.kind == "folder"):
                found.places[entry.path] = place
        listed = {found.places[entry.path] for entry in listing.files if entry.path in found.places}
        others = [
            path for path in tree.files() if path not in listed and path.name != METADATA_FILE
        ]
        if not listed and len(others) == 1 and zipfile.is_zipfile(others[0]):
            found.as_archive = True
            listing.entries = listing.entries[:1]
            listing.failed = []
        else:
            counts = Counter(entry.parent for entry in listing.entries)
            found.unread = {
                entry.path: entry.total - counts[entry.path]
                for entry in listing.folders
                if entry.total is not None and entry.total > counts[entry.path]
            }
        folders = {place: name for name, place in found.places.items() if place.is_dir()}
        for path in others:
            found._add(path, folders)
        return found

    def _one_file(self, tree: Tree) -> None:
        """The file of a link to a file: ydiskarc calls it ``dump.zip``, or as the user said."""
        root = self.listing.entries[0]
        files = [path for path in tree.files() if path.name != METADATA_FILE]
        place = tree.find([root.name.strip()]) or tree.find([ARCHIVE])
        if place is None and len(files) == 1:
            place = files[0]
        if place is not None and place.is_file():
            self.places[root.path] = place
        self.left_out = sum(path != place for path in files)

    def _add(self, path: Path, folders: dict[Path, str]) -> None:
        """A file that the lists do not have, and the folders above it that they do not have;
        ``folders`` has the paths of the known ones in the resource."""
        parent = "/"
        here = self.folder
        for name in path.relative_to(self.folder).parts:
            here = here / name
            at = folders.get(here)
            if at is None:
                at = f"{parent.rstrip('/')}/{name}"
                kind = "file" if here == path else "folder"
                if kind == "folder":
                    folders[here] = at
                self.listing.entries.append(Entry(at, kind, name, parent, "", {}, {}))
                self.places[at] = here
                self.not_listed.add(at)
            parent = at

    @property
    def files(self) -> list[Entry]:
        return self.listing.files

    @property
    def metadata_only(self) -> bool:
        """``ydiskarc sync --nofiles``, or a run that was stopped before the first file."""
        return bool(self.files) and not any(entry.path in self.places for entry in self.files)

    def copies(self) -> list[tuple[Path, str]]:
        """What goes into the package: the source and the place of each file."""
        raw = [
            (place, fitted("/".join([RAW, *segments(path), METADATA_FILE])))
            for path, place in self.metadata.items()
        ]
        return raw + [
            (self.places[entry.path], str(entry.local))
            for entry in self.files
            if entry.path in self.places
        ]

    def problems(self) -> list[str]:
        """What makes a capture partial."""
        found = []
        missing = sum(entry.path not in self.places for entry in self.files)
        if missing and not self.metadata_only:
            found.append(f"ydiskarc did not save {missing} of {len(self.files)} files")
        if self.unread:
            found.append(
                f"ydiskarc reads only the first 1000 items of a folder: {len(self.unread)} "
                f"folders have {sum(self.unread.values())} more"
            )
        if self.listing.failed:
            found.append(
                f"{len(self.listing.failed)} folders have no {METADATA_FILE} that can be read"
            )
        return found

    def warnings(self) -> list[str]:
        found = []
        if self.metadata_only:
            found.append(
                f"the output has no files, only a list of {len(self.files)}: ydiskarc ran with "
                "--nofiles, or it was stopped"
            )
        if self.as_archive:
            found.append(
                "the folder is one ZIP file (`ydiskarc full`): it is saved as it is, and the "
                "files in it are not listed"
            )
        if self.left_out:
            found.append(
                f"the link is to one file, and the folder has {self.left_out} more: they are not "
                "imported"
            )
        others = sum(entry.path in self.not_listed for entry in self.files)
        if others and not self.as_archive:
            found.append(f"{others} files are not in the lists of ydiskarc; they are saved")
        return found


# --- the strategy ------------------------------------------------------------------------------


class ImportYdiskarc:
    id: ClassVar[str] = "import.ydiskarc"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Импорт вывода ydiskarc",
        "en": "Import of ydiskarc output",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Импорт папки или файла Яндекс.Диска, которые сохранил ydiskarc: файлы со сверкой "
            "контрольных сумм, структура папок"
        ),
        "en": (
            "Import a folder or file of Yandex Disk that ydiskarc saved: files with their "
            "checksums compared, the folder structure"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Работает без сети, в том числе для закрытых ссылок",),
        "en": ("Works without the network, for links that are closed too",),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Только то, что сохранил ydiskarc",),
        "en": ("Only what ydiskarc saved",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"export.ydiskarc"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset()
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file", "folder"}),
        platform="yandex_disk",
        extra_schema=extra_schema("import.ydiskarc"),
        formats=YANDEX_DISK_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = ImportYdiskarcOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type != "export.ydiskarc":
            return Assessment(applicable=False)
        return Assessment(
            applicable=True, rating=Rating(completeness=0.9, speed=1, reliability=0.95)
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        folder = output_of(source_path(candidate, self.id), "ydiskarc")
        found = Found.of(folder, candidate.canonical_url)
        return {
            "resource": {"name": found.listing.entries[0].name, "url": found.listing.link},
            "estimate": {
                "files": sum(entry.path in found.places for entry in found.files),
                "listed_files": sum(entry.path not in found.not_listed for entry in found.files),
                "bytes": sum(source.stat().st_size for source, _ in found.copies()),
                "requests": 0,
            },
            "warnings": [*found.problems(), *found.warnings()],
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        folder = output_of(source_path(candidate, self.id), "ydiskarc")
        return YdiskarcImport(ctx, candidate, folder).run()


class YdiskarcImport:
    def __init__(self, ctx: JobContext, candidate: ResourceCandidate, folder: Path) -> None:
        self.ctx = ctx
        self.package = ctx.require_package()
        self.url = mask_url(candidate.canonical_url)
        self.folder = folder
        self.found = Found.of(folder, candidate.canonical_url)
        self.listing = self.found.listing
        self.listing.assign_local()

    def run(self) -> RunOutput:
        self.ctx.events.emit(
            "log",
            level="info",
            message=f"reading the output of ydiskarc of {self.listing.link}",
        )
        for warning in self.found.warnings():
            self.ctx.events.warning(warning)
        copies = Copies(self.ctx)
        files = self.found.copies()
        copies.need(files)
        for source, local in files:
            if local.startswith(f"{RAW}/"):
                copies.add(source, local, "application/json", "raw")
        outcomes = self._files(copies)
        self._write_inventory(outcomes)
        return self._output(copies, outcomes)

    def _files(self, copies: Copies) -> dict[str, dict[str, Any]]:
        """Copy every file and compare it; the result of each by its path."""
        outcomes: dict[str, dict[str, Any]] = {}
        files = self.found.files
        for number, entry in enumerate(files, 1):
            outcomes[entry.path] = self._file(copies, entry)
            if number % 200 == 0 or number == len(files):
                self.ctx.events.progress(
                    "import", done=number, total=len(files), bytes_=copies.bytes
                )
        return outcomes

    def _file(self, copies: Copies, entry: Entry) -> dict[str, Any]:
        source = self.found.places.get(entry.path)
        if source is None:
            state = "metadata_only" if self.found.metadata_only else "not_downloaded"
            return {"state": state}
        mime = entry.item.get("mime_type") or mimetypes.guess_type(entry.name)[0]
        saved = copies.add(source, str(entry.local), mime)
        if saved is None:
            return {"state": "name_taken"}
        digests = {"sha256": saved.sha256, "md5": saved.md5}
        _, match = checksum_match(entry, digests, verify=True)
        listed = entry.item.get("size")
        if isinstance(listed, int) and listed != saved.size:
            match = False
        if match is False:
            self.ctx.events.warning(
                f"{entry.path}: the file is not the one that the API listed: it was cut, or "
                "changed since"
            )
        return {
            "state": "saved",
            "local": f"data/{saved.local}",
            "computed_size": saved.size,
            "computed_md5": saved.md5,
            "computed_sha256": saved.sha256,
            "mime": mime,
            "checksum_match": match,
        }

    def _write_inventory(self, outcomes: dict[str, dict[str, Any]]) -> None:
        def rows() -> Iterator[bytes]:
            for entry in self.listing.entries:
                row: dict[str, Any] = {
                    "path": entry.path,
                    "type": "dir" if entry.kind == "folder" else "file",
                    "name": entry.name,
                    "parent": entry.parent,
                    "listed": entry.path not in self.found.not_listed,
                    **{key: entry.item.get(key) for key in ROW_FIELDS},
                }
                if entry.kind == "folder":
                    row["items_total"] = entry.total
                row.update(outcomes.get(entry.path, {}))
                yield json.dumps(row, ensure_ascii=False).encode() + b"\n"

        self.package.save_file(INVENTORY, rows())
        self.package.register(INVENTORY, "raw", "application/jsonl")

    def _output(self, copies: Copies, outcomes: dict[str, dict[str, Any]]) -> RunOutput:
        found, listing = self.found, self.listing
        lost = [
            (path, item_url(listing.link, path), str(outcome["state"]))
            for path, outcome in outcomes.items()
            if outcome["state"] in ("not_downloaded", "name_taken")
        ]
        lost += [(path, item_url(listing.link, path), why) for path, why in listing.failed]
        if lost:
            write_skipped(self.ctx, lost)
        skipped = skipped_counts(lost)
        if found.unread:
            skipped.append({"reason": "not_listed", "count": sum(found.unread.values())})
        notes = found.problems()
        taken = sum(outcome["state"] == "name_taken" for outcome in outcomes.values())
        if taken:
            notes.append(f"{taken} files have the name of another one on this disk")
        complete = not skipped
        saved = [outcome for outcome in outcomes.values() if outcome["state"] == "saved"]
        wrong = sum(outcome["checksum_match"] is False for outcome in saved)
        coverage: dict[str, Any] = {
            "complete": complete,
            "start": listing.start,
            "listed": {
                "folders": sum(e.path not in found.not_listed for e in listing.folders),
                "files": sum(e.path not in found.not_listed for e in listing.files),
            },
            "metadata_only": found.metadata_only,
            "skipped": skipped,
            # the output may be older than the captures that the project has: nothing is gone
            # because it is not there
            "checked": [],
        }
        if wrong:
            coverage["checksum_mismatches"] = wrong
            notes.insert(
                0,
                f"{wrong} files do not match the checksums of the API; they are saved, check "
                "the source",
            )
        written = times_of([source for source, _ in found.copies()])
        if written is not None:
            coverage["files_written"] = written
        output = RunOutput(
            # read by the runner from the raw files above, after `run` has returned
            entities=YdiskarcOutputNormalizer().normalize(
                CaptureReader.running(self.ctx, self.url)
            ),
            stats={
                "entities": dict(sorted(Counter(e.kind for e in listing.entries).items())),
                "files": len(saved),
                "listed_files": coverage["listed"]["files"],
                "bytes": copies.bytes,
                "errors": len(lost) + wrong,
            },
            coverage=coverage,
            status="complete" if complete else "partial",
            message="; ".join(notes) or None,
        )
        if wrong:
            output.exit_code = int(ExitCode.INVALID)
        return output


class YdiskarcOutputNormalizer:
    """``import.ydiskarc``: the lists of the API and what the import found of each item, as
    ``cloud.yandex_disk.public`` makes entities of them."""

    id: ClassVar[str] = "ydiskarc.output"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"import.ydiskarc"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        def read(path: str) -> Document | None:
            return json_object(
                capture.path(fitted("/".join([RAW, *segments(path), METADATA_FILE])))
            )

        link = link_of(read("/") or {}, capture.url)
        listing = read_listing(link, read)
        listed = {entry.path: entry for entry in listing.entries}
        listing.entries = []
        lines: list[int] = []
        saved: dict[str, dict[str, Any]] = {}
        for line, row in capture.rows(INVENTORY):
            path, kind = str(row["path"]), "folder" if row["type"] == "dir" else "file"
            entry = listed.get(path) or Entry(
                path, kind, str(row["name"]), row.get("parent"), "", {}, {}
            )
            entry.entity_id = capture.ids.of(entry.kind, native_id(link, entry))
            listing.entries.append(entry)
            lines.append(line)
            if entry.kind == "file":
                saved[path] = _outcome(entry, row)
        made = entities(capture, capture.data, listing, saved)
        for line, entity in zip(lines, made, strict=True):
            entity["raw_ref"] = {
                "capture_id": capture.capture_id,
                "artifact": f"data/{INVENTORY}",
                "locator": f"line:{line}",
            }
            yield entity


def _outcome(entry: Entry, row: dict[str, Any]) -> dict[str, Any]:
    """A line of the inventory as the strategy of the cloud notes a file."""
    if row.get("state") != "saved":
        return {"state": str(row.get("state"))}
    digests = {"sha256": str(row["computed_sha256"]), "md5": str(row["computed_md5"])}
    return {
        "state": "saved",
        "local": str(row["local"]).removeprefix("data/"),
        "size": row["computed_size"],
        "mime": row.get("mime"),
        "sha256": digests["sha256"],
        "expected": checksum_match(entry, digests, verify=True)[0],
        "checksum_match": row.get("checksum_match"),
        "warc_file": "",
        "record_id": "",
    }


__all__ = [
    "Found",
    "ImportYdiskarc",
    "ImportYdiskarcOptions",
    "YdiskarcOutputNormalizer",
]
