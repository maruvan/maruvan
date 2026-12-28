"""One place on the disk for a file that several captures have (FR-STO-07, ADR-0053).

Every capture is a whole package with all its files, but a file that an earlier capture of the
project has too takes no new space: the new one is made from it as a clone, which shares its
blocks (APFS, Btrfs, XFS), or as a hard link where the file system has no clones (ext4, NTFS).
Where it has neither, such as ExFAT, the file stays the copy that it is.

Nothing depends on the other capture: a package reads, moves and verifies as before, and what is
deleted takes nothing with it. The content of both files is compared byte by byte first, so a
damaged file is never given to another capture.

A clone is a file of its own: what is written into it changes nothing else. A hard link is the
same file under two names, so it is made only when the package is being closed and nobody writes
into it any more.
"""

from __future__ import annotations

import ctypes
import errno
import functools
import os
import sqlite3
import stat
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from .errors import UsageError
from .export import capture_dirs
from .verify import payload_checksums

SHARE_ENV = "MARUVAN_SHARE_FILES"
WAYS: dict[str, tuple[str, ...]] = {
    "auto": ("clone", "link"),
    "clone": ("clone",),
    "link": ("link",),
    "off": (),
}
"""The values of ``MARUVAN_SHARE_FILES`` and what each lets Maruvan do."""
MAX_FILES = 2_000_000
"""How many files of the earlier captures are looked at, those of the newest first: a file that
did not change is in the capture before this one."""
_CHUNK = 1 << 20
_UNSUPPORTED = {
    errno.ENOTSUP,
    errno.EOPNOTSUPP,
    errno.ENOSYS,
    errno.ENOTTY,
    errno.EINVAL,
    errno.EPERM,
    errno.EXDEV,
}
"""The file system, or the two together, cannot do it: the next file is not tried."""


def configured_ways() -> tuple[str, ...]:
    """What ``MARUVAN_SHARE_FILES`` allows."""
    value = os.environ.get(SHARE_ENV, "").strip().lower() or "auto"
    if value not in WAYS:
        raise UsageError(f"{SHARE_ENV}={value!r}: it can be {', '.join(WAYS)}")
    return WAYS[value]


@functools.cache
def _clonefile() -> Callable[[bytes, bytes, int], int]:
    function = ctypes.CDLL(None, use_errno=True).clonefile
    function.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32)
    return function


def _clone(source: Path, target: Path) -> None:
    """Make ``target`` a file that has the blocks of ``source`` until one of them is changed."""
    if sys.platform == "darwin":
        if _clonefile()(os.fsencode(source), os.fsencode(target), 0):
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number), str(target))
    elif sys.platform == "linux":
        import fcntl

        with source.open("rb") as reader, target.open("xb") as writer:
            fcntl.ioctl(writer.fileno(), fcntl.FICLONE, reader.fileno())
    else:
        raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP), str(target))


_MAKE: dict[str, Callable[[Path, Path], None]] = {"clone": _clone, "link": os.link}


