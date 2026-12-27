"""What a capture checked at its source besides what it saved (FR-VER-04, ADR-0049).

Two things, and both are observations: ``data/normalized/checked.jsonl.gz`` has a line for
every object that the source named or answered about and that the capture did not save, and
``coverage.checked`` of the manifest has the areas that were looked through as a whole. What
follows from them, that an object is new or gone, is no matter of a capture: :mod:`.history`
finds it by comparing the captures of a project.
"""

from __future__ import annotations

import gzip
import json
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

import maruvan_schemas

from .ids import is_capture_id
from .warc import mask_url

CHECKED = "normalized/checked.jsonl.gz"
"""Under ``data/`` of a package."""
SAME, PRESENT, GONE = "same", "present", "gone"
STATES = (SAME, PRESENT, GONE)
LISTING, RANGE, PART = "listing", "range", "part"
"""How an area was checked. ``part``: not as a whole, so nothing is gone because of it; it only
says what the capture looked at."""


@dataclass(frozen=True)
class Area:
    """An entry of ``coverage.checked``: whatever it holds and the capture does not name is
    not in the source any more."""

    kinds: frozenset[str]
    by: str
    of: str | None = None
    """``native_id`` of the root; ``None`` is the whole address of the project."""
    excluded: frozenset[str] = frozenset()
    """Branches that could not be read."""
    only: Mapping[str, frozenset[str]] = field(default_factory=dict)
    """What the project chose of the whole address, such as the namespaces of a wiki: the
    area holds only what has one of the values of every name."""
    first: int = 0
    last: int = 0
    """The numbers of a range: an object N has the ``native_id`` ``OF/N``."""


class Line(NamedTuple):
    """A line of :data:`CHECKED`."""

    kind: str
    native_id: str
    state: str
    parent: tuple[str, str] | None = None
    """What it belongs to, by its kind and ``native_id``."""
    capture: str | None = None
    """Of an object that is the ``same``: the capture that has its content."""
    found: tuple[str, str | None] | None = None
    """Of an object that is gone and that this capture did not ask about: the earlier capture
    that did not find it, and the time of that one."""
    about: Mapping[str, Any] = {}
    """The line as it is, with what the source says of the object now."""


@cache
def _kinds() -> frozenset[str]:
    return frozenset(maruvan_schemas.load("entity")["properties"]["kind"]["enum"])


def masked_id(native_id: str) -> str:
    """As an entity has it: the secrets of an address in it are masked (FR-REC-02)."""
    try:
        return mask_url(native_id) if "://" in native_id else native_id
    except ValueError:  # not an address, whatever it looks like
        return native_id


def line_problem(line: Any) -> str | None:
    """Why a line of a strategy cannot go into the package, or ``None``."""
    if not isinstance(line, Mapping):
        return f"a checked object is not a mapping: {line!r}"
    if line.get("kind") not in _kinds():
        return f"a checked object has the kind {line.get('kind')!r}"
    if not isinstance(line.get("native_id"), str) or not line["native_id"]:
        return f"a checked object of kind {line['kind']} has no native_id"
    if line.get("state") not in STATES:
        return f"{line['native_id']}: the state {line.get('state')!r} is not in {STATES}"
    if line["state"] == SAME and not is_capture_id(line.get("capture")):
        return f"{line['native_id']}: no capture is said to have its content"
    if line["state"] == GONE and "capture" in line and not is_capture_id(line["capture"]):
        return f"{line['native_id']}: {line['capture']!r} is said to have found that it is gone"
    if "parent" in line and _parent(line) is None:
        return f"{line['native_id']}: it belongs to {line['parent']!r}"
    return None


def _parent(line: Mapping[str, Any]) -> tuple[str, str] | None:
    parent = line.get("parent")
    if not isinstance(parent, Mapping):
        return None
    kind, native_id = parent.get("kind"), parent.get("native_id")
    if kind not in _kinds() or not isinstance(native_id, str) or not native_id:
        return None
    return kind, native_id


