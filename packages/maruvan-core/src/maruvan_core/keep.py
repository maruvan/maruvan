"""Which captures of a project stay (FR-SCH-06, ADR-0052).

The section ``keep`` of a project file has the rules: the last N captures, and one a day, a week,
a month or a year for so many of them. Without the section everything stays. After a new
capture the others go into the trash of the storage; nothing is deleted for good, that is
``maruvan trash empty``.

An archive is not a backup: a page that the source took away may be only in an old capture. So
some captures stay whatever the rules say:

- one that has the last copy of something, unless ``only_copies: false`` lets it go;
- one with an annotation, which somebody found worth a word (FR-STO-15);
- one that alone says what is gone, until the next capture takes that over (``Previous.gone``);
- one that incremental captures cannot be read without (FR-VER-08).

A partial capture never takes the place of a complete one: the rules count all captures, and once
more only the complete ones. A project with a damaged capture is left alone, because nobody
can say what that one still has.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from .catalog import Catalog, last_checks, list_annotations
from .chain import needed_by
from .export import MANIFEST, capture_dirs
from .history import open_history
from .plugin_api import Strategy
from .project import KEEP_COUNTS, Problem, ProjectFileError, load_project
from .project_edit import need_format, put_section, rewrite
from .storage import Storage, read_id
from .transfer import InvalidProject, change_stored
from .trash import KEEP_DAYS, TrashItem, list_trash, trash_captures
from .units import human_bytes

FORMAT = "1.3"
"""The version of the project format that has the section."""
ALL: Literal["all"] = "all"
Count = int | Literal["all"] | None

PERIODS: dict[str, Callable[[dt.date], Any]] = {
    "daily": lambda day: day,
    "weekly": lambda day: day.isocalendar()[:2],
    "monthly": lambda day: (day.year, day.month),
    "yearly": lambda day: day.year,
}
UNITS = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}
BY_RULES = "keep"
"""The ``reason`` of what the rules put into the trash."""


@dataclass(frozen=True)
class KeepRules:
    """How many captures stay of each kind; None: this rule keeps none."""

    last: int | None = None
    daily: Count = None
    """The last capture of a day, for so many days that have one; ``all``: of every day."""
    weekly: Count = None
    monthly: Count = None
    yearly: Count = None
    only_copies: bool = True
    """A capture with the last copy of something stays."""

    @classmethod
    def of(cls, project: Mapping[str, Any]) -> KeepRules | None:
        """The rules of a checked project file; None when everything stays."""
        section = project.get("keep")
        if not isinstance(section, Mapping):
            return None
        rules = cls(
            **{name: section.get(name) for name in KEEP_COUNTS},
            only_copies=section.get("only_copies", True),
        )
        return rules if rules.counts() else None  # no rule names a capture: never take all

    def counts(self) -> dict[str, int | Literal["all"]]:
        """The rules that keep something."""
        named = {name: getattr(self, name) for name in KEEP_COUNTS}
        return {name: count for name, count in named.items() if count is not None}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def section(self) -> dict[str, Any]:
        """The rules as a project file has them."""
        return {**self.counts(), **({} if self.only_copies else {"only_copies": False})}

    def words(self) -> str:
        """The rules as a sentence goes on: "the last 5, one a day for 30 days"."""
        said = []
        for name, count in self.counts().items():
            if name == "last":
                said.append("the last one" if count == 1 else f"the last {count}")
            elif count == ALL:
                said.append(f"one a {UNITS[name]}")
            else:
                many = "" if count == 1 else "s"
                said.append(f"one a {UNITS[name]} for {count} {UNITS[name]}{many}")
        if self.only_copies:
            said.append("those with the last copy of something")
        return ", ".join(said)


@dataclass(frozen=True)
class Kept:
    """What the rules say of one capture."""

    folder: Path
    capture_id: str
    started_at: str
    status: str
    reasons: tuple[str, ...] = ()
    """Why it stays: names of rules, ``only_copies``, ``annotated``, ``proof`` or ``needed``; empty
    when it goes."""
    objects: int = 0
    """With ``only_copies``: of how many objects it has the last copy; with ``proof``: how many
    it alone knows to be gone, or not found."""

    @property
    def stays(self) -> bool:
        return bool(self.reasons)

    def to_dict(self) -> dict[str, Any]:
        return {
            "capture_id": self.capture_id,
            "path": str(self.folder),
            "started_at": self.started_at,
            "status": self.status,
            "stays": self.stays,
            "reasons": list(self.reasons),
            "objects": self.objects,
        }


@dataclass(frozen=True)
class Plan:
    """What the rules say of the finished captures of a project, the newest first."""

    captures: tuple[Kept, ...] = ()
    blocked: str | None = None
    """Why nothing may go now, whatever the rules say."""
    goes: tuple[Kept, ...] = field(init=False)

    def __post_init__(self) -> None:
        gone = () if self.blocked else tuple(one for one in self.captures if not one.stays)
        object.__setattr__(self, "goes", gone)


@dataclass(frozen=True)
class _Made:
    folder: Path
    capture_id: str
    started_at: str
    status: str
    day: dt.date

    @classmethod
    def read(cls, folder: Path, zone: dt.tzinfo | None) -> _Made:
        told = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        started = str(told["started_at"])
        moment = dt.datetime.fromisoformat(started.replace("Z", "+00:00"))
        return cls(
            folder,
            str(told["capture_id"]),
            started,
            str(told["status"]),
            moment.astimezone(zone).date(),
        )


def plan_captures(
    catalog: Catalog,
    storage: Storage,
    project_dir: Path,
    rules: KeepRules | None,
    *,
    zone: dt.tzinfo | None = None,
) -> Plan:
    """Which captures of a project stay and why, and which go. Days are those of this computer,
    or of ``zone``. Nothing is changed."""
    folders = capture_dirs(project_dir)[::-1]
    try:
        made = [_Made.read(folder, zone) for folder in folders]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return Plan(blocked=f"a capture cannot be read, so all of them stay: {exc}")
    if rules is None:
        return Plan(tuple(_kept(one, ["all"]) for one in made))
    reasons: dict[str, list[str]] = {one.folder.name: [] for one in made}
    for group in (made, [one for one in made if one.status == "complete"]):
        for name, chosen in _chosen(group, rules).items():
            for one in chosen:
                if name not in reasons[one.folder.name]:
                    reasons[one.folder.name].append(name)
    for capture_id in _annotated(catalog, project_dir):
        for one in made:
            if one.capture_id == capture_id:
                reasons[one.folder.name].append("annotated")
    objects: dict[str, int] = {}
    blocked = _damaged(catalog, made)
    if made and not all(reasons.values()):
        history, stats = open_history(storage.root, project_dir)
        with history:
            copies, proofs = history.last_copies(), history.proofs()
        if stats.errors and blocked is None:
            blocked = _left_alone(Path(stats.errors[0]["capture"]).name, "is damaged")
        for reason, found in (
            ("only_copies", copies if rules.only_copies else {}),
            ("proof", proofs),
        ):
            for name, count in found.items():
                if not reasons.get(name, ["it came just now"]):
                    reasons[name].append(reason)
                    objects[name] = count
        needed = needed_by(
            project_dir / "captures", [one.folder for one in made if reasons[one.folder.name]]
        )
        for one in made:
            if one.capture_id in needed and not reasons[one.folder.name]:
                reasons[one.folder.name].append("needed")
    return Plan(
        tuple(
            _kept(one, reasons[one.folder.name], objects.get(one.folder.name, 0)) for one in made
        ),
        blocked,
    )


def _kept(one: _Made, reasons: Sequence[str], objects: int = 0) -> Kept:
    return Kept(
        one.folder, one.capture_id, one.started_at, one.status, tuple(reasons), objects=objects
    )


def _chosen(made: Sequence[_Made], rules: KeepRules) -> dict[str, list[_Made]]:
    """The captures that each rule names, of these, which are the newest first."""
    found: dict[str, list[_Made]] = {}
    for name, count in rules.counts().items():
        if name == "last":
            assert isinstance(count, int)
            found[name] = list(made[:count])
            continue
        periods: dict[Any, _Made] = {}
        for one in made:
            periods.setdefault(PERIODS[name](one.day), one)  # the last capture of the period
        found[name] = list(periods.values())[: None if count == ALL else count]
    return found


def _annotated(catalog: Catalog, project_dir: Path) -> set[str]:
    """The captures that somebody wrote about, or about something in them."""
    project_id = read_id((project_dir / "project.yaml").read_text(encoding="utf-8"))
    if project_id is None:
        return set()
    items = list_annotations(catalog, ("project_id", project_id))
    return {one["target"]["capture_id"] for one in items if one["target"]["capture_id"]}


def _damaged(catalog: Catalog, made: Sequence[_Made]) -> str | None:
    checks = last_checks(catalog)
    for one in made:
        if one.capture_id in checks and not checks[one.capture_id]["valid"]:
            return _left_alone(one.capture_id, "is damaged (`maruvan verify`)")
    return None


def _left_alone(capture: str, why: str) -> str:
    return f"the capture {capture} {why}, so all captures of the project stay"


def move_out(storage: Storage, project_dir: Path, plan: Plan) -> list[TrashItem]:
    """Put what goes by a plan into the trash. The catalog and the history follow with
    ``sync_project`` and ``record_changes``.

    A capture that came since the plan was made and needs one of them stops the move
    (:class:`~.trash.CaptureNeeded`), and nothing goes."""
    if not plan.goes:
        return []
    return trash_captures(storage, [one.folder for one in plan.goes], reason=BY_RULES)


def told(items: Sequence[TrashItem]) -> str:
    """One line about captures that went by the rules."""
    size = human_bytes(sum(item.bytes for item in items))
    many = f"{len(items)} captures" if len(items) > 1 else "1 capture"
    return f"{many} ({size}) moved to the trash by the rules of the project (keep)"


def expired_note(storage: Storage) -> str | None:
    """How much the trash has had for 30 days: the disk gets its space back only when the user
    empties the trash (FR-STO-09)."""
    old = [item for item in list_trash(storage) if item.expired()]
    if not old:
        return None
    size = human_bytes(sum(item.bytes for item in old))
    return (
        f"the trash has {size} from {KEEP_DAYS} days ago or earlier: "
        "`maruvan trash empty --expired` deletes that for good"
    )


# --- the project file -------------------------------------------------------------------


def stored_keep(folder: Path) -> KeepRules | None:
    """The rules of the project in ``folder``; None when everything stays."""
    try:
        return KeepRules.of(load_project(folder / "project.yaml").data)
    except ProjectFileError as exc:
        raise InvalidProject(exc.problems) from None


def set_keep(text: str, rules: KeepRules | None) -> str:
    """The text of a project file with other rules, or without the section."""

    def change(data: Any) -> None:
        put_section(data, "keep", None if rules is None else rules.section())
        if rules is not None:
            need_format(data, FORMAT)

    return rewrite(text, change)


def change_keep(
    folder: Path,
    rules: KeepRules | None,
    strategies: Mapping[str, type[Strategy]] | None = None,
) -> list[Problem]:
    """Write other rules into the stored file of a project, or take the section out."""
    return change_stored(folder, lambda text: set_keep(text, rules), "keep", strategies)


__all__ = [
    "ALL",
    "BY_RULES",
    "Count",
    "KeepRules",
    "Kept",
    "Plan",
    "change_keep",
    "expired_note",
    "move_out",
    "plan_captures",
    "set_keep",
    "stored_keep",
    "told",
]
