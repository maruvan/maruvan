"""Two captures of a project side by side (FR-DIFF-01…03, FR-DIFF-05, AC-27).

The history of the project (:mod:`.history`, ADR-0049) knows what differs between the source at
two moments: not the entities that one package has and the other has not, because a capture that
missed a page does not say that the page is gone. This module takes one page of those objects
and reads their versions from the packages (:mod:`.versions`): the title, the address, the file
with its hash, the attachments, and the places where the text differs. A page may look different
with the same text, so the screenshots of both captures are listed apart from the objects, whether
something differs or not (:mod:`.screenshots`). ``maruvan captures diff``
prints the document of :func:`compare_captures`; the interface shows the same one.
"""

from __future__ import annotations

import heapq
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from .errors import UsageError
from .history import CHANGES, Compared, Difference, History, Progress
from .query import entity_kinds
from .screenshots import compare_screenshots
from .storage import Storage
from .versions import (
    DEFAULT_LIMIT,
    CaptureDamaged,
    CapturesChanged,
    Key,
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

_CURSOR = re.compile(r"(\d{1,2})\.(\d{1,18}):([0-9a-f]{12})")


def compare_captures(
    storage: Storage,
    project_dir: Path,
    captures: Sequence[str] = (),
    *,
    change: str | None = None,
    kind: str | None = None,
    item: Key | None = None,
    texts: bool = False,
    screenshots: bool = True,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """What is new, changed, gone, back or missing between two captures of a project, the
    document of ``maruvan captures diff --json``.

    ``captures`` are ids or folders, in any order: the one that was made first is the first.
    One is compared with the last capture of the project; without any, the last two are
    compared. ``change`` and ``kind`` choose what is listed, or ``item`` one object, ``texts``
    adds where the texts differ, ``cursor`` is the ``next_cursor`` of the page before. The
    first page has the ``screenshots`` of both, if they are wanted."""
    check_choice("change", change, CHANGES)
    check_page(kind, limit)
    folders = [capture_folder(storage, project_dir, ref) for ref in captures]
    with reading_history(storage, project_dir, progress) as history:
        known = history.captures()
        first, last = _choose(project_dir.name, known, folders, captures)
        state = cursor_state(known, first, last)
        after = _position(cursor, state)
        counts, page, total, more = _page(history, first, last, (change, kind, item), limit, after)
    versions = Versions(project_dir, known)
    items = _items(versions, page, first, last, texts)
    cursor_after = f"{CHANGES.index(page[-1].what)}.{page[-1].number}:{state}" if more else None
    return {
        "project": about_project(history, project_dir),
        "from": about_capture(project_dir, first),
        "to": about_capture(project_dir, last),
        "counts": {name: sum(counts[name].values()) for name in CHANGES},
        "kinds": {
            one: {name: counts[name][one] for name in CHANGES}
            for one in entity_kinds()
            if any(counts[name][one] for name in CHANGES)
        },
        "total": total,
        "items": items,
        "next_cursor": cursor_after,
        "screenshots": compare_screenshots(
            *(versions.captures / side.folder for side in (first, last))
        )
        if screenshots and cursor is None and item is None
        else [],
        "errors": [
            *damaged_captures(project_dir, known[known.index(first) : known.index(last) + 1]),
            *versions.errors,
        ],
    }


# --- which captures ---------------------------------------------------------------------


def _choose(
    project: str, known: list[Compared], folders: list[str], refs: Sequence[str]
) -> tuple[Compared, Compared]:
    named = [
        finished_capture(known, folder, ref) for folder, ref in zip(folders, refs, strict=True)
    ]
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


# --- which objects ----------------------------------------------------------------------


def _position(cursor: str | None, state: str) -> tuple[int, int]:
    if not cursor:
        return -1, 0
    found = _CURSOR.fullmatch(cursor)
    if found is None:
        raise UsageError(f"invalid cursor {cursor!r}: pass the next_cursor of a comparison")
    check_cursor(found[3], state)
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


def _items(
    versions: Versions, page: list[Difference], first: Compared, last: Compared, texts: bool
) -> list[dict[str, Any]]:
    before, after = (
        versions.at(
            side.folder,
            {
                one.number: ((one.kind, one.native_id), place)
                for one in page
                if (place := getattr(one, name)) is not None
            },
            away,
        )
        for side, name, away in (
            # what is back was gone at the first moment, so an earlier capture has it
            (first, "before", {one.number for one in page if one.what == "returned"}),
            (last, "after", set[int]()),
        )
    )
    old_away, new_away = (
        versions.elsewhere(
            side.folder,
            {
                one.number: ((one.kind, one.native_id), away)
                for one in page
                if (away := getattr(one, name)) is not None
            },
        )
        for side, name in ((first, "before_away"), (last, "after_away"))
    )
    attached = versions.attached(
        {number: (before[number], after[number]) for number in before.keys() & after.keys()}
    )
    items = []
    for one in page:
        old, new = before.get(one.number), after.get(one.number)
        was, now = old_away.get(one.number) or old, new_away.get(one.number) or new
        items.append(
            {
                "change": one.what,
                **about_object(one.kind, one.native_id, now or was),
                "before": versions.about(was),
                "after": versions.about(now),
                **(
                    differences(old, new, attached.get(one.number), texts)
                    if old is not None and new is not None
                    else {}
                ),
            }
        )
    return items


__all__ = ["DEFAULT_LIMIT", "CaptureDamaged", "CapturesChanged", "compare_captures"]
