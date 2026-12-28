"""Moving a storage to another folder or disk: ``maruvan storage move`` (FR-STO-14).

On the same disk the folder is renamed. To another disk every file is copied, read back and
compared by SHA-256; the old folder is deleted only after the whole copy is there and in
use. An interrupted copy changes nothing in the old storage, and the same command goes on
with it: files that are there with the same size and time are not copied again.

Both folders hold :data:`~maruvan_core.location.MOVING` meanwhile, so no command uses them;
a move does not start while a job runs in the storage.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import socket
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .catalog import Catalog, held_jobs, move_targets
from .catalog.db import CATALOG_FILE
from .diskspace import disk_space, gigabytes
from .errors import ConflictError, MaruvanError, UsageError
from .events import Emitter, utc_now
from .location import (
    MARKER,
    MOVING,
    absolute,
    is_empty,
    is_storage,
    mark_storage,
    move_runs,
    moving_record,
    of_the_system,
    require_storage,
    same,
    write_json,
)
from .package import fsync_dir, fsync_file, sha256_file
from .settings import set_storage_setting
from .sharing import SharedFiles, can_share
from .storage import configured_storage_root, lock_holder, pid_alive
from .trash import folder_size, remove_tree
from .verify import PAYLOAD_MANIFEST, payload_checksums

PART = ".maruvan-part"
"""Ends the name of a file that is being copied."""
_CHUNK = 1024 * 1024
_TIME_STEP = 2.0
"""Seconds: FAT keeps the time of a file in steps of two."""


@dataclass(frozen=True)
class MovePlan:
    source: Path
    target: Path
    files: int
    bytes: int
    same_disk: bool
    continues: bool
    """The target holds an interrupted copy of this storage."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "from": str(self.source),
            "to": str(self.target),
            "files": self.files,
            "bytes": self.bytes,
            "same_disk": self.same_disk,
            "continues": self.continues,
        }


@dataclass(frozen=True)
class MoveResult:
    plan: MovePlan
    copied: bool
    """False when the folder was renamed."""
    kept: bool
    """The old folder is still there, as asked."""
    config: Path | None
    """The settings file that names the new folder now; None when the moved storage was not
    the one Maruvan uses without ``--storage`` and ``MARUVAN_STORAGE``."""
    leftover: str | None
    """Why some of the old folder could not be deleted, if so."""

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.plan.to_dict(),
            "copied": self.copied,
            "kept": self.kept,
            "config": None if self.config is None else str(self.config),
            "leftover": self.leftover,
        }


def plan_move(source: Path, target: Path) -> MovePlan:
    """Check that the storage can move there and count what moves; changes nothing."""
    source, target = absolute(source), absolute(target)
    require_storage(source)
    if not is_storage(source):
        raise UsageError(f"no storage at {source}: there is nothing to move")
    old, new = source.resolve(), target.resolve()
    if old == new or old in new.parents or new in old.parents:
        raise UsageError(f"cannot move {source} to {target}: one of them is inside the other")
    record = moving_record(target)
    continues = record is not None and record.get("from") == str(old)
    if continues and record is not None and record.get("pid") != os.getpid() and move_runs(record):
        raise ConflictError(f"process {record.get('pid')} is moving the storage to {target} now")
    if not continues and not is_empty(target):
        raise ConflictError(f"{target} is not empty: choose a new or empty folder")
    size, files = folder_size(source)
    place = disk_space(target).path
    same_disk = os.stat(place).st_dev == os.stat(source).st_dev
    return MovePlan(source, target, files, size, same_disk, continues)


