"""Where the storage is, and whether it is there (FR-STO-14).

``maruvan storage use DIR`` keeps the root folder in the settings file. Such a storage has
to be there: when its folder is missing, or the folder of an unmounted disk is empty, every
command that needs it stops with exit code 8 instead of starting an empty storage in the
wrong place. A storage is recognized by :data:`MARKER`, or by its projects or catalog.

A process that works with a storage for long (a run, ``maruvan worker``, the MCP server)
keeps a :class:`StorageWatch`: it knows what was there, however the storage was chosen.
"""

from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .catalog.db import CATALOG_FILE
from .errors import ConflictError, MaruvanError, StorageUnavailable, UsageError
from .events import utc_now
from .settings import set_storage_setting, settings_path, storage_setting
from .storage import builtin_storage_root, configured_storage_root, pid_alive

MARKER = "maruvan-storage.json"
"""Marks the root folder of a storage, also before the first capture."""
MOVING = "maruvan-moving.json"
"""In both folders while ``maruvan storage move`` copies one into the other."""
_OF_THE_SYSTEM = frozenset(
    {
        "lost+found",
        "System Volume Information",
        "$RECYCLE.BIN",
        ".DS_Store",
        ".DocumentRevisions-V100",
        ".Spotlight-V100",
        ".TemporaryItems",
        ".VolumeIcon.icns",
        ".apdisk",
        ".fseventsd",
    }
)


def _parts(root: Path) -> frozenset[str]:
    names = (MARKER, "collections", CATALOG_FILE)
    return frozenset(name for name in names if os.path.exists(root / name))


def is_storage(root: Path) -> bool:
    return bool(_parts(root))


def storage_problem(root: Path, *, seen: frozenset[str] = frozenset()) -> MaruvanError | None:
    """Why the storage at ``root`` cannot be used now, or None.

    A folder that does not exist is a problem only for the storage of the settings file;
    another is made by the first capture, as before. With ``seen``, the parts of a storage
    that was there, all of them have to be there: a run whose disk goes away may have made
    some folders again before it stopped."""
    moving = _moving_note(root)
    if moving is not None:
        return ConflictError(moving)
    parts = _parts(root)
    if seen <= parts and (parts or not _is_setting(root)):
        return None
    what = "is empty" if os.path.isdir(root) and not parts else "is not there"
    return StorageUnavailable(
        f"the storage {root} {what}: connect its disk and try again, or choose another folder "
        "with `maruvan storage use DIR`"
    )


def require_storage(root: Path) -> Path:
    problem = storage_problem(root)
    if problem is not None:
        raise problem
    return root


