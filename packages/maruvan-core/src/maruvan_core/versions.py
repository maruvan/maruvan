"""The versions of objects as the packages have them, for whoever asks the history of a project
(:mod:`.history`, ADR-0049): the comparison of two captures (:mod:`.compare`), the project at a
moment and the history of an object (:mod:`.timeline`).

The history knows which capture has which version, by the id of its entity. What that version
says, the title, the address, the file with its hash and the attachments, is read from the
package. Captures are named by their folders here, because an imported copy has the same id.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Container, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .checked import CHECKED, PRESENT, read_checked
from .errors import MaruvanError, UsageError
from .exitcodes import ExitCode
from .export import MANIFEST, find_capture, has_entities, iter_entities
from .history import (
    DAMAGED,
    WITH_ATTACHMENTS,
    Compared,
    History,
    HistoryUnavailable,
    Progress,
    edited_fields,
    open_history,
    storable,
)
from .ids import CAPTURE_ID, entity_id
from .query import clean, entity_kinds
from .recorded import place_of
from .storage import Storage
from .textdiff import difference

DEFAULT_LIMIT = 100
TITLE_CHARS = 200

Key = tuple[str, str]
"""``kind`` and ``native_id``."""
Place = tuple[str, str]
"""The folder of a capture and the id of an entity in it."""


class CaptureDamaged(MaruvanError):
    """A capture cannot be compared, because its package is damaged."""

    exit_code = ExitCode.INVALID
    error_class = "invalid"


class CapturesChanged(UsageError):
    """A cursor of a list whose captures are not the same any more."""


@dataclass(frozen=True)
class Version:
    """An entity and the capture, by its folder, whose package has it."""

    folder: str
    entity: dict[str, Any]


@dataclass(frozen=True)
class Elsewhere:
    """A version whose capture is not in the storage: an incremental capture says that the
    object did not change since that one (FR-VER-02)."""

    capture_id: str
    line: Mapping[str, Any]
    """What the incremental capture itself says of the object; empty when it is not known."""


# --- the history and its captures -------------------------------------------------------


@contextmanager
def reading_history(
    storage: Storage, project_dir: Path, progress: Progress | None
) -> Iterator[History]:
    """The history of a project, brought up to date, for several questions about one state."""
    history, _ = open_history(storage.root, project_dir, progress=progress)
    try:
        with history, history.snapshot():
            yield history
    except sqlite3.Error as exc:
        raise HistoryUnavailable(
            f"the history of {project_dir.name} cannot be read: {exc}"
        ) from exc


def check_choice(name: str, value: str | None, values: Sequence[str]) -> None:
    if value is not None and value not in values:
        raise UsageError(f"unknown {name} {value!r}: choose one of {', '.join(values)}")


def check_page(kind: str | None, limit: int, least: int = 1) -> None:
    check_choice("kind", kind, entity_kinds())
    if limit < least:
        raise UsageError(f"the limit must be {least} or more")


def capture_folder(storage: Storage, project_dir: Path, ref: str) -> str:
    """The folder name of a capture of this project, given by its id or its folder."""
    is_id = CAPTURE_ID.fullmatch(f"-{ref}") is not None
    if not is_id and not Path(ref).is_dir():
        raise UsageError(f"{ref!r}: give a capture id (cap_...) or the folder of a capture")
    if is_id:
        # finished or not
        for path in sorted((project_dir / "captures").glob(f"*-{ref}*")):
            return path.name
    capture = find_capture(storage, ref) if is_id else Path(ref).resolve()
    if capture.parent != (project_dir / "captures").resolve():
        raise UsageError(f"{ref} is not a capture of the project {project_dir.name}")
    return capture.name


def finished_capture(known: Sequence[Compared], folder: str, ref: str) -> Compared:
    """A capture that the history knows and whose package can be read."""
    for one in known:
        if one.folder == folder:
            if one.error is not None:
                raise CaptureDamaged(f"{ref} is damaged and cannot be compared: {one.error}")
            return one
    raise UsageError(f"{ref} is not finished: only finished captures are compared")


def about_project(history: History, project_dir: Path) -> dict[str, Any]:
    return {
        "id": history.project_id,
        "name": project_dir.name,
        "collection": project_dir.parent.parent.name,
    }


def about_capture(project_dir: Path, capture: Compared) -> dict[str, Any]:
    path = project_dir / "captures" / capture.folder
    try:
        manifest = json.loads((path / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MaruvanError(f"cannot read the capture {capture.capture_id}: {exc}") from None
    return {
        "capture_id": capture.capture_id,
        "path": str(path),
        "started_at": capture.started_at,
        "status": manifest.get("status"),
        "strategy": (manifest.get("strategy") or {}).get("id"),
        "checked": capture.reports,
    }


def damaged_captures(project_dir: Path, captures: Sequence[Compared]) -> list[dict[str, str]]:
    """Those of these captures that take no part."""
    return [
        {"capture": str(project_dir / "captures" / one.folder), "error": one.error}
        for one in captures
        if one.error is not None
    ]


def cursor_state(known: Sequence[Compared], first: Compared, last: Compared) -> str:
    """What a cursor stands for: the objects have other numbers after an earlier capture was
    deleted or imported."""
    made = known[: known.index(last) + 1]
    text = "\0".join([first.folder, *(f"{one.folder} {one.error is None}" for one in made)])
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def check_cursor(found: str, state: str) -> None:
    if found != state:
        raise CapturesChanged(
            "the cursor belongs to a list of other captures, or the captures of the project "
            "were changed since: start again without it"
        )


# --- what the packages have -------------------------------------------------------------


class Versions:
    """Reads versions of objects. A package is read as a stream, once for its objects and once
    more for the names of their attachments."""

    def __init__(self, project_dir: Path, known: Sequence[Compared]) -> None:
        self.captures = project_dir / "captures"
        self.reports = {one.folder: one.reports for one in known}
        self.ids = {one.folder: one.capture_id for one in known}
        self.errors: list[dict[str, str]] = []

    def at(
        self, folder: str, kept: Mapping[int, tuple[Key, Place]], away: Container[int] = ()
    ) -> dict[int, Version]:
        """The versions of one moment, by the number of the object: from the capture that was
        made then, or from the one that has what did not change by it, or else from the one that
        ``kept`` names. Those that are ``away`` at that moment are not looked for in its
        capture."""
        wanted = {key: number for number, (key, _) in kept.items() if number not in away}
        found = {
            wanted[key]: Version(folder, entity)
            for key, entity in self.find(folder, set(wanted), key_of).items()
        }
        left = {key for key, number in wanted.items() if number not in found}
        for holder, keys in self._holders(folder, left).items():
            for key, entity in self.find(holder, keys, key_of).items():
                found[wanted[key]] = Version(holder, entity)
        return found | self.of(
            {number: place for number, (_, place) in kept.items() if number not in found}
        )

    def _holders(self, folder: str, keys: set[Key]) -> dict[str, set[Key]]:
        """The folders of the captures that have what did not change by an incremental one."""
        found: dict[str, set[Key]] = {}
        path = self.captures / folder / "data" / CHECKED
        if not keys or not path.exists():
            return found
        folders: dict[str | None, str] = {}
        for one, capture_id in self.ids.items():
            folders.setdefault(capture_id, one)  # an imported copy has the id of its original
        try:
            for line in read_checked(path):
                key = line.kind, storable(line.native_id)
                if key in keys and line.capture in folders:
                    found.setdefault(folders[line.capture], set()).add(key)
        except (*DAMAGED, OSError) as exc:
            self._tell(folder, exc)
        return found

    def of(self, places: Mapping[int, Place]) -> dict[int, Version]:
        """The versions that the history names. One entity may be the version of two moments: an
        object that was gone returned as it was."""
        folders: dict[str, dict[str, list[int]]] = {}
        for number, (folder, name) in places.items():
            folders.setdefault(folder, {}).setdefault(name, []).append(number)
        return {
            number: Version(folder, entity)
            for folder, ids in folders.items()
            for name, entity in self.find(folder, set(ids), _id).items()
            for number in ids[name]
        }

    def find[T](
        self, folder: str, wanted: set[T], name: Callable[[dict[str, Any]], T]
    ) -> dict[T, dict[str, Any]]:
        """The first entity of a capture for each of these names."""
        found: dict[T, dict[str, Any]] = {}
        if not wanted or not has_entities(self.captures / folder):
            return found
        try:
            for entity in iter_entities(self.captures / folder):
                key = name(entity)
                if key in wanted and key not in found:
                    found[key] = entity
                    if len(found) == len(wanted):
                        break
        except (*DAMAGED, OSError) as exc:
            # what the history says stays right, only what it was called is not known
            self._tell(folder, exc)
        return found

    def _tell(self, folder: str, exc: BaseException) -> None:
        error = {"capture": str(self.captures / folder), "error": str(exc)}
        if error not in self.errors:
            self.errors.append(error)

    def attached(
        self, pairs: Mapping[int, tuple[Version, Version]]
    ) -> dict[int, dict[str, list[dict[str, Any]]]]:
        """The attachments that only one of two versions has, by the number of the pair."""
        versions = {
            number: both
            for number, both in pairs.items()
            if both[0].entity.get("kind") in WITH_ATTACHMENTS
            # as in the history: others do not say whether a photo is only not saved
            and all(self.reports[version.folder] for version in both)
        }
        ids: dict[str, set[str]] = {}
        for version in (one for both in versions.values() for one in both):
            ids.setdefault(version.folder, set()).update(_attachments(version.entity))
        names = {folder: self._entities_named(folder, wanted) for folder, wanted in ids.items()}
        only: dict[int, tuple[dict[Key, Any], dict[Key, Any]]] = {}
        for number, both in versions.items():
            old, new = (
                {
                    key_of(names[version.folder][one]): names[version.folder][one]
                    for one in _attachments(version.entity)
                    if one in names[version.folder]
                }
                for version in both
            )
            only[number] = (
                {key: new[key] for key in new if key not in old},
                {key: old[key] for key in old if key not in new},
            )
        # an attachment that the other capture only names was there, but not saved
        asked: dict[str, set[Key]] = {}
        for number, (before, after) in versions.items():
            asked.setdefault(before.folder, set()).update(only[number][0])
            asked.setdefault(after.folder, set()).update(only[number][1])
        named = {folder: self._named(folder, keys) for folder, keys in asked.items()}
        found = {}
        for number, (before, after) in versions.items():
            added, removed = (
                [_name(entity) for key, entity in one.items() if key not in named[other.folder]]
                for one, other in zip(only[number], (before, after), strict=True)
            )
            if added or removed:
                found[number] = {"added": added, "removed": removed}
        return found

    def _entities_named(self, folder: str, ids: set[str]) -> dict[str, dict[str, Any]]:
        """What a capture names by these ids. What did not change by an incremental one has only a
        line there, and is named by the id that it would have."""
        found = self.find(folder, ids, _id)
        path = self.captures / folder / "data" / CHECKED
        wanted = ids - set(found)
        if not wanted or not path.exists():
            return found
        try:
            for line in read_checked(path):
                if line.capture is None:
                    continue
                stand = entity_id(self.ids[folder], line.kind, line.native_id)
                if stand in wanted:
                    found[stand] = dict(line.about)
        except (*DAMAGED, OSError) as exc:
            self._tell(folder, exc)
        return found

    def _named(self, folder: str, keys: set[Key]) -> set[Key]:
        """Those of these objects that a capture saw and did not save. What did not change by an
        incremental one is as good as saved."""
        path = self.captures / folder / "data" / CHECKED
        if not keys or not path.exists():
            return set()
        try:
            return {
                (line.kind, storable(line.native_id))
                for line in read_checked(path)
                if line.state == PRESENT and (line.kind, storable(line.native_id)) in keys
            }
        except (*DAMAGED, OSError) as exc:
            self._tell(folder, exc)
            return set()

    def elsewhere(self, folder: str, away: Mapping[int, tuple[Key, str]]) -> dict[int, Elsewhere]:
        """The versions of captures that are not here, by the number of the object: ``away`` has
        the ids of those captures. ``folder`` is a capture that may say what the objects are."""
        wanted = {key: number for number, (key, _) in away.items()}
        lines: dict[int, Mapping[str, Any]] = {}
        path = self.captures / folder / "data" / CHECKED
        if wanted and path.exists():
            try:
                for line in read_checked(path):
                    number = wanted.get((line.kind, storable(line.native_id)))
                    if number is not None and line.capture is not None:
                        lines[number] = line.about
            except (*DAMAGED, OSError) as exc:
                self._tell(folder, exc)
        return {number: Elsewhere(one, lines.get(number, {})) for number, (_, one) in away.items()}

    def about(self, version: Version | Elsewhere | None) -> dict[str, Any] | None:
        """Where a version is, and what tells it from the others."""
        if version is None:
            return None
        if isinstance(version, Elsewhere):
            return {
                "capture_id": version.capture_id,
                "entity_id": None,
                "title": line_of(version.line.get("title")),
                "file": None,
                "available": False,
            }
        entity = version.entity
        file, place = entity.get("file") or {}, place_of(entity)
        size = file.get("size", (entity.get("extra") or {}).get("size"))
        return {
            "capture_id": self.ids[version.folder],
            "entity_id": entity.get("id"),
            "title": line_of(entity.get("title")),
            "file": {"size": size if isinstance(size, int) else None, "sha256": place.sha256}
            if place is not None and place.sha256
            else None,
            "available": True,
        }


def about_object(kind: str, native_id: str, version: Version | Elsewhere | None) -> dict[str, Any]:
    """What an object is and how it is called in this version."""
    entity: Mapping[str, Any] = {}
    if version is not None:
        entity = version.entity if isinstance(version, Version) else version.line
    title, text = line_of(entity.get("title")), line_of(entity.get("text"))
    return {
        "kind": kind,
        "native_id": native_id,
        "url": line_of(entity.get("url"), None),
        "title": title,
        "snippet": text if title is None else None,
        "created_at": line_of(entity.get("created_at")),
    }


def differences(
    before: Version, after: Version, attached: dict[str, list[dict[str, Any]]] | None, texts: bool
) -> dict[str, Any]:
    """What a reader sees changed between two versions; ``texts`` adds the places in the text and
    which share of its words is not the same."""
    found: dict[str, Any] = {"fields": edited_fields(before.entity, after.entity)}
    if attached is not None:
        found["fields"].append("attachments")
        found["attachments"] = attached
    if texts and "text" in found["fields"]:
        found["places"], share = difference(
            *(str(version.entity.get("text") or "") for version in (before, after))
        )
        found["text_share"] = round(share, 4)
    return found


def key_of(entity: dict[str, Any]) -> Key:
    return str(entity.get("kind")), storable(str(entity.get("native_id")))


def _id(entity: dict[str, Any]) -> str:
    return str(entity.get("id"))


def _attachments(entity: dict[str, Any]) -> list[str]:
    return [
        str(one.get("entity_id"))
        for one in entity.get("attachments") or []
        if isinstance(one, dict)
    ]


def _name(entity: dict[str, Any]) -> dict[str, Any]:
    kind, native_id = key_of(entity)
    return {"kind": kind, "native_id": native_id, "title": line_of(entity.get("title"))}


def line_of(value: Any, limit: int | None = TITLE_CHARS) -> str | None:
    return (clean(value)[:limit] or None) if isinstance(value, str) else None


__all__ = [
    "DEFAULT_LIMIT",
    "CaptureDamaged",
    "CapturesChanged",
    "Elsewhere",
    "Key",
    "Place",
    "Version",
    "Versions",
    "about_capture",
    "about_object",
    "about_project",
    "capture_folder",
    "check_choice",
    "check_cursor",
    "check_page",
    "cursor_state",
    "damaged_captures",
    "differences",
    "finished_capture",
    "key_of",
    "line_of",
    "reading_history",
]