class SharedFiles:
    """The files that captures have already, found by their SHA-256."""

    def __init__(self, captures: Iterable[Path] = (), ways: tuple[str, ...] | None = None) -> None:
        self._ways = list(configured_ways() if ways is None else ways)
        self._captures: Iterator[Path] = iter(captures)
        """Read when the first file is asked for."""
        self._db: sqlite3.Connection | None = None
        self._folders: list[Path] = []

    @classmethod
    def of_project(cls, project_dir: Path) -> SharedFiles | None:
        """The files of the finished captures of a project; ``None`` when nothing is shared,
        because the user does not want it. The caller holds the lock of the project."""
        ways = configured_ways()
        return cls(reversed(capture_dirs(project_dir)), ways) if ways else None

    def add(self, folder: Path, path: str, sha256: str) -> None:
        """A file ``folder / path``. The first one with a content stays the one that is used."""
        try:
            key = bytes.fromhex(sha256)
        except ValueError:
            return  # a damaged manifest
        if self._db is None:
            # a private file in the temporary folder, which goes with the connection
            self._db = sqlite3.connect("", isolation_level=None, check_same_thread=False)
            self._db.execute(
                "CREATE TABLE files (sha256 BLOB PRIMARY KEY, folder INTEGER, path TEXT) "
                "WITHOUT ROWID"
            )
            self._db.execute("BEGIN")  # never ended: nobody else reads it
        if not self._folders or self._folders[-1] != folder:
            self._folders.append(folder)
        self._db.execute(
            "INSERT OR IGNORE INTO files VALUES (?, ?, ?)",
            (key, len(self._folders) - 1, path),
        )

    def _read(self) -> None:
        count = 0
        for capture in self._captures:
            for path, sha256 in payload_checksums(capture):
                self.add(capture, path, sha256)
                count += 1
            if count >= MAX_FILES:
                break
        self._captures = iter(())

    def find(self, sha256: str, size: int) -> Path | None:
        """A file with this content, if it is still there with its size."""
        try:
            self._read()
            if self._db is None or not size:
                return None
            row = self._db.execute(
                "SELECT folder, path FROM files WHERE sha256 = ?", (bytes.fromhex(sha256),)
            ).fetchone()
        except (sqlite3.Error, ValueError):  # no room for the temporary file
            self._captures = iter(())
            return None
        if row is None:
            return None
        found = self._folders[row[0]] / row[1]
        try:
            info = found.lstat()
        except OSError:
            return None
        return found if stat.S_ISREG(info.st_mode) and info.st_size == size else None

    def make(self, like: Path, target: Path, sha256: str, *, only_clone: bool = False) -> bool:
        """Make ``target`` a file with the content, the time and the permissions of ``like`` that
        takes no space of its own. False, and no ``target``, when no other file has the same
        content or the file system cannot do it. A hard link has the time and the permissions
        of the file that was there first."""
        ways = [way for way in self._ways if way == "clone" or not only_clone]
        if not ways:
            return False
        try:
            info = like.stat()
            source = self.find(sha256, info.st_size)
            if source is None or not _same_content(like, source):
                return False
        except OSError:
            return False
        for way in ways:
            try:
                target.unlink(missing_ok=True)
                _MAKE[way](source, target)
                if way == "clone":
                    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
                    target.chmod(stat.S_IMODE(info.st_mode))
                return True
            except OSError as exc:
                if exc.errno in _UNSUPPORTED:
                    self._ways.remove(way)
                _drop(target)
        return False

    def share(self, path: Path, sha256: str, spare: Path, *, only_clone: bool = False) -> bool:
        """Put a file that takes no space of its own in the place of ``path``. ``spare`` is a
        name on the same disk outside the payload: a kill leaves the unfinished one there. The
        file stays as it is when nothing else has its content."""
        if not self.make(path, spare, sha256, only_clone=only_clone):
            return False
        try:
            os.replace(spare, path)
        except OSError:
            _drop(spare)
            return False
        return True


def share_package(package: Path, earlier: SharedFiles | None, spare: Path) -> None:
    """Share the files of a whole package that was just checked, before it gets its place."""
    if earlier is None:
        return
    for path, sha256 in list(payload_checksums(package)):
        earlier.share(package / path, sha256, spare)


def can_share(folder: Path) -> bool:
    """Whether files in ``folder`` can share their space; tried with small files."""
    try:
        with tempfile.TemporaryDirectory(prefix=".maruvan-share-", dir=folder) as name:
            there, new = Path(name) / "there", Path(name) / "new"
            for path in (there, new):
                path.write_bytes(b"maruvan")
            shared = SharedFiles()
            shared.add(there.parent, there.name, _SAMPLE)
            return shared.make(new, Path(name) / "shared", _SAMPLE)
    except OSError:
        return False


_SAMPLE = "00" * 32
"""Any key: the two files are compared all the same."""


def _same_content(one: Path, other: Path) -> bool:
    with one.open("rb") as left, other.open("rb") as right:
        if os.path.sameopenfile(left.fileno(), right.fileno()):
            return False  # one file already: there is nothing to win
        while True:
            chunk = left.read(_CHUNK)
            if chunk != right.read(_CHUNK):
                return False
            if not chunk:
                return True


def _drop(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return
