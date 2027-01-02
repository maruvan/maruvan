"""What the storage takes on the disk, by project and by kind of data (FR-STO-10, ADR-0070).

The size of a capture is that of its files, as the catalog has it. This is another number: the
blocks on the disk. Captures of a project share the files that did not change (FR-STO-07), and a
file that several captures have counts once here, for the one that is met first. Projects are
looked at before the trash, so what counts for the trash is what emptying it gives back.

Nothing is written, and nothing in the packages is opened: the file system says all of it.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import os
import stat
import struct
import sys
from collections.abc import Callable, Hashable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .diskspace import DiskSpace, disk_space
from .events import utc_now
from .file_types import BY_EXTENSION, extension_of
from .location import StorageWatch
from .package import UNFINISHED
from .storage import Storage, read_id
from .trash import PROJECT_FILE, TRASH

Part = Literal["captures", "trash", "derived", "catalog", "other"]
PARTS: dict[Part, tuple[str, ...]] = {
    "captures": ("collections",),
    "trash": (TRASH,),
    "derived": ("search", "history", "normalized"),
    "catalog": ("backups", "jobs"),
    "other": (),
}
"""The folders of a storage. ``derived`` is what Maruvan can make again from the captures: the
search index, what changed between captures, entities built again."""
CATALOG_FILE = "maruvan.db"
"""Also with ``-wal`` and ``-shm`` behind it: a part of ``catalog``."""

Kind = Literal["web", "video", "audio", "image", "document", "archive", "data", "other"]
KINDS: tuple[Kind, ...] = (
    "web", "video", "audio", "image", "document", "archive", "data", "other",
)  # fmt: skip
"""What the files of projects are. ``web`` is recorded traffic: pages with all that they load, in
WARC, and the answers of an API. ``data`` is what describes the rest: entities, lists, manifests,
logs."""
_WEB = ("web", "api")
_FILES = ("files", "media", "screenshots")
"""Folders of ``data/`` with files of the source and pictures: their names say what they are."""
_RAW = "raw"
_WEB_ENDINGS = (".warc", ".warc.gz", ".warc.xz", ".wacz")
_KIND_OF_TYPE: dict[str, Kind] = {
    "image": "image",
    "video": "video",
    "audio": "audio",
    "pdf": "document",
    "document": "document",
    "table": "document",
    "slides": "document",
    "text": "document",
    "archive": "archive",
}
TELL_EVERY = 500
"""Files between two calls of ``progress`` and ``stop``."""


@dataclass
class Amount:
    bytes: int = 0
    files: int = 0

    def add(self, size: int) -> None:
        self.bytes += size
        self.files += 1

    def to_dict(self) -> dict[str, Any]:
        return {"bytes": self.bytes, "files": self.files}


@dataclass
class ProjectUsage(Amount):
    collection: str = ""
    name: str = ""
    project_id: str | None = None
    unfinished: int = 0
    """Bytes of captures that were interrupted, a part of ``bytes``."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "collection": self.collection,
            "name": self.name,
            "project_id": self.project_id,
            **super().to_dict(),
            "unfinished": self.unfinished,
        }