def move_storage(
    plan: MovePlan, *, keep_old: bool = False, events: Emitter | None = None
) -> MoveResult:
    """Move the storage of ``plan``; the setting follows it when it named the old folder."""
    source, target = plan.source, plan.target
    old = source.resolve()
    follows = same(source, configured_storage_root())
    with _held(source, target):
        _refuse_busy(source)
        renamed = not keep_old and not plan.continues and _rename(source, target)
        if not renamed:
            _copy(plan, old, events or Emitter())
        if (target / CATALOG_FILE).is_file():
            with Catalog.open(target) as catalog:
                move_targets(catalog, old, target.resolve())
        if not (target / MARKER).is_file():
            mark_storage(target)
        (target / MOVING).unlink(missing_ok=True)
        config: Path | None = None
        if follows:
            try:
                config = set_storage_setting(target)
            except MaruvanError as exc:
                raise MaruvanError(
                    f"the storage is in {target} now, but {exc}; run `maruvan storage use {target}`"
                ) from None
        leftover = None if renamed or keep_old else _delete(source)
    return MoveResult(plan, not renamed, keep_old, config, leftover)


@contextmanager
def _held(source: Path, target: Path) -> Iterator[None]:
    """Keep other processes out of the storage while it moves."""
    path = source / MOVING
    try:
        write_json(path, _record("source", source.resolve(), target))
    except OSError as exc:
        raise MaruvanError(f"cannot write to {source}: {exc.strerror or exc}") from None
    try:
        yield
    finally:
        with contextlib.suppress(OSError):  # gone with the old folder
            path.unlink(missing_ok=True)


def _record(role: str, source: Path, target: Path) -> dict[str, Any]:
    return {
        "role": role,
        "from": str(source),
        "to": str(target),
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "started_at": utc_now(),
    }


def _refuse_busy(source: Path) -> None:
    """A move with a job in the storage would tear its capture apart."""
    catalog = Catalog.open_existing(source)
    if catalog is not None:
        with catalog:
            running = held_jobs(catalog)
        if running:
            raise ConflictError(
                f"jobs run in the storage: {', '.join(running)}; wait for them, or stop them "
                "with `maruvan jobs cancel` and close the MCP server that queued them"
            )
    for lock in (source / "collections").glob("*/projects/*/.lock"):
        # a run that the catalog could not record
        try:
            pid, _ = lock_holder(lock)
        except OSError:
            continue
        if not lock.exists():
            continue  # it has just ended
        if pid is None or pid_alive(pid):
            raise ConflictError(
                f"a run works in {lock.parent} (pid {pid or '?'}); wait for it, or delete "
                f"{lock} if no run is active"
            )


def _rename(source: Path, target: Path) -> bool:
    """Rename the folder; False when it has to be copied: another disk, or a folder that the
    system does not let go."""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_dir():
            (target / ".DS_Store").unlink(missing_ok=True)
            target.rmdir()  # Windows does not rename onto a folder, even an empty one
        os.rename(source, target)
    except OSError:
        return False
    return True


def _copy(plan: MovePlan, old: Path, events: Emitter) -> None:
    source, target = plan.source, plan.target
    space = disk_space(target)
    there = folder_size(target)[0] if plan.continues else 0
    needed = plan.bytes
    if space.free + there < needed and can_share(space.path):
        with contextlib.suppress(sqlite3.Error):  # no room for a temporary file
            needed -= _repeated(source)
    if space.free + there < needed:
        raise MaruvanError(
            f"the disk of {target} has {gigabytes(space.free)} free, the storage needs "
            f"{gigabytes(needed)}: free some space or choose another disk"
        )
    shared = SharedFiles()  # FR-STO-07: what several captures have is one file there too
    package, listed = source, dict[str, str]()
    current = target
    done = size = 0
    try:
        target.mkdir(parents=True, exist_ok=True)
        write_json(target / MOVING, _record("target", old, target))
        for folder, folders, names in os.walk(source, onerror=_raise):
            folders.sort()  # the captures of a project from the first one on
            here = target / Path(folder).relative_to(source)
            if PAYLOAD_MANIFEST in names:
                package, listed = Path(folder), dict(payload_checksums(Path(folder)))
            if here == target:
                # the root may be the root of a disk, with files of the system
                folders[:] = [name for name in folders if not of_the_system(name)]
                names = [name for name in names if name != MOVING and not of_the_system(name)]
            links = [name for name in folders if (Path(folder) / name).is_symlink()]
            expected = {*folders, *names}
            here.mkdir(exist_ok=True)
            for name in os.listdir(here):
                # left by an interrupted copy, and not in the storage any more
                ours = here != target or not (name == MOVING or of_the_system(name))
                if ours and name not in expected:
                    _remove(here / name)
            for name in sorted([*links, *names]):
                current = Path(folder) / name
                sha256 = None
                if current.is_relative_to(package):
                    sha256 = listed.get(current.relative_to(package).as_posix())
                size += _copy_file(current, here / name, shared, sha256)
                if sha256 is not None:
                    with contextlib.suppress(sqlite3.Error):
                        shared.add(here, name, sha256)
                done += 1
                events.progress(
                    "move",
                    done=done,
                    total=plan.files,
                    bytes_=size,
                    current=current.relative_to(source).as_posix(),
                )
            with contextlib.suppress(OSError):
                shutil.copymode(folder, here)
            fsync_dir(here)
    except OSError as exc:
        raise MaruvanError(
            f"cannot copy {current}: {exc.strerror or exc}; {source} is unchanged and still in "
            "use; run the same command again to go on"
        ) from None


