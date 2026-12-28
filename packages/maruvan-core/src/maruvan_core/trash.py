"""The trash of a storage (FR-STO-09): deleted captures and projects wait in ``trash/``.

Deleting moves the folder of a capture or a project, as it is, into
``<storage>/trash/<deleted>-<id>/`` next to ``maruvan-trash.json``, which says where it came
from, when it left and how large it is; the package itself is not changed. ``restore``
moves it back. Only ``purge``, after the user has confirmed the count and the size, deletes
for good: Maruvan never empties the trash by itself. Items kept longer than
:data:`KEEP_DAYS` days are ``expired`` and are what ``maruvan trash empty --expired`` takes.

A move holds the lock of the project, so a capture that runs is not deleted under it, and
the catalog follows each move; the search index drops and finds captures by itself.

Incremental captures have the content of what did not change only in the captures before them.
Such a one goes into the trash together with those that need it, or not at all (FR-VER-08).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .chain import dependents_of, named
from .errors import ConflictError, MaruvanError, UsageError
from .export import MANIFEST
from .ids import CAPTURE_ID
from .package import delete_tree
from .rebuilt import forget_rebuilt
from .storage import Storage, read_id

TRASH = "trash"
RECORD = "maruvan-trash.json"
KEEP_DAYS = 30
RESUME = "maruvan-resume.json"
PROJECT_FILE = "project.yaml"


@dataclass(frozen=True)
class TrashItem:
    """One deleted capture or project in the trash."""

    id: str
    kind: str
    """``capture`` or ``project``."""
    folder: Path
    """The folder of the item in the trash: the record and the moved folder."""
    original: str
    """Where it was, relative to the storage root."""
    deleted_at: dt.datetime
    bytes: int
    files: int
    project_id: str | None
    project_name: str | None
    collection: str | None
    capture_id: str | None = None
    reason: str | None = None
    """``keep``: the rules of the project put it here (FR-SCH-06), not a person."""

    @property
    def content(self) -> Path:
        return self.folder / Path(self.original).name

    @property
    def expires_at(self) -> dt.datetime:
        return self.deleted_at + dt.timedelta(days=KEEP_DAYS)

    def expired(self, now: dt.datetime | None = None) -> bool:
        return (now or dt.datetime.now(dt.UTC)) >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "path": str(self.content),
            "original": self.original,
            "deleted_at": _iso(self.deleted_at),
            "expires_at": _iso(self.expires_at),
            "expired": self.expired(),
            "bytes": self.bytes,
            "files": self.files,
            "project_id": self.project_id,
            "project_name": self.project_name,
            "collection": self.collection,
            "capture_id": self.capture_id,
            "reason": self.reason,
        }


class CaptureNeeded(ConflictError):
    """Other captures have a part of their content in the one to delete (FR-VER-08)."""

    def __init__(self, given: Sequence[Path], dependents: Sequence[Path]) -> None:
        self.dependents = list(dependents)
        many = len(dependents) > 1
        super().__init__(
            f"{len(dependents)} incremental capture{'s' if many else ''} cannot be read as a whole "
            f"without {named(given)}: {named(dependents)}. Nothing was deleted; delete "
            f"{'them' if many else 'it'} too, or keep all of them"
        )


def trash_capture(storage: Storage, capture_dir: Path, *, locked: bool = False) -> TrashItem:
    """Move a capture of the storage, finished or interrupted, into the trash; ``locked``
    when the caller holds the lock of the project already (a run that discards)."""
    return trash_captures(storage, [capture_dir], locked=locked)[0]


def trash_captures(
    storage: Storage,
    captures: Sequence[Path],
    *,
    with_dependents: bool = False,
    locked: bool = False,
    reason: str | None = None,
) -> list[TrashItem]:
    """Move captures of one project into the trash, all or none of them.

    :class:`CaptureNeeded` when incremental captures that are not among them stand on them;
    ``with_dependents`` moves those too. What stands on others goes first, so that a move that
    fails in the middle leaves only captures that can be read."""
    captures = [capture.resolve() for capture in captures]
    project_dir = _project_of(storage, captures[0])
    if any(_project_of(storage, capture) != project_dir for capture in captures):
        raise UsageError("the captures belong to different projects")
    with contextlib.nullcontext() if locked else Storage.lock(project_dir, moving=True):
        for capture in captures:
            if not capture.is_dir():
                raise UsageError(f"{capture} is not there any more")
        dependents = dependents_of(project_dir / "captures", captures)
        if dependents and not with_dependents:
            raise CaptureNeeded(captures, dependents)
        project_id, project_name, collection = _project_info(project_dir)
        return [
            _move(
                storage,
                capture,
                kind="capture",
                item_id=_capture_id(capture),
                project_id=project_id,
                project_name=project_name,
                collection=collection,
                capture_id=_capture_id(capture),
                reason=reason,
            )
            for capture in sorted({*captures, *dependents}, reverse=True)
        ]


def partial_captures(project_dir: Path) -> list[Path]:
    """Interrupted captures of a project, kept for a resume."""
    folder = project_dir / "captures"
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.glob("*.partial") if p.is_dir())


def trash_project(storage: Storage, project_dir: Path) -> TrashItem:
    """Move a project of the storage with all its captures into the trash."""
    project_dir = project_dir.resolve()
    if not (project_dir / PROJECT_FILE).is_file() or not _inside(
        storage.root / "collections", project_dir
    ):
        raise UsageError(f"{project_dir} is not a project of the storage {storage.root}")
    project_id, project_name, collection = _project_info(project_dir)
    with Storage.lock(project_dir, moving=True):
        item = _move(
            storage,
            project_dir,
            kind="project",
            item_id=project_id or project_dir.name,
            project_id=project_id,
            project_name=project_name,
            collection=collection,
        )
        (item.content / ".lock").unlink(missing_ok=True)  # our own lock moved with it
        return item


def list_trash(storage: Storage) -> list[TrashItem]:
    """Items of the trash, the oldest deletion first."""
    folder = storage.root / TRASH
    if not folder.is_dir():
        return []
    items = []
    for path in sorted(folder.iterdir()):
        record = path / RECORD
        if path.is_dir() and record.is_file():
            try:
                items.append(_read(path, record))
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return sorted(items, key=lambda item: (item.deleted_at, item.id))


def find_items(storage: Storage, refs: list[str]) -> list[TrashItem]:
    """Items by their id, capture id, project id or project name."""
    items = list_trash(storage)
    found: list[TrashItem] = []
    for ref in refs:
        matches = [
            item
            for item in items
            if ref in (item.id, item.capture_id, item.project_id)
            or (item.kind == "project" and ref == item.project_name)
        ]
        if not matches:
            raise UsageError(f"{ref!r} is not in the trash (see `maruvan trash list`)")
        if len(matches) > 1:
            ids = ", ".join(item.id for item in matches)
            raise UsageError(f"{ref!r} matches several items of the trash: {ids}; give one id")
        if matches[0] not in found:
            found.append(matches[0])
    return found


def restore(storage: Storage, item: TrashItem) -> Path:
    """Move an item back where it was; refused when that place is taken again."""
    target = storage.root / item.original
    if target.exists():
        raise ConflictError(
            f"{target} exists again: move it away to restore {item.id}, or empty the item"
        )
    if item.kind == "capture":
        project_dir = target.parent.parent
        if not (project_dir / PROJECT_FILE).is_file():
            raise ConflictError(
                f"the project of {item.id} is not in the storage: restore the project first"
            )
        with Storage.lock(project_dir, moving=True):
            _rename(item.content, target)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        _rename(item.content, target)
    remove_tree(item.folder)
    return target


def purge(items: list[TrashItem]) -> int:
    """Delete items of the trash for good; returns the bytes freed."""
    freed = 0
    for item in items:
        captures = _capture_ids(item)
        remove_tree(item.folder)
        forget_rebuilt(item.folder.parent.parent, captures)
        freed += item.bytes
    return freed


def _capture_ids(item: TrashItem) -> list[str]:
    """The finished captures of an item: the item itself, or those of a project."""
    folders = [item.content]
    if item.kind == "project" and (item.content / "captures").is_dir():
        folders = list((item.content / "captures").iterdir())
    return [found.group(1) for f in folders if (found := CAPTURE_ID.search(f.name))]


def folder_size(path: Path) -> tuple[int, int]:
    """Bytes and files under ``path``, not following links."""
    total = files = 0
    for root, _dirs, names in os.walk(path):
        for name in names:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
                files += 1
            except OSError:
                continue
    return total, files


# --- internals ----------------------------------------------------------------------------


def _move(
    storage: Storage,
    source: Path,
    *,
    kind: str,
    item_id: str,
    project_id: str | None,
    project_name: str | None,
    collection: str | None,
    capture_id: str | None = None,
    reason: str | None = None,
) -> TrashItem:
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    size, files = folder_size(source)
    folder = storage.root / TRASH / f"{now.strftime('%Y%m%dT%H%M%SZ')}-{item_id}"
    suffix = 1
    while folder.exists():
        suffix += 1
        folder = folder.with_name(f"{folder.name.split('~')[0]}~{suffix}")
    item = TrashItem(
        id=folder.name,
        kind=kind,
        folder=folder,
        original=source.relative_to(storage.root.resolve()).as_posix(),
        deleted_at=now,
        bytes=size,
        files=files,
        project_id=project_id,
        project_name=project_name,
        collection=collection,
        capture_id=capture_id,
        reason=reason,
    )
    folder.mkdir(parents=True)
    record = {k: v for k, v in item.to_dict().items() if k not in ("path", "expired")}
    (folder / RECORD).write_text(json.dumps(record, indent=2, ensure_ascii=False), "utf-8")
    try:
        _rename(source, item.content)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return item


def _rename(source: Path, target: Path) -> None:
    try:
        os.replace(source, target)
    except OSError as exc:
        raise MaruvanError(f"cannot move {source} to {target}: {exc.strerror or exc}") from exc


def remove_tree(path: Path) -> None:
    try:
        delete_tree(path)
    except OSError as exc:
        raise MaruvanError(f"cannot delete {path}: {exc.strerror or exc}") from exc


def _read(folder: Path, record: Path) -> TrashItem:
    data = json.loads(record.read_text(encoding="utf-8"))
    return TrashItem(
        id=folder.name,
        kind=str(data["kind"]),
        folder=folder,
        original=str(data["original"]),
        deleted_at=dt.datetime.fromisoformat(str(data["deleted_at"]).replace("Z", "+00:00")),
        bytes=int(data.get("bytes") or 0),
        files=int(data.get("files") or 0),
        project_id=data.get("project_id"),
        project_name=data.get("project_name"),
        collection=data.get("collection"),
        capture_id=data.get("capture_id"),
        reason=data.get("reason"),
    )


def _project_of(storage: Storage, capture_dir: Path) -> Path:
    project_dir = capture_dir.parent.parent
    if (
        capture_dir.parent.name != "captures"
        or not (project_dir / PROJECT_FILE).is_file()
        or not _inside(storage.root / "collections", project_dir)
    ):
        raise UsageError(f"{capture_dir} is not a capture of the storage {storage.root}")
    return project_dir


def _project_info(project_dir: Path) -> tuple[str | None, str | None, str | None]:
    try:
        project_id = read_id((project_dir / PROJECT_FILE).read_text(encoding="utf-8"))
    except OSError:
        project_id = None
    return project_id, project_dir.name, project_dir.parent.parent.name


def _capture_id(capture_dir: Path) -> str:
    for name in (MANIFEST, RESUME):
        try:
            value = json.loads((capture_dir / name).read_text(encoding="utf-8"))["capture_id"]
            return str(value)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    stem = capture_dir.name.split(".")[0]
    return stem.split("-", 1)[-1]


def _inside(parent: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


def _iso(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