@dataclass
class Usage:
    root: Path
    disk: DiskSpace
    counted_at: str = ""
    total: Amount = field(default_factory=Amount)
    shared: int = 0
    """Bytes that the files would take more if captures did not share them."""
    unread: int = 0
    """Files and folders that the system did not let Maruvan look at."""
    parts: dict[Part, Amount] = field(default_factory=lambda: {part: Amount() for part in PARTS})
    kinds: dict[Kind, Amount] = field(default_factory=lambda: {kind: Amount() for kind in KINDS})
    """Of the part ``captures``."""
    collections: dict[str, Amount] = field(default_factory=dict)
    projects: list[ProjectUsage] = field(default_factory=list)
    """The largest first."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "storage": str(self.root),
            "counted_at": self.counted_at,
            **self.total.to_dict(),
            "shared": self.shared,
            "unread": self.unread,
            "disk": {
                "free": self.disk.free,
                "total": self.disk.total,
                "reserve": self.disk.reserve,
            },
            "parts": [{"part": name, **one.to_dict()} for name, one in self.parts.items()],
            "kinds": [{"kind": name, **one.to_dict()} for name, one in self.kinds.items()],
            "collections": [
                {"name": name, **one.to_dict()}
                for name, one in sorted(
                    self.collections.items(), key=lambda item: (-item[1].bytes, item[0])
                )
            ],
            "projects": [project.to_dict() for project in self.projects],
        }


class _Stopped(Exception):
    pass


def measure(
    storage: Storage,
    *,
    progress: Callable[[int], None] | None = None,
    stop: Callable[[], bool] | None = None,
) -> Usage | None:
    """Count all files of the storage. ``progress`` gets the number of files so far; None when
    ``stop`` said so. A storage whose disk goes away meanwhile raises ``StorageUnavailable``."""
    watch = StorageWatch(storage.root)
    if (problem := watch.problem()) is not None:
        raise problem
    with contextlib.suppress(_Stopped):
        usage = _Count(storage.root, progress, stop).run()
        if (problem := watch.problem()) is not None:
            raise problem  # half of a storage would look like a small one
        return usage
    return None


class _Count:
    def __init__(
        self,
        root: Path,
        progress: Callable[[int], None] | None,
        stop: Callable[[], bool] | None,
    ) -> None:
        self.usage = Usage(root, disk_space(root))
        self.progress = progress
        self.stop = stop
        self.places = _Places()

    def run(self) -> Usage:
        usage = self.usage
        tops = {path.name: path for path in self._entries(usage.root)}
        collections = tops.pop("collections", None)
        if collections is not None:
            for folder in self._entries(collections):
                if _is_folder(folder):
                    self._collection(folder)
                    continue
                for _, size in self._files(folder):
                    usage.parts["other"].add(size)
        for name in sorted(tops, key=lambda name: name != TRASH):
            part = _part_of(name)
            for _, size in self._files(tops[name]):
                usage.parts[part].add(size)
        usage.projects.sort(key=lambda one: (-one.bytes, one.collection, one.name))
        usage.counted_at = utc_now()
        return usage

    def _collection(self, folder: Path) -> None:
        amount = self.usage.collections[folder.name] = Amount()
        for entry in self._entries(folder):
            if entry.name != "projects" or not _is_folder(entry):
                for _, size in self._files(entry):
                    self._captured("data", size, amount)
                continue
            for path in self._entries(entry):
                if not _is_folder(path):
                    for _, size in self._files(path):
                        self._captured("data", size, amount)
                    continue
                project = ProjectUsage(
                    collection=folder.name, name=path.name, project_id=_id_of(path)
                )
                self.usage.projects.append(project)
                for parts, size in self._files(path):
                    self._captured(kind_of(parts), size, amount, project)
                    if parts[0] == "captures" and parts[1:2] and parts[1].endswith(UNFINISHED):
                        project.unfinished += size

    def _captured(self, kind: Kind, size: int, *more: Amount) -> None:
        for amount in (self.usage.parts["captures"], self.usage.kinds[kind], *more):
            amount.add(size)

    def _files(self, top: Path) -> Iterator[tuple[tuple[str, ...], int]]:
        """The files of a folder, or the file itself: the parts of the path below ``top`` and the
        bytes that no file before had. Links are not followed."""
        waiting: list[tuple[str, tuple[str, ...]]] = []
        try:
            info = top.lstat()
        except OSError as exc:
            self._lost(exc)
            return
        if stat.S_ISDIR(info.st_mode):
            waiting.append((str(top), ()))
        else:
            yield (top.name,), self._size(str(top), info)
        while waiting:
            folder, parts = waiting.pop()
            try:
                with os.scandir(folder) as found:
                    entries = list(found)
            except OSError as exc:
                self._lost(exc)
                continue
            if parts == ("captures",):
                # the last one in is looked at first: a file that a whole capture has too is no
                # space that an interrupted one takes
                entries.sort(key=lambda entry: not entry.name.endswith(UNFINISHED))
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        waiting.append((entry.path, (*parts, entry.name)))
                        continue
                    # not entry.stat(): on Windows it does not say how many names a file has
                    size = self._size(entry.path, os.lstat(entry.path))
                except OSError as exc:
                    self._lost(exc)
                    continue
                yield (*parts, entry.name), size

    def _size(self, path: str, info: os.stat_result) -> int:
        total = self.usage.total
        if total.files % TELL_EVERY == 0:
            if self.stop is not None and self.stop():
                raise _Stopped
            if self.progress is not None:
                self.progress(total.files)
        size = on_disk(info)
        if self.places.taken(path, info):
            self.usage.shared += size
            size = 0
        total.add(size)
        return size

    def _entries(self, folder: Path) -> list[Path]:
        try:
            return sorted(folder.iterdir())
        except FileNotFoundError:
            return []
        except OSError as exc:
            self._lost(exc)
            return []

    def _lost(self, exc: OSError) -> None:
        """What was deleted while Maruvan counted takes no space any more."""
        if not isinstance(exc, FileNotFoundError):
            self.usage.unread += 1


def _is_folder(path: Path) -> bool:
    """A system puts files of its own beside the folders, such as ``.DS_Store`` or ``._name``. A
    link is no folder either: what it leads to may be on another disk."""
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def _part_of(name: str) -> Part:
    for part, names in PARTS.items():
        if name in names:
            return part
    return "catalog" if name.startswith(CATALOG_FILE) else "other"


def kind_of(parts: tuple[str, ...]) -> Kind:
    """What a file of a project is, by its path below the folder of the project."""
    if parts[0] != "captures" or len(parts) < 5 or parts[2] != "data":
        return "data"  # the project itself, manifests, the state of an unfinished capture
    top, name = parts[3], parts[-1].lower()
    if top in _WEB:
        return "web"
    if top not in (*_FILES, _RAW):
        return "data"
    if name.endswith(_WEB_ENDINGS):
        return "web"
    found = BY_EXTENSION.get(extension_of(name))
    if top == _RAW and found in (None, "text"):
        return "data"  # what a tool wrote down
    return "other" if found is None else _KIND_OF_TYPE[found]


def _id_of(project: Path) -> str | None:
    try:
        return read_id((project / PROJECT_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def on_disk(info: os.stat_result) -> int:
    """The bytes that a file takes; on Windows its size, as Python does not say more."""
    if sys.platform == "win32":
        return info.st_size
    return info.st_blocks * 512


class _Places:
    """The files that were met and may lie in one place with another."""

    def __init__(self) -> None:
        self._seen: set[Hashable] = set()
        self._without: set[int] = set()
        """Disks whose file system knows no clones."""

    def taken(self, path: str, info: os.stat_result) -> bool:
        """Whether a file that was met before has the same content in the same place."""
        if not info.st_size or not stat.S_ISREG(info.st_mode):
            return False
        place: Hashable | None = None
        if info.st_nlink > 1:
            place = ("link", info.st_dev, info.st_ino)
        elif info.st_dev not in self._without:
            try:
                clone = clone_id(path)
            except OSError:
                if not os.path.lexists(path) or not os.access(path, os.R_OK):
                    return False  # this file, not the disk
                self._without.add(info.st_dev)
                return False
            if clone is not None:
                place = ("clone", info.st_dev, clone)
        if place is None:
            return False
        if place in self._seen:
            return True
        self._seen.add(place)
        return False


_ATTR_BITS = 5
_RETURNED_ATTRS = 0x80000000
_CLONE_ID, _EXT_FLAGS = 0x00000100, 0x00000200
_MAY_SHARE = 0x00000001
_NO_FOLLOW, _EXTENDED = 0x00000001, 0x00000020
_ASKED = struct.pack("=HHIIIII", _ATTR_BITS, 0, _RETURNED_ATTRS, 0, 0, 0, _CLONE_ID | _EXT_FLAGS)
_ANSWER = struct.Struct("=I5IQQ")
"""The length, which attributes there are, the id and the flags (sys/attr.h)."""

_FIEMAP = 0xC020660B
_FIEMAP_HEAD = struct.Struct("=QQLLLL")
_FIEMAP_EXTENT = struct.Struct("=QQQQQLLLL")
_EXTENT_SHARED = 0x2000


@functools.cache
def _getattrlist() -> Callable[..., int]:
    function = ctypes.CDLL(None, use_errno=True).getattrlist
    function.argtypes = (
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_ulong,
    )
    return function


def clone_id(path: str) -> int | None:
    """The same number for files that were cloned from each other and not changed since; None for
    a file that shares nothing. ``OSError`` when the file system has no clones."""
    if sys.platform == "darwin":
        answer = ctypes.create_string_buffer(_ANSWER.size)
        if _getattrlist()(os.fsencode(path), _ASKED, answer, len(answer), _NO_FOLLOW | _EXTENDED):
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number), path)
        *_, there, clone, flags = _ANSWER.unpack(answer.raw)
        if there & (_CLONE_ID | _EXT_FLAGS) != _CLONE_ID | _EXT_FLAGS:
            raise OSError(0, "no clones here", path)
        return clone if flags & _MAY_SHARE else None
    if sys.platform == "linux":
        import fcntl

        asked = _FIEMAP_HEAD.pack(0, 2**64 - 1, 0, 0, 1, 0) + bytes(_FIEMAP_EXTENT.size)
        with open(path, "rb", buffering=0) as handle:
            found = fcntl.ioctl(handle, _FIEMAP, asked)
        if not _FIEMAP_HEAD.unpack_from(found)[3]:
            return None  # it is so small that it lies beside its name
        _, physical, _, _, _, flags, *_ = _FIEMAP_EXTENT.unpack_from(found, _FIEMAP_HEAD.size)
        return int(physical) if flags & _EXTENT_SHARED else None
    raise OSError(0, "no clones here", path)