def read_area(entry: Any) -> Area:
    """An area as the manifest has it; ``ValueError`` when it does not say what was checked."""
    if not isinstance(entry, Mapping):
        raise ValueError(f"a checked area is not a mapping: {entry!r}")
    kinds, by, of = entry.get("kinds"), entry.get("by"), entry.get("of")
    if not isinstance(kinds, list) or not kinds or not set(kinds) <= _kinds():
        raise ValueError(f"a checked area has the kinds {kinds!r}")
    if by not in (LISTING, RANGE, PART):
        raise ValueError(f"a checked area was checked by {by!r}")
    if of is not None and (not isinstance(of, str) or not of):
        raise ValueError(f"a checked area starts at {of!r}")
    if by == RANGE:
        first, last = entry.get("from"), entry.get("to")
        if of is None or type(first) is not int or type(last) is not int:
            raise ValueError("a checked range needs of, from and to")
        return Area(frozenset(kinds), RANGE, of, first=first, last=last)
    excluded = entry.get("except") or []
    if not isinstance(excluded, list) or not all(isinstance(one, str) and one for one in excluded):
        raise ValueError(f"the exceptions of a checked area are {excluded!r}")
    only = entry.get("only") or {}
    if (
        not isinstance(only, Mapping)
        or (only and of is not None)
        or not all(
            isinstance(values, list) and all(isinstance(one, str) for one in values)
            for values in only.values()
        )
    ):
        raise ValueError(f"a checked area holds only {only!r}")
    chosen = {name: frozenset(values) for name, values in only.items()}
    return Area(frozenset(kinds), by, of, frozenset(excluded), chosen)


class Written(NamedTuple):
    lines: int
    same: dict[str, int]
    """How many objects of each kind did not change."""
    problem: str | None
    """The first one, when some lines were wrong. Those are left out, so the areas of the
    capture prove nothing any more."""


def write_checked(path: Path, lines: Iterable[Mapping[str, Any]]) -> Written:
    """Write the lines of a strategy."""
    count, same, problem = 0, Counter[str](), None
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for line in lines:  # may be a generator, like the entities
            wrong = line_problem(line)
            if wrong is not None:
                problem = problem or wrong
                continue
            line = {**line, "native_id": masked_id(line["native_id"])}
            if (parent := _parent(line)) is not None:
                line["parent"] = {"kind": parent[0], "native_id": masked_id(parent[1])}
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
            count += 1
            if line["state"] == SAME:
                same[line["kind"]] += 1
    return Written(count, dict(same), problem)


def read_checked(path: Path) -> Iterator[Line]:
    """Every line. A state that this Maruvan does not know counts as present: the source named
    the object, so it is not gone. So does ``same`` when it is not said which capture has the
    content."""
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for text in fh:
            if not text.strip():
                continue
            line = json.loads(text)
            if not isinstance(line, dict):
                raise ValueError(f"{path.name}: a line is not an object")
            kind, native_id = line.get("kind"), line.get("native_id")
            if not isinstance(kind, str) or not isinstance(native_id, str):
                raise ValueError(f"{path.name}: a line names no object")
            state, capture = line.get("state"), line.get("capture")
            found = None
            if state == GONE and is_capture_id(capture):
                since = line.get("since")
                found = (str(capture), since if isinstance(since, str) else None)
            if state != SAME:
                capture = None
            elif not is_capture_id(capture):
                state, capture = PRESENT, None
            state = state if state in STATES else PRESENT
            yield Line(kind, native_id, state, _parent(line), capture, found, line)


__all__ = [
    "CHECKED",
    "GONE",
    "LISTING",
    "PART",
    "PRESENT",
    "RANGE",
    "SAME",
    "STATES",
    "Area",
    "Line",
    "Written",
    "line_problem",
    "masked_id",
    "read_area",
    "read_checked",
    "write_checked",
]
