"""Files that the user drops on the page (FR-UI-14, ADR-0073): lists of links, web archives and
packages of Maruvan.

A page does not know the path of a file, so it sends the content. First it names the files, and
the server says what each of them is for and whether there is room, before gigabytes are copied. A
list gives its links and is gone. The other files wait in a folder of the storage until the page
asks to import them: a web archive moves into the folder of a new project, whose capture is a job
like any other, and a package goes the way of ``maruvan import``.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from maruvan_core.catalog import Catalog, find_listed, record_changes, sync_project
from maruvan_core.chain import chain_of, chain_warning
from maruvan_core.diskspace import disk_space
from maruvan_core.dropped import DROPPED
from maruvan_core.errors import ConflictError, UsageError
from maruvan_core.ids import new_ulid
from maruvan_core.linklists import read_links
from maruvan_core.location import StorageWatch
from maruvan_core.package import delete_tree
from maruvan_core.package_import import InvalidPackage, NoSpace, import_package, newest_first
from maruvan_core.project import parse_project_text
from maruvan_core.registry import discover_strategies
from maruvan_core.rename import free_name
from maruvan_core.storage import DEFAULT_COLLECTION, Storage
from maruvan_core.transfer import InvalidProject, merge_patch, store_project
from maruvan_strategies.file_http import safe_filename
from maruvan_strategies.telegram_desktop.sources import has_export
from maruvan_strategies.webarchive.draft import archive_project, stem_of
from maruvan_strategies.webarchive.sources import DamagedArchive, find_sources, kind_of

from .events import Hub
from .failures import ApiError, NotFound, failure_of
from .models import Failure, Import, Upload, UploadFile, Uploads

log = logging.getLogger(__name__)

STAGING = ".upload-"
OLD = 24 * 3600.0
"""Seconds after which a folder of a server that was killed is deleted. Another server of the same
storage may be working in a younger one."""
WAITS = 3600.0
"""Seconds that a file waits for the page to import it: the page may be closed."""
KEPT = 1000
KEPT_IMPORTS = 20
MAX_FILES = 500
"""Files of one drop: more of them are a folder, which `maruvan import` takes."""
CHUNK = 1 << 20
MAX_LIST = 64 * 1024 * 1024
"""Bytes of a list of links, which is read into memory. Bookmarks have the icons of the sites."""
LISTS = (".txt", ".csv", ".html", ".htm")
PACKAGES = (".zip",)
TELL_EVERY = 0.5
"""Seconds between two events of an import."""
TAKEN = (
    "lists of links (.txt, .csv, .html), web archives (.warc, .warc.gz, .warc.xz, .wacz) and "
    "packages of `maruvan export --format bagit` (.zip) can be dropped; `maruvan import` takes "
    "folders and the exports of other programs too"
)

Kind = Literal["links", "archive", "package"]


class Content(Protocol):
    """The body of a request while it comes."""

    length: int

    def read(self) -> bytes:
        """Some of it, and nothing after its end."""


class _Stopped(Exception):
    """The user, or the end of the server, stopped an import."""


@dataclass
class _File:
    upload_id: str
    name: str
    bytes: int
    kind: Kind | None
    state: Literal["waiting", "receiving", "ready", "failed", "used"] = "waiting"
    error: Failure | None = None
    links: list[str] | None = None
    folder: Path | None = None
    """Its own, while the file is here."""
    touched: float = field(default_factory=time.monotonic)

    @property
    def path(self) -> Path:
        assert self.folder is not None
        return self.folder / self.name

    def fail(self, failure: Failure) -> None:
        self.state, self.error = "failed", failure


@dataclass
class _Item:
    """One project or one package of an import."""

    files: list[_File]
    kind: Kind
    state: Literal["waiting", "running", "done", "failed", "cancelled"] = "waiting"
    phase: Literal["copying", "checking"] | None = None
    done: int = 0
    total: int = 0
    error: Failure | None = None
    project_id: str | None = None
    new_project: bool = False
    present: bool = False
    capture_id: str | None = None
    job_id: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Import:
    import_id: str
    items: list[_Item]
    running: bool = True
    stopped: bool = False
    told: float = 0.0


_BAD = (InvalidPackage, InvalidProject, DamagedArchive, UsageError)
"""What an import raises for a file that it cannot use."""
_SHOWN = (
    "kind",
    "state",
    "phase",
    "done",
    "total",
    "error",
    "new_project",
    "present",
    "capture_id",
    "job_id",
    "warnings",
)
Start = Callable[[str, Path], str]
"""Queues a capture of a project and gives its job."""


class Drops:
    def __init__(self, storage: Storage, catalog: Catalog, watch: StorageWatch, hub: Hub) -> None:
        self.storage = storage
        self.catalog = catalog
        self.watch = watch
        self.hub = hub
        self._lock = threading.Lock()
        self._files: OrderedDict[str, _File] = OrderedDict()
        self._imports: OrderedDict[str, _Import] = OrderedDict()
        self._turn = threading.Lock()
        """One import at a time: they all read and write the same disk."""
        self._threads: list[threading.Thread] = []
        self._closed = False
        roots = {str(storage.root), str(storage.root.resolve())}
        self._places = re.compile(
            f"(?:{'|'.join(re.escape(root) for root in sorted(roots, key=len, reverse=True))})"
            rf"[/\\]{re.escape(STAGING)}[^/\\]+[/\\](?:{re.escape(DROPPED)}([/\\]|(?=\s|$)))?"
        )

    def open(self) -> None:
        """Delete what a server that was killed left behind."""
        for folder in self.storage.root.glob(f"{STAGING}*"):
            with contextlib.suppress(OSError):
                if time.time() - folder.stat().st_mtime > OLD:
                    delete_tree(folder)

    def close(self) -> None:
        self._closed = True
        with self._lock:
            imports, files = list(self._imports.values()), list(self._files.values())
        for one in imports:
            one.stopped = True
        for thread in self._threads:
            thread.join(timeout=60)
        for file in files:
            self._clear(file)

    # --- the files ---------------------------------------------------------------------

    def announce(self, files: Sequence[UploadFile]) -> Uploads:
        """Say what each file is for, and whether all of them fit on the disk."""
        _count(files)
        self._forget_old()
        found = [self._announced(one) for one in files]
        with self._lock:
            for file in found:
                self._files[file.upload_id] = file
            while len(self._files) > KEPT:
                old = next((k for k, one in self._files.items() if one.folder is None), None)
                if old is None:
                    break
                del self._files[old]
        # the copy and what the capture or the package takes are on the disk at the same time
        needed = 2 * sum(one.bytes for one in found if one.kind in ("archive", "package"))
        space = disk_space(self.storage.root)
        return Uploads(
            files=[_document(one) for one in found],
            needed=needed,
            free=max(0, space.usable),
            fits=needed <= space.usable or needed == 0,
        )

    def _announced(self, given: UploadFile) -> _File:
        name = safe_filename(given.name)
        kind = _kind_of(name)
        file = _File(f"upl_{new_ulid()}", name, given.bytes, kind)
        if kind is None:
            file.fail(Failure(code="unknown_file", message=f"{name}: {TAKEN}"))
        elif given.bytes == 0:
            file.fail(Failure(code="empty_file", message=f"{name} is empty"))
        elif kind == "links" and given.bytes > MAX_LIST:
            message = f"{name}: a list of links has at most {MAX_LIST} bytes"
            file.fail(Failure(code="bad_list", message=message))
        return file

    def receive(self, upload_id: str, content: Content) -> Upload:
        """Take the content of a file. A list is read at once and not kept."""
        file = self._file(upload_id)
        with self._lock:
            if file.state != "waiting":
                raise ApiError(409, "conflict", f"{file.name} is {file.state}: name it again")
            if content.length != file.bytes:
                message = f"{file.name} has {file.bytes} bytes, and {content.length} come"
                raise ApiError(422, "file_changed", message)
            file.state, file.touched = "receiving", time.monotonic()
        try:
            space = disk_space(self.storage.root)
            if file.bytes > space.usable:
                raise _no_space(file.name)
            file.folder = Path(tempfile.mkdtemp(prefix=STAGING, dir=self.storage.root))
            with file.path.open("xb") as out:
                while data := content.read():
                    if self._closed or file.state != "receiving":
                        raise ConnectionAbortedError("nobody waits for the file any more")
                    out.write(data)
                    file.touched = time.monotonic()
        except BaseException as exc:
            self._clear(file)
            if file.state == "receiving":
                file.state = "waiting"  # the page may send it once more
            if isinstance(exc, ConnectionError | TimeoutError) or not isinstance(exc, OSError):
                raise
            problem = self.watch.problem()
            if problem is not None:
                raise problem from None
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise _no_space(file.name) from None
            raise
        if file.kind == "links":
            self._read_list(file)
            return _document(file)
        with self._lock:
            wanted = file.state == "receiving"  # the user may have left it out just now
            if wanted:
                file.state = "ready"
        if not wanted:
            self._clear(file)
        return _document(file)

    def _read_list(self, file: _File) -> None:
        try:
            file.links = [link.url for link in read_links(file.path)]
            file.state = "used"
            if not file.links:
                file.fail(Failure(code="no_links", message=f"{file.name} has no links"))
        except UsageError as exc:
            file.fail(Failure(code="bad_list", message=self._named(str(exc))))
        finally:
            self._clear(file)

    def remove(self, upload_id: str) -> Upload:
        """Forget a file that was not imported."""
        file = self._file(upload_id)
        with self._lock:
            coming, mine = file.state == "receiving", file.state != "used"
            if mine:  # an import has the others
                file.state = "used"
                del self._files[upload_id]
        if mine and not coming:  # what still comes is deleted by the request that brings it
            self._clear(file)
        return _document(file)

    def _file(self, upload_id: str) -> _File:
        with self._lock:
            file = self._files.get(upload_id)
        if file is None:
            raise NotFound(f"no file {upload_id!r}: drop it again")
        return file

    def _forget_old(self) -> None:
        now = time.monotonic()
        with self._lock:
            old = [
                one
                for one in self._files.values()
                if one.state in ("waiting", "ready", "failed") and now - one.touched > WAITS
            ]
            for one in old:
                del self._files[one.upload_id]
        for one in old:
            self._clear(one)

    def _clear(self, file: _File) -> None:
        folder, file.folder = file.folder, None
        if folder is not None:
            try:
                delete_tree(folder)
            except OSError as exc:
                log.warning("a dropped file stays in the storage: %s", exc)

    # --- the import --------------------------------------------------------------------

    def start(self, upload_ids: Sequence[str], *, together: bool, run: Start) -> Import:
        """Import files that are here: each web archive as a project of its own, or all of them
        as one, and each package into its project."""
        _count(upload_ids)
        files = [self._file(one) for one in dict.fromkeys(upload_ids)]
        with self._lock:
            for file in files:
                if file.state != "ready":
                    message = f"{file.name} is {file.state}: only a file that is here is imported"
                    raise ApiError(409, "conflict", message)
            for file in files:
                file.state = "used"
        for file in files:
            if file.kind == "package" and find_sources(file.path):
                file.kind = "archive"  # a WACZ that is called .zip
        archives = [one for one in files if one.kind == "archive"]
        groups = [archives] if together and archives else [[one] for one in archives]
        items = [_Item(group, "archive") for group in groups]
        items += [_Item([one], "package") for one in files if one.kind == "package"]
        for item in items:
            item.total = sum(one.bytes for one in item.files)
        work = _Import(f"imp_{new_ulid()}", items)
        with self._lock:
            self._imports[work.import_id] = work
            while len(self._imports) > KEPT_IMPORTS:
                old = next((k for k, one in self._imports.items() if not one.running), None)
                if old is None:
                    break
                del self._imports[old]
            self._threads = [one for one in self._threads if one.is_alive()]
        thread = threading.Thread(
            target=self._work, args=(work, run), name="maruvan-import", daemon=True
        )
        self._threads.append(thread)
        thread.start()
        return self._import_document(work)

    def get(self, import_id: str) -> Import:
        return self._import_document(self._import(import_id))

    def cancel(self, import_id: str) -> Import:
        """Stop an import. What is imported already stays."""
        work = self._import(import_id)
        work.stopped = True
        return self._import_document(work)

    def _import(self, import_id: str) -> _Import:
        with self._lock:
            work = self._imports.get(import_id)
        if work is None:
            raise NotFound(f"no import {import_id!r}")
        return work

    def _import_document(self, work: _Import) -> Import:
        # before the items: an import that ends meanwhile must not look done with an item that runs
        state = "running" if work.running else "done"
        items = [
            {
                **{name: getattr(item, name) for name in _SHOWN},
                "names": [one.name for one in item.files],
                "project": (item.project_id and find_listed(self.catalog, item.project_id)) or None,
            }
            for item in work.items
        ]
        return Import.model_validate({"import_id": work.import_id, "state": state, "items": items})

    def _work(self, work: _Import, run: Start) -> None:
        with self._turn:
            try:
                self._import_all(work, run)
            except Exception:
                log.error("an import broke off", exc_info=True)
            finally:
                for item in work.items:
                    if item.state in ("waiting", "running"):
                        item.state = "cancelled"
                    for file in item.files:
                        self._clear(file)
                work.running = False
                self._tell(work)

    def _import_all(self, work: _Import, run: Start) -> None:
        for item in work.items:
            if item.kind == "archive":
                self._do(work, item, lambda one: self._import_archive(one, run))
        # a new project is made from its newest capture
        packages = {item.files[0].path: item for item in work.items if item.kind == "package"}
        imported: list[tuple[Path, _Item]] = []
        for path in newest_first(list(packages)):
            item = packages[path]
            self._do(work, item, lambda one: imported.append(self._import_package(work, one)))
        for folder, item in imported:  # the captures before it may have come with it
            needed = chain_warning(folder) if chain_of(folder).missing else None
            if needed is not None:
                item.warnings.append(needed)
        changed = {folder.parent.parent: item for folder, item in imported if not item.present}
        for project_dir, item in changed.items():
            try:
                record_changes(self.catalog, self.storage.root, project_dir)
            except Exception as exc:  # the next run of the project does it
                log.warning("the captures of %s were not compared: %s", project_dir.name, exc)
                continue
            told = {"project_id": item.project_id, "capture_id": item.capture_id}
            self.hub.emit("capture.compared", told)

    def _do(self, work: _Import, item: _Item, how: Callable[[_Item], None]) -> None:
        if work.stopped:
            return
        item.state = "running"
        self._tell(work)
        try:
            how(item)
        except _Stopped:
            item.state = "cancelled"
        except Exception as exc:
            item.state, item.error = "failed", self._failure(item, exc)
        else:
            item.state = "done"
        finally:
            item.phase = None
            for file in item.files:  # the room is needed for the next one
                self._clear(file)
        self._tell(work)

    def _import_archive(self, item: _Item, run: Start) -> None:
        """Make a project from web archives and queue its capture."""
        strategies = _strategies()
        called = _common_name([one.name for one in item.files]) if len(item.files) > 1 else None
        with tempfile.TemporaryDirectory(prefix=STAGING, dir=self.storage.root) as staging:
            folder = Path(staging) / DROPPED
            folder.mkdir()
            for file in item.files:
                os.replace(file.path, _free_place(folder, file.name))
            (only, *more) = sorted(folder.iterdir())
            text = archive_project(
                folder if more else only,
                called=called,
                target_path=DROPPED if more else f"{DROPPED}/{only.name}",
                made_by="maruvan serve",
            )
            name = str(parse_project_text(text).data["name"])
            if self.storage.project_dir(DEFAULT_COLLECTION, name).exists():
                name = free_name(self.storage, DEFAULT_COLLECTION, name)
            while True:
                try:
                    stored = store_project(
                        self.storage, merge_patch(text, {"name": name}), strategies
                    )
                    break
                except ConflictError:  # a former name, or one that another program just took
                    name = free_name(self.storage, DEFAULT_COLLECTION, name)
            registered = stored.registered
            try:
                os.replace(folder, registered.directory / DROPPED)
            except OSError:
                delete_tree(registered.directory)  # made a moment ago, and nothing is in it
                raise
        item.project_id, item.new_project = registered.id, True
        sync_project(self.catalog, self.storage.root, registered.directory)
        self.hub.emit("project.updated", {"project_id": registered.id})
        item.job_id = run(registered.id, registered.directory)

    def _import_package(self, work: _Import, item: _Item) -> tuple[Path, _Item]:
        path = item.files[0].path
        if has_export(path):
            message = f"{path.name} is an export of Telegram Desktop: `maruvan import` takes it"
            raise ApiError(422, "unknown_file", message)

        def watch(phase: Literal["copying", "checking"], done: int, total: int) -> None:
            if work.stopped:
                raise _Stopped
            item.phase, item.done, item.total = phase, done, total
            if time.monotonic() - work.told >= TELL_EVERY:
                self._tell(work)

        done = import_package(self.storage, path, _strategies(), watch=watch)
        item.project_id, item.capture_id = done.project_id, done.capture_id
        item.new_project, item.present = done.new_project, done.present
        item.done = item.total  # the check counts the payload alone
        item.warnings = [self._named(one) for one in done.warnings]
        project_dir = done.directory.parent.parent
        sync_project(self.catalog, self.storage.root, project_dir)
        if not done.present:
            self.hub.emit("project.updated", {"project_id": done.project_id})
        return done.directory, item

    def _failure(self, item: _Item, exc: Exception) -> Failure:
        problem = self.watch.problem() if isinstance(exc, OSError) else None
        if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
            exc = _no_space(item.files[0].name)
        failure = failure_of(problem or exc)[1]
        if isinstance(exc, NoSpace):
            failure.code = "no_space"
        elif isinstance(exc, _BAD):
            failure.code = "bad_file"
        failure.message = self._named(failure.message)
        return failure

    def _named(self, message: str) -> str:
        """A message without the folder that the file was copied to: the user knows its name."""
        return self._places.sub(lambda m: "" if m[0][-1] in "/\\" else "the archive", message)

    def _tell(self, work: _Import) -> None:
        work.told = time.monotonic()
        state = "running" if work.running else "done"
        self.hub.emit("import.updated", {"import_id": work.import_id, "state": state})


def _kind_of(name: str) -> Kind | None:
    """What a file is for by its name: nobody wants to wait for the copy of a film to hear that
    it is none of these."""
    if kind_of(Path(name)) in ("warc", "wacz"):
        return "archive"
    ending = Path(name).suffix.lower()
    return "links" if ending in LISTS else "package" if ending in PACKAGES else None


def _count(files: Sequence[object]) -> None:
    if len(files) > MAX_FILES:
        message = f"{len(files)} files, and at most {MAX_FILES} are imported together"
        raise ApiError(422, "too_many_files", message)


def _no_space(name: str) -> ApiError:
    return ApiError(507, "no_space", f"there is not enough free space for {name} on the disk")


def _common_name(names: Sequence[str]) -> str:
    """What several files of one crawl are called: the beginning that all of them share."""
    stems = [stem_of(name) for name in names]
    first, last = min(stems), max(stems)  # what these two share, all of them do
    if first == last:
        return first
    pairs = enumerate(zip(first, last, strict=False))
    same = next((n for n, (a, b) in pairs if a != b), len(first))
    shared = first[:same].rstrip(" ._-0123456789")
    return shared if len(shared) >= 3 else stems[0]


def _free_place(folder: Path, name: str) -> Path:
    """Two files of the same name may come from two folders."""
    place, number = folder / name, 2
    while place.exists():
        place = folder / f"{number}-{name}"
        number += 1
    return place


def _document(file: _File) -> Upload:
    return Upload(
        upload_id=file.upload_id,
        name=file.name,
        bytes=file.bytes,
        kind=file.kind,
        state=file.state,
        error=file.error,
        links=file.links,
    )


def _strategies() -> dict[str, Any]:
    return {entry.strategy.id: entry.strategy for entry in discover_strategies()}
