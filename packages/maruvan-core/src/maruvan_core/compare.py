"""Two captures of a project side by side (FR-DIFF-01…03, AC-27).

The history of the project (:mod:`.history`, ADR-0049) knows what differs between the source at
two moments: not the entities that one package has and the other has not, because a capture that
missed a page does not say that the page is gone. This module takes one page of those objects
and reads their versions from the packages: the title, the address, the file with its hash, the
attachments, and the places where the text differs. ``maruvan captures diff`` prints the document
of :func:`compare_captures`; the interface shows the same one.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .checked import CHECKED, GONE, read_checked
from .errors import MaruvanError, UsageError
from .exitcodes import ExitCode
from .export import MANIFEST, find_capture, has_entities, iter_entities
from .history import (
    CHANGES,
    DAMAGED,
    WITH_ATTACHMENTS,
    Compared,
    Difference,
    History,
    HistoryUnavailable,
    Progress,
    edited_fields,
    open_history,
    storable,
)
from .ids import CAPTURE_ID
from .query import clean, entity_kinds
from .recorded import place_of
from .storage import Storage
from .textdiff import compare_texts

DEFAULT_LIMIT = 100
TITLE_CHARS = 200
_CURSOR = re.compile(r"(\d{1,2})\.(\d{1,18}):([0-9a-f]{12})")

Key = tuple[str, str]
"""``kind`` and ``native_id``."""


class CaptureDamaged(MaruvanError):
    """A capture cannot be compared, because its package is damaged."""

    exit_code = ExitCode.INVALID
    error_class = "invalid"


class CapturesChanged(UsageError):
    """A cursor of a comparison whose captures are not the same any more."""


@dataclass(frozen=True)
class _Version:
    """An entity and the capture, by its folder, whose package has it."""

    folder: str
    entity: dict[str, Any]


def compare_captures(
    storage: Storage,
    project_dir: Path,
    captures: Sequence[str] = (),
    *,
    change: str | None = None,
    kind: str | None = None,
    item: Key | None = None,
    texts: bool = False,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """What is new, changed, gone, back or missing between two captures of a project, the
    document of ``maruvan captures diff --json``.

    ``captures`` are ids or folders, in any order: the one that was made first is the first.
    One is compared with the last capture of the project; without any, the last two are
    compared. ``change`` and ``kind`` choose what is listed, or ``item`` one object, ``texts``
    adds where the texts differ, ``cursor`` is the ``next_cursor`` of the page before."""
    for name, value, values in (("change", change, CHANGES), ("kind", kind, entity_kinds())):
        if value is not None and value not in values:
            raise UsageError(f"unknown {name} {value!r}: choose one of {', '.join(values)}")
    if limit < 1:
        raise UsageError("the limit must be 1 or more")
    folders = [_folder(storage, project_dir, ref) for ref in captures]
    history, _ = open_history(storage.root, project_dir, progress=progress)
    try:
        with history, history.snapshot():
            known = history.captures()
            first, last = _choose(project_dir.name, known, folders, captures)
            state = _state(known, first, last)
            after = _position(cursor, state)
            counts, page, total, more = _page(
                history, first, last, (change, kind, item), limit, after
            )
    except sqlite3.Error as exc:
        raise HistoryUnavailable(
            f"the history of {project_dir.name} cannot be read: {exc}"
        ) from exc
    between = known[known.index(first) : known.index(last) + 1]
    reader = _Reader(project_dir / "captures", known)
    items = reader.items(page, first, last, texts)
    cursor_after = f"{CHANGES.index(page[-1].what)}.{page[-1].number}:{state}" if more else None
    return {
        "project": {
            "id": history.project_id,
            "name": project_dir.name,
            "collection": project_dir.parent.parent.name,
        },
        "from": _side(project_dir, first),
        "to": _side(project_dir, last),
        "counts": {name: sum(counts[name].values()) for name in CHANGES},
        "kinds": {
            one: {name: counts[name][one] for name in CHANGES}
            for one in entity_kinds()
            if any(counts[name][one] for name in CHANGES)
        },
        "total": total,
        "items": items,
        "next_cursor": cursor_after,
        "errors": [
            *(
                {"capture": str(project_dir / "captures" / one.folder), "error": one.error}
                for one in between
                if one.error is not None
            ),
            *reader.errors,
        ],
    }


# --- which captures ---------------------------------------------------------------------


def _folder(storage: Storage, project_dir: Path, ref: str) -> str:
    is_id = CAPTURE_ID.fullmatch(f"-{ref}") is not None
    if not is_id and not Path(ref).is_dir():
        raise UsageError(f"{ref!r}: give a capture id (cap_...) or the folder of a capture")
    if is_id and (found := _own(project_dir, ref)) is not None:
        return found
    capture = find_capture(storage, ref) if is_id else Path(ref).resolve()
    if capture.parent != (project_dir / "captures").resolve():
        raise UsageError(f"{ref} is not a capture of the project {project_dir.name}")
    return capture.name


def _own(project_dir: Path, capture_id: str) -> str | None:
    """A capture of this project by its id, finished or not."""
    for path in sorted((project_dir / "captures").glob(f"*-{capture_id}*")):
        return path.name
    return None


def _choose(
    project: str, known: list[Compared], folders: list[str], refs: Sequence[str]
) -> tuple[Compared, Compared]:
    by_folder = {one.folder: one for one in known}
    named = []
    for folder, ref in zip(folders, refs, strict=True):
        if folder not in by_folder:
            raise UsageError(f"{ref} is not finished: only finished captures are compared")
        named.append(by_folder[folder])
        if named[-1].error is not None:
            raise CaptureDamaged(f"{ref} is damaged and cannot be compared: {named[-1].error}")
    usable = [one for one in known if one.error is None]
    if len(named) > 2:
        raise UsageError("give two captures at most")
    if len(named) < 2 and len(usable) < 2:
        damaged = len(known) - len(usable)
        raise UsageError(
            f"project {project!r} has {len(usable) or 'no'} finished capture"
            f"{'' if len(usable) == 1 else 's'}{f' and {damaged} damaged' if damaged else ''}: "
            "two are needed to compare them"
        )
    if not named:
        return usable[-2], usable[-1]
    if len(named) == 1:
        named.append(usable[-1])
        if named[0] == named[1]:
            raise UsageError(
                f"{refs[0]} is the last capture of {project!r}: give an earlier one, or none "
                "to compare the last two"
            )
    if named[0] == named[1]:
        raise UsageError("give two different captures")
    first, last = sorted(named, key=known.index)
    return first, last


def _side(project_dir: Path, capture: Compared) -> dict[str, Any]:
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


# --- which objects ----------------------------------------------------------------------


def _state(known: list[Compared], first: Compared, last: Compared) -> str:
    """What a cursor stands for: the objects have other numbers after an earlier capture was
    deleted or imported."""
    made = known[: known.index(last) + 1]
    text = "\0".join([first.folder, *(f"{one.folder} {one.error is None}" for one in made)])
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _position(cursor: str | None, state: str) -> tuple[int, int]:
    if not cursor:
        return -1, 0
    found = _CURSOR.fullmatch(cursor)
    if found is None:
        raise UsageError(f"invalid cursor {cursor!r}: pass the next_cursor of a comparison")
    if found[3] != state:
        raise CapturesChanged(
            "the cursor belongs to a comparison of other captures, or the captures of the "
            "project were changed since: start again without it"
        )
    return int(found[1]), int(found[2])


def _page(
    history: History,
    first: Compared,
    last: Compared,
    chosen: tuple[str | None, str | None, Key | None],
    limit: int,
    after: tuple[int, int],
) -> tuple[dict[str, Counter[str]], list[Difference], int, bool]:
    """How many objects of each kind differ and how, and the page of those that are chosen:
    the new ones first, then by the order in which the project saw them."""
    change, kind, item = chosen
    counts: dict[str, Counter[str]] = {name: Counter() for name in CHANGES}

    def place(one: Difference) -> tuple[int, int]:
        return CHANGES.index(one.what), one.number

    def listed() -> Iterator[Difference]:
        for one in history.between(first.folder, last.folder):
            counts[one.what][one.kind] += 1
            if (
                change in (None, one.what)
                and kind in (None, one.kind)
                and item in (None, (one.kind, one.native_id))
                and place(one) > after
            ):
                yield one

    page = heapq.nsmallest(limit + 1, listed(), key=place)
    total = sum(
        count
        for name, of_kinds in counts.items()
        for one, count in of_kinds.items()
        if change in (None, name) and kind in (None, one)
    )
    if item is not None:
        total = len(page)
    return counts, page[:limit], total, len(page) > limit


# --- what the packages have of them -----------------------------------------------------


class _Reader:
    """Reads the versions of a page of objects. A package is read as a stream, once for its
    objects and once more for the names of their attachments."""

    def __init__(self, captures: Path, known: list[Compared]) -> None:
        self.captures = captures
        self.reports = {one.folder: one.reports for one in known}
        self.ids = {one.folder: one.capture_id for one in known}
        self.errors: list[dict[str, str]] = []

    def items(
        self, page: list[Difference], first: Compared, last: Compared, texts: bool
    ) -> list[dict[str, Any]]:
        # what is back was gone at the first moment, so an earlier capture has it
        before = self._versions(first.folder, page, lambda one: one.before, {"returned"})
        after = self._versions(last.folder, page, lambda one: one.after, set())
        pairs = [(one, before.get(one.number), after.get(one.number)) for one in page]
        attached = self._attached(
            {
                one.number: (old, new)
                for one, old, new in pairs
                if one.kind in WITH_ATTACHMENTS
                and old is not None
                and new is not None
                # as in the history: others do not say whether a photo is only not saved
                and self.reports[old.folder]
                and self.reports[new.folder]
            }
        )
        return [
            self._item(one, old, new, attached.get(one.number), texts) for one, old, new in pairs
        ]

    def _versions(
        self,
        folder: str,
        page: list[Difference],
        kept: Callable[[Difference], tuple[str, str] | None],
        not_there: set[str],
    ) -> dict[int, _Version]:
        """The versions of one moment, by the number of the object: from the capture that was
        made then, or from the one that saved this version, when it is not there."""
        wanted = {
            (one.kind, one.native_id): one.number
            for one in page
            if kept(one) is not None and one.what not in not_there
        }
        found = {
            wanted[key]: _Version(folder, entity)
            for key, entity in self._find(folder, set(wanted), _key).items()
        }
        others: dict[str, dict[str, int]] = {}
        for one in page:
            place = kept(one)
            if place is not None and one.number not in found:
                others.setdefault(place[0], {})[place[1]] = one.number
        for other, ids in others.items():
            for entity_id, entity in self._find(other, set(ids), _id).items():
                found[ids[entity_id]] = _Version(other, entity)
        return found

    def _find[T](
        self, folder: str, wanted: set[T], name: Callable[[dict[str, Any]], T]
    ) -> dict[T, dict[str, Any]]:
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
            # the list of the history stays right, only what it was called is not known
            self._tell(folder, exc)
        return found

    def _tell(self, folder: str, exc: BaseException) -> None:
        error = {"capture": str(self.captures / folder), "error": str(exc)}
        if error not in self.errors:
            self.errors.append(error)

    def _attached(
        self, versions: dict[int, tuple[_Version, _Version]]
    ) -> dict[int, dict[str, list[dict[str, Any]]]]:
        """The attachments that only one of two versions has, by the number of the object."""
        ids: dict[str, set[str]] = {}
        for version in (one for both in versions.values() for one in both):
            ids.setdefault(version.folder, set()).update(_attachments(version.entity))
        names: dict[str, dict[str, Any]] = {}
        for folder, wanted in ids.items():
            names |= self._find(folder, wanted, _id)
        only: dict[int, tuple[dict[Key, Any], dict[Key, Any]]] = {}
        for number, both in versions.items():
            old, new = (
                {
                    _key(names[one]): names[one]
                    for one in _attachments(version.entity)
                    if one in names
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

    def _named(self, folder: str, keys: set[Key]) -> set[Key]:
        """Those of these objects that a capture saw and did not save."""
        path = self.captures / folder / "data" / CHECKED
        if not keys or not path.exists():
            return set()
        try:
            return {
                (kind, storable(native_id))
                for kind, native_id, state, _ in read_checked(path)
                if state != GONE and (kind, storable(native_id)) in keys
            }
        except (*DAMAGED, OSError) as exc:
            self._tell(folder, exc)
            return set()

    def _item(
        self,
        one: Difference,
        before: _Version | None,
        after: _Version | None,
        attached: dict[str, list[dict[str, Any]]] | None,
        texts: bool,
    ) -> dict[str, Any]:
        newest = after or before
        entity = newest.entity if newest is not None else {}
        title, text = _line(entity.get("title")), _line(entity.get("text"))
        item: dict[str, Any] = {
            "change": one.what,
            "kind": one.kind,
            "native_id": one.native_id,
            "url": _line(entity.get("url"), None),
            "title": title,
            "snippet": text if title is None else None,
            "created_at": _line(entity.get("created_at")),
            "before": self._version(before),
            "after": self._version(after),
        }
        if before is None or after is None:
            return item
        item["fields"] = edited_fields(before.entity, after.entity)
        if attached is not None:
            item["fields"].append("attachments")
            item["attachments"] = attached
        if texts and "text" in item["fields"]:
            item["places"] = compare_texts(
                *(str(version.entity.get("text") or "") for version in (before, after))
            )
        return item

    def _version(self, version: _Version | None) -> dict[str, Any] | None:
        if version is None:
            return None
        entity = version.entity
        file, place = entity.get("file") or {}, place_of(entity)
        size = file.get("size", (entity.get("extra") or {}).get("size"))
        return {
            "capture_id": self.ids[version.folder],
            "entity_id": entity.get("id"),
            "title": _line(entity.get("title")),
            "file": {"size": size if isinstance(size, int) else None, "sha256": place.sha256}
            if place is not None and place.sha256
            else None,
        }


def _key(entity: dict[str, Any]) -> Key:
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
    kind, native_id = _key(entity)
    return {"kind": kind, "native_id": native_id, "title": _line(entity.get("title"))}


def _line(value: Any, limit: int | None = TITLE_CHARS) -> str | None:
    return (clean(value)[:limit] or None) if isinstance(value, str) else None


__all__ = ["DEFAULT_LIMIT", "CaptureDamaged", "CapturesChanged", "compare_captures"]
