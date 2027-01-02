"""A project at a moment and over all its captures, and the history of one object (FR-VER-06,
FR-DIFF-04).

Both are read from the history of the project (:mod:`.history`, ADR-0049) and from the packages
(:mod:`.versions`). What the project had at the time of a capture is what the captures up to
that one say together: a capture that missed a page, or only named a file that did not change,
does not have it in its own package. What only a later capture found out is not told: an object
that disappeared with many others is *missing* at the time of the first capture without it,
also when the next one confirmed that it is gone.

``maruvan captures state``, ``maruvan captures timeline`` and ``maruvan captures history`` print
the documents of :func:`project_state`, :func:`project_timeline` and :func:`object_history`. The
viewers of the interface put :func:`object_marks` next to what they show.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import UsageError
from .history import CHANGES, STATES, Compared, History, Progress
from .query import day_of, end_of, entity_kinds
from .storage import Storage
from .versions import (
    DEFAULT_LIMIT,
    Elsewhere,
    Key,
    Version,
    Versions,
    about_capture,
    about_object,
    about_project,
    capture_folder,
    check_choice,
    check_cursor,
    check_page,
    cursor_state,
    damaged_captures,
    differences,
    finished_capture,
    reading_history,
)

OBJECT_STATES = tuple(STATES.values())
"""``there``, ``missing`` and ``gone``."""
_THERE, _, _GONE = OBJECT_STATES
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_CURSOR = re.compile(r"(\d{1,18}):([0-9a-f]{12})")


def project_state(
    storage: Storage,
    project_dir: Path,
    at: str | None = None,
    *,
    state: str | None = None,
    kind: str | None = None,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """What a project had at the time of a capture, the document of
    ``maruvan captures state --json``.

    ``at`` is the id or the folder of a capture, or a day on the clock of this computer, which
    stands for the last capture made by its end; without it, the last capture. What was gone by
    then is only counted, unless ``state`` asks for it; ``kind`` narrows the list too, and
    ``cursor`` is the ``next_cursor`` of the page before. With the ``limit`` 0 no package is
    read: only the counts are asked for."""
    check_choice("state", state, OBJECT_STATES)
    check_page(kind, limit, least=0)
    day = at if at is not None and _DAY.fullmatch(at) else None
    folder = capture_folder(storage, project_dir, at) if at is not None and day is None else None
    if day is not None:
        day_of(day)
    counts: dict[str, Counter[str]] = {name: Counter() for name in OBJECT_STATES}
    listed = [state] if state is not None else [one for one in OBJECT_STATES if one != _GONE]
    page: list[tuple[int, Key, str]] = []
    with reading_history(storage, project_dir, progress) as history:
        known = history.captures()
        if folder is not None:
            capture = finished_capture(known, folder, str(at))
            by_then = known[: known.index(capture) + 1]
        else:
            capture, by_then = _last(project_dir.name, known, day)
        stamp = cursor_state(known, capture, capture)
        after = _position(cursor, stamp)
        for number, of_kind, native_id, now in history.standing(capture.folder):
            counts[now][of_kind] += 1
            if now in listed and kind in (None, of_kind) and number > after and len(page) <= limit:
                page.append((number, (of_kind, native_id), now))
        more = len(page) > limit
        page = page[:limit]
        told = history.told(capture.folder, [number for number, *_ in page])
    versions = Versions(project_dir, known)
    found: dict[int, Version | Elsewhere] = {
        **versions.at(
            capture.folder,
            {number: (key, place) for number, key, _ in page if (place := told[number].version)},
            {number for number, _, now in page if now != _THERE},
        ),
        **versions.elsewhere(
            capture.folder,
            {number: (key, away) for number, key, _ in page if (away := told[number].away)},
        ),
    }
    return {
        "project": about_project(history, project_dir),
        "at": about_capture(project_dir, capture),
        "counts": {name: sum(counts[name].values()) for name in OBJECT_STATES},
        "kinds": {
            one: {name: counts[name][one] for name in OBJECT_STATES}
            for one in entity_kinds()
            if any(counts[name][one] for name in OBJECT_STATES)
        },
        "total": sum(
            count for name in listed for one, count in counts[name].items() if kind in (None, one)
        ),
        "items": [
            {
                "state": now,
                **about_object(*key, found.get(number)),
                "first_seen_at": told[number].first_seen_at,
                "changed_at": told[number].changed_at,
                "deleted_detected_at": told[number].deleted_detected_at,
                "version": versions.about(found.get(number)),
            }
            for number, key, now in page
        ],
        "next_cursor": f"{page[-1][0] if page else after}:{stamp}" if more else None,
        "errors": [*damaged_captures(project_dir, by_then), *versions.errors],
    }


def project_timeline(
    storage: Storage, project_dir: Path, *, progress: Progress | None = None
) -> dict[str, Any]:
    """How many objects a project had at the time of each capture and how many the capture found
    changed, the oldest first: the document of ``maruvan captures timeline --json``. The
    ``counts`` of a capture are those of :func:`project_state`. No package is read."""
    with reading_history(storage, project_dir, progress) as history:
        known, numbers = history.captures(), history.numbers()
    order = entity_kinds()
    captures = []
    for one in known:
        if one.error is not None:
            continue
        kinds = numbers[one.folder]
        captures.append(
            {
                "capture_id": one.capture_id,
                "started_at": one.started_at,
                "checked": one.reports,
                "counts": _sums(kinds, "counts", OBJECT_STATES),
                "changes": _sums(kinds, "changes", CHANGES),
                "kinds": {kind: kinds[kind] for kind in order if kind in kinds},
            }
        )
    return {
        "project": about_project(history, project_dir),
        "captures": captures,
        "errors": damaged_captures(project_dir, known),
    }


def _sums(
    kinds: dict[str, dict[str, dict[str, int]]], part: str, names: Sequence[str]
) -> dict[str, int]:
    return {name: sum(one[part][name] for one in kinds.values()) for name in names}


def _last(
    project: str, known: Sequence[Compared], day: str | None
) -> tuple[Compared, list[Compared]]:
    """The last capture of a project, or the last one made by the end of a day, and all that
    were made by then."""
    made = [one for one in known if day is None or _by_the_end_of(day, one)]
    usable = [one for one in made if one.error is None]
    if usable:
        return usable[-1], made
    damaged = f", only {len(made)} damaged" if made else ""
    if day is None:
        raise UsageError(f"project {project!r} has no finished capture{damaged}")
    first = next((one.started_at for one in known if one.error is None), None)
    raise UsageError(
        f"project {project!r} has no finished capture made by {day}{damaged}"
        + (f": the first one is of {first}" if first else "")
    )


def _by_the_end_of(day: str, capture: Compared) -> bool:
    # of a damaged capture only the folder is known, which begins with the same time
    started = capture.started_at or capture.folder.split("-", 1)[0]
    try:
        return datetime.fromisoformat(started).timestamp() < end_of(day_of(day))
    except ValueError:
        return False


def _position(cursor: str | None, stamp: str) -> int:
    if not cursor:
        return 0
    found = _CURSOR.fullmatch(cursor)
    if found is None:
        raise UsageError(f"invalid cursor {cursor!r}: pass the next_cursor of a state")
    check_cursor(found[2], stamp)
    return int(found[1])


# --- one object -------------------------------------------------------------------------


def object_marks(
    storage: Storage,
    project_dir: Path,
    keys: Collection[Key],
    *,
    progress: Progress | None = None,
) -> dict[Key, dict[str, Any]]:
    """What all captures of a project together say of these objects, without reading a package:
    whether the source still has them, when they were changed last, since when they are gone,
    and how often a capture found them changed, gone or back (``turns``). An object that no
    capture knows is left out."""
    with reading_history(storage, project_dir, progress) as history:
        found = history.find(keys)
        if not found:
            return {}
        told = history.told(history.captures()[-1].folder, [number for number, _ in found.values()])
    return {
        key: {
            "state": state,
            "changed_at": told[number].changed_at,
            "deleted_detected_at": told[number].deleted_detected_at,
            "turns": told[number].turns,
        }
        for key, (number, state) in found.items()
    }


def object_history(
    storage: Storage,
    project_dir: Path,
    ref: str,
    *,
    kind: str | None = None,
    texts: bool = False,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """When an object of a project came, changed and went, and its versions, the document of
    ``maruvan captures history --json``.

    ``ref`` is its ``native_id`` or its address, ``kind`` tells apart objects that share it,
    ``texts`` adds where the text differs from the version before."""
    check_choice("kind", kind, entity_kinds())
    with reading_history(storage, project_dir, progress) as history:
        known = history.captures()
        versions = Versions(project_dir, known)
        key = _choose(project_dir.name, ref, kind, _objects(history, versions, ref))
        found = history.entity(*key)
    assert found is not None
    started = {one.capture_id: one.started_at for one in known}
    saved = versions.of(
        {
            number: (event["held_by"], event["entity_id"])
            for number, event in enumerate(found["events"])
            if event["entity_id"] is not None
        }
    )
    away = {
        number: one
        for number, event in enumerate(found["events"])
        if event["away"] is not None
        for one in versions.elsewhere(event["folder"], {number: (key, event["away"])}).values()
    }
    order = sorted(saved)
    before = dict(zip(order[1:], order, strict=False))
    last = max((*saved, *away), default=-1)
    attached = versions.attached(
        {number: (saved[earlier], saved[number]) for number, earlier in before.items()}
    )
    edits = [one["started_at"] for one in found["events"] if one["edited"]]
    return {
        "project": about_project(history, project_dir),
        "object": {
            "state": found["state"],
            **about_object(*key, away.get(last) or saved.get(last)),
            "first_seen_at": started[found["first_seen_capture_id"]],
            "last_seen_at": started[found["last_seen_capture_id"]],
            "changed_at": edits[-1] if edits else None,
            "deleted_detected_at": found["deleted_detected_at"],
        },
        "events": [
            {
                "event": event["event"],
                "capture_id": event["capture_id"],
                "started_at": event["started_at"],
                "version": versions.about(away.get(number) or saved.get(number)),
                **(
                    differences(saved[before[number]], saved[number], attached.get(number), texts)
                    if number in before
                    else {}
                ),
            }
            for number, event in enumerate(found["events"])
        ],
        "errors": [*damaged_captures(project_dir, known), *versions.errors],
    }


def _objects(history: History, versions: Versions, ref: str) -> list[Key]:
    """The objects that ``ref`` names: by their ``native_id``, or by the address that the last
    capture which saved them gives."""
    own = [(kind, ref) for kind in history.kinds_of(ref)]
    if own or "://" not in ref:
        return own
    wanted = {(kind, ref) for kind in entity_kinds()}
    found: dict[Key, None] = {}
    for folder in history.last_saved():
        here = versions.find(folder, wanted, _address)
        found |= {(kind, str(entity.get("native_id"))): None for (kind, _), entity in here.items()}
        if found:
            break
    return list(found)


def _address(entity: dict[str, Any]) -> Key:
    return str(entity.get("kind")), str(entity.get("url"))


def _choose(project: str, ref: str, kind: str | None, objects: list[Key]) -> Key:
    chosen = [one for one in objects if kind in (None, one[0])]
    if len(chosen) == 1:
        return chosen[0]
    if chosen:
        kinds = ", ".join(sorted({one for one, _ in chosen}))
        raise UsageError(f"{ref!r} is the name of several objects: add --kind, one of {kinds}")
    if objects:
        raise UsageError(f"{ref!r} is no {kind}, but a {objects[0][0]}")
    raise UsageError(
        f"no capture of {project!r} has {ref!r}: give the address of an object, or its native_id "
        "as `maruvan captures state` lists it"
    )


__all__ = [
    "DEFAULT_LIMIT",
    "OBJECT_STATES",
    "object_history",
    "object_marks",
    "project_state",
    "project_timeline",
]
