"""Renaming a project of the storage (FR-PRJ-12): the name changes, the id stays.

``rename_project`` moves the project folder to its new name under the lock of the project
and writes the new name into the stored copy of the project file (and, when asked, into the
user's own file). The collection keeps the old name in ``renamed.json``: running a file
that still has the old name stops with the new one instead of making an empty project of
that name, unless ``--force`` asks for a new project. Items of the trash that came from the
project follow it.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ConflictError, MaruvanError, UsageError
from .storage import SYNC_FILE, Storage, file_sha, read_id

RENAMES = "renamed.json"
PROJECT_FILE = "project.yaml"
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
"""The ``slug`` of the project schema."""
_YAML_NAME = re.compile(r"^(name:[ \t]*)([\"']?)([^\"'\n#]*?)\2([ \t]*(#.*)?)$", re.MULTILINE)
_JSON_NAME = re.compile(r"(\"name\"\s*:\s*\")([^\"]*)(\")")


@dataclass(frozen=True)
class Renamed:
    project_id: str | None
    collection: str
    old: str
    new: str
    directory: Path
    file: Path | None
    trash_items: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "collection": self.collection,
            "old_name": self.old,
            "name": self.new,
            "project_dir": str(self.directory),
            "file": str(self.file) if self.file else None,
            "trash_items": self.trash_items,
        }


def rename_project(
    storage: Storage, project_dir: Path, new: str, *, external: Path | None = None
) -> Renamed:
    """Give a project of the storage a new name; its id and its captures stay."""
    project_dir = project_dir.resolve()
    old = project_dir.name
    collection = project_dir.parent.parent.name
    if not NAME_RE.match(new) or len(new) > 100:
        raise UsageError(
            f"{new!r} is not a project name: lowercase Latin letters, digits and hyphens"
        )
    if new == old:
        raise UsageError(f"the project is already named {old}")
    target = storage.project_dir(collection, new).resolve()
    if target.exists():
        raise ConflictError(f"collection {collection} already has a project {new}: {target}")
    stored = project_dir / PROJECT_FILE
    text = stored.read_text(encoding="utf-8")
    project_id = read_id(text)
    external_text = _external(external, old, project_id) if external else None
    with Storage.lock(project_dir):
        _move(project_dir, target)
        try:
            new_text = set_name(text, new)
            _write(target / PROJECT_FILE, new_text)
            sync = target / SYNC_FILE
            state = json.loads(sync.read_text(encoding="utf-8")) if sync.exists() else {}
            state["stored_sha256"] = file_sha(new_text)
            if external is not None and external_text is not None:
                renamed_external = set_name(external_text, new)
                _write(external, renamed_external)
                state["synced_from_sha256"] = file_sha(renamed_external)
            _write(sync, json.dumps(state, indent=2))
        except BaseException:
            _move(target, project_dir)
            raise
        finally:
            (target / ".lock").unlink(missing_ok=True)  # our own lock moved with the folder
    _remember(storage, collection, old, new, project_id)
    moved = _follow_in_trash(storage, project_id, collection, old, new)
    return Renamed(project_id, collection, old, new, target, external, moved)


def free_name(storage: Storage, collection: str, name: str, *, most: int = 60) -> str:
    """``name`` with a number behind it that no project of the collection has or had."""
    number = 2
    while True:
        free = f"{name[: most - len(str(number)) - 1].rstrip('-')}-{number}"
        taken = storage.project_dir(collection, free).exists()
        if not taken and renamed_to(storage, collection, free) is None:
            return free
        number += 1


def renamed_to(storage: Storage, collection: str, name: str) -> dict[str, Any] | None:
    """What a former name of a project of the collection is now: ``name`` and ``id``."""
    path = storage.root / "collections" / collection / RENAMES
    try:
        entry = json.loads(path.read_text(encoding="utf-8")).get(name)
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(entry, dict):
        return None
    current = storage.project_dir(collection, str(entry.get("name")))
    try:
        if read_id((current / PROJECT_FILE).read_text(encoding="utf-8")) != entry.get("id"):
            return None  # that project is gone or is another one now
    except OSError:
        return None
    return entry


def forget_name(storage: Storage, collection: str, name: str) -> None:
    """Free a former name: a new project of that name is made on purpose (``--force``)."""
    path = storage.root / "collections" / collection / RENAMES
    try:
        names = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(names, dict) and names.pop(name, None) is not None:
        _write(path, json.dumps(names, indent=2, ensure_ascii=False))


def set_name(text: str, name: str) -> str:
    """The text of a project file with another top-level ``name``, the rest kept as it is."""
    if text.lstrip().startswith("{"):
        document = json.loads(text)
        if not isinstance(document, dict) or "name" not in document:
            raise UsageError("the project file has no name")
        document["name"] = name
        return json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    match = _YAML_NAME.search(text)
    if match is None:
        raise UsageError("the project file has no top-level `name:` line")
    quote = match.group(2)
    replacement = f"{match.group(1)}{quote}{name}{quote}{match.group(4)}"
    return text[: match.start()] + replacement + text[match.end() :]


# --- internals ----------------------------------------------------------------------------


def _external(path: Path, old: str, project_id: str | None) -> str:
    """The user's file of this project; refused when it is another project."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"cannot read {path}: {exc.strerror or exc}") from exc
    other_id = read_id(text)
    if other_id and project_id and other_id != project_id:
        raise UsageError(f"{path} is project {other_id}, not {project_id}")
    match = _JSON_NAME.search(text) if text.lstrip().startswith("{") else _YAML_NAME.search(text)
    current = match.group(2 if text.lstrip().startswith("{") else 3).strip() if match else None
    if current != old:
        raise UsageError(f"{path} names project {current!r}, not {old!r}")
    return text


def _remember(
    storage: Storage, collection: str, old: str, new: str, project_id: str | None
) -> None:
    path = storage.root / "collections" / collection / RENAMES
    try:
        names = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        names = {}
    if not isinstance(names, dict):
        names = {}
    names.pop(new, None)  # the new name is a project again, not a former one
    for entry in names.values():  # a → b, then b → c: a leads to c
        if isinstance(entry, dict) and entry.get("name") == old:
            entry["name"] = new
    names[old] = {
        "name": new,
        "id": project_id,
        "renamed_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    _write(path, json.dumps(names, indent=2, ensure_ascii=False))


def _follow_in_trash(
    storage: Storage, project_id: str | None, collection: str, old: str, new: str
) -> int:
    """Items of the trash that came from the project go back to it under its new name."""
    from .trash import RECORD, list_trash

    prefix = f"collections/{collection}/projects/{old}/"
    moved = 0
    for item in list_trash(storage):
        if item.kind != "capture" or not item.original.startswith(prefix):
            continue
        if project_id and item.project_id and item.project_id != project_id:
            continue
        record_path = item.folder / RECORD
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["original"] = (
            f"collections/{collection}/projects/{new}/" + item.original[len(prefix) :]
        )
        record["project_name"] = new
        _write(record_path, json.dumps(record, indent=2, ensure_ascii=False))
        moved += 1
    return moved


def _move(source: Path, target: Path) -> None:
    try:
        os.replace(source, target)
    except OSError as exc:
        raise MaruvanError(f"cannot move {source} to {target}: {exc.strerror or exc}") from exc


def _write(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