class StorageWatch:
    """Notices that a storage that was there is gone, however it was chosen."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.seen = _parts(root)

    def problem(self) -> MaruvanError | None:
        problem = storage_problem(self.root, seen=self.seen)
        if problem is None:
            self.seen |= _parts(self.root)
        return problem


@dataclass(frozen=True)
class ChosenStorage:
    root: Path
    previous: Path
    """The storage that was used before, without ``--storage`` and ``MARUVAN_STORAGE``."""
    created: bool
    config: Path

    def to_dict(self) -> dict[str, Any]:
        return {
            "storage": str(self.root),
            "previous": str(self.previous),
            "created": self.created,
            "config": str(self.config),
        }


def use_storage(folder: Path) -> ChosenStorage:
    """Use the storage in ``folder`` from now on, making it when it is new. No data moves."""
    root = absolute(folder)
    previous = configured_storage_root()
    problem = storage_problem(root)
    if isinstance(problem, ConflictError):
        raise problem
    created = not is_storage(root)
    if created:
        if not is_empty(root):
            raise ConflictError(
                f"{root} has files and is not a Maruvan storage: choose a new or empty folder"
            )
        mark_storage(root)
    # the built-in folder needs no setting
    config = set_storage_setting(None if same(root, builtin_storage_root()) else root)
    return ChosenStorage(root, previous, created, config)


def mark_storage(root: Path) -> None:
    try:
        root.mkdir(parents=True, exist_ok=True)
        write_json(root / MARKER, {"maruvan_storage": "1.0", "created_at": utc_now()})
    except OSError as exc:
        raise StorageUnavailable(
            f"cannot make a storage in {root}: {exc.strerror or exc}; is its disk connected?"
        ) from None


def storage_status(option: Path | None = None) -> dict[str, Any]:
    """What ``maruvan storage show`` tells: the root, what chose it and whether it is there."""
    env = os.environ.get("MARUVAN_STORAGE")
    if option is not None:
        root = option
        source = "environment" if env and Path(env) == option else "option"
    elif env:
        root, source = Path(env).expanduser(), "environment"
    else:
        setting = storage_setting()
        root = setting or builtin_storage_root()
        source = "default" if setting is None else "setting"
    problem = storage_problem(root)
    return {
        "exit_code": 0 if problem is None else int(problem.exit_code),
        "storage": str(root),
        "source": source,
        "config": str(settings_path()),
        "exists": is_storage(root),
        "available": problem is None,
        "message": None if problem is None else str(problem),
    }


def first_use() -> bool:
    """Whether this user has no storage yet and chose none: the time to ask where."""
    return (
        not os.environ.get("MARUVAN_STORAGE")
        and storage_setting() is None
        and not os.path.exists(builtin_storage_root())
    )


# --- shared with relocate.py ---------------------------------------------------------------


def absolute(path: Path) -> Path:
    """The absolute path without ``..``; links stay, as the user wrote them."""
    return Path(os.path.abspath(path.expanduser()))


def same(one: Path, other: Path) -> bool:
    return one.expanduser().resolve() == other.expanduser().resolve()


def of_the_system(name: str) -> bool:
    """What a system keeps in the root of a disk; it is not part of a storage there.
    ``._NAME`` are the attributes of ``NAME``, see :func:`maruvan_core.package.is_companion`."""
    return name in _OF_THE_SYSTEM or name.startswith((".Trash", "._"))


def is_empty(folder: Path) -> bool:
    """No folder there, or nothing in it but the files of the system."""
    if not os.path.lexists(folder):
        return True
    if not folder.is_dir():
        raise UsageError(f"{folder} is not a folder")
    try:
        names = os.listdir(folder)
    except OSError as exc:
        raise StorageUnavailable(f"cannot read {folder}: {exc.strerror or exc}") from None
    return all(of_the_system(name) for name in names)


def moving_record(root: Path) -> dict[str, Any] | None:
    """The record of a move that uses this folder; ``{}`` for one that cannot be read."""
    path = root / MOVING
    if not os.path.exists(path):
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def move_runs(record: dict[str, Any]) -> bool:
    """Whether the process of a move still works; one of another computer is believed."""
    pid = record.get("pid")
    if record.get("host") != socket.gethostname() or not isinstance(pid, int):
        return True
    return pid == os.getpid() or pid_alive(pid)


def write_json(path: Path, document: dict[str, Any]) -> None:
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _moving_note(root: Path) -> str | None:
    record = moving_record(root)
    if record is None:
        return None
    if record.get("role") == "source":
        if not move_runs(record):
            return None  # the move was killed; the storage was only read
        return (
            f"the storage {root} is being moved to {record.get('to')} by process "
            f"{record.get('pid')} on {record.get('host')}: wait for it; if no move runs, "
            f"delete {root / MOVING}"
        )
    return (
        f"{root} is an unfinished copy of the storage {record.get('from')}: wait for `maruvan "
        "storage move`, or run it again to finish the copy"
    )


def _is_setting(root: Path) -> bool:
    try:
        setting = storage_setting()
    except UsageError:
        return False  # --storage works with a broken settings file
    return setting is not None and same(setting, root)