def _repeated(source: Path) -> int:
    """The bytes of the files that another package of the storage has too."""
    seen, found = SharedFiles(), 0
    for folder, folders, names in os.walk(source):
        if PAYLOAD_MANIFEST not in names:
            continue
        folders.clear()  # a package has no other one in it
        for path, sha256 in payload_checksums(Path(folder)):
            try:
                size = (Path(folder) / path).stat().st_size
            except OSError:
                continue  # a damaged package moves as it is
            if seen.find(sha256, size) is None:
                seen.add(Path(folder), path, sha256)
            else:
                found += size
    return found


def _copy_file(
    source: Path, target: Path, shared: SharedFiles | None = None, sha256: str | None = None
) -> int:
    """Copy one file and check the copy; returns its size. A file with the ``sha256`` of one
    that is there already shares its space."""
    if source.is_symlink():
        if target.is_symlink():
            target.unlink()
        os.symlink(os.readlink(source), target)
        return 0
    info = source.stat()
    if not stat.S_ISREG(info.st_mode):
        return 0  # a socket or a pipe has nothing to copy
    if target.is_file():
        copied = target.stat()
        if copied.st_size == info.st_size and abs(copied.st_mtime - info.st_mtime) <= _TIME_STEP:
            return info.st_size  # it got its name after it was checked
        _remove(target)
    part = target.with_name(target.name + PART)
    if shared is not None and sha256 is not None and shared.make(source, part, sha256):
        fsync_file(part)
        os.replace(part, target)
        return info.st_size
    digest = hashlib.sha256()
    with source.open("rb") as reader, part.open("wb") as writer:
        while chunk := reader.read(_CHUNK):
            digest.update(chunk)
            writer.write(chunk)
        writer.flush()
        os.fsync(writer.fileno())
    if sha256_file(part) != digest.hexdigest():
        part.unlink()
        raise OSError(None, "the copy differs from the file")
    os.utime(part, ns=(info.st_atime_ns, info.st_mtime_ns))
    with contextlib.suppress(OSError):  # a file system without permissions
        shutil.copymode(source, part)
    os.replace(part, target)
    return info.st_size


def _delete(source: Path) -> str | None:
    """Delete the old storage; the folder itself stays when it is the root of a disk."""
    try:
        for name in sorted(os.listdir(source), key=lambda name: name == MOVING):
            if name == ".DS_Store" or not of_the_system(name):
                _remove(source / name)
    except (OSError, MaruvanError) as exc:
        return str(exc)
    with contextlib.suppress(OSError):
        source.rmdir()
    return None


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        remove_tree(path)
        return
    if os.name == "nt" and not path.is_symlink():
        path.chmod(0o600)  # Windows does not delete a read-only file
    path.unlink(missing_ok=True)  # macOS deletes a ``._`` file with the file it belongs to


def _raise(exc: OSError) -> None:
    raise exc
