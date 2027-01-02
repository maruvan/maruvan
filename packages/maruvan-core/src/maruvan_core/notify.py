"""What a project tells the user without being asked (FR-SCH-04, ADR-0051).

The section ``notify`` of a project file has the rules: from how many new, changed and gone
objects on a capture is worth a notification, and whether a scheduled run that failed is. A
project with a schedule and without the section tells of everything, because nobody watches its
runs; one without a schedule tells of nothing.

The counts are those that the history of the project has for the capture (ADR-0049), so a
notification and ``maruvan captures diff`` say the same. ``text`` leaves small changes out: an
object of which only the text changed counts from this share of its words on. For that the texts
of both captures are compared, for no longer than :data:`TEXT_SECONDS`: what is not compared by
then counts, as nobody can say that it is small.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .catalog.notifications import Found
from .compare import compare_captures
from .plugin_api import Strategy
from .project import Problem, ProjectFileError, load_project
from .project_edit import need_format, put_section, rewrite
from .storage import Storage
from .transfer import InvalidProject, change_stored

FORMAT = "1.3"
"""The version of the project format that has the section."""
COUNTS = ("new", "changed", "gone")
TEXT_SECONDS = 60.0
TEXTS_AT_ONCE = 200


@dataclass(frozen=True)
class Rules:
    """From how many objects on something is told; None: never."""

    new: int | None = None
    changed: int | None = None
    gone: int | None = None
    text: int | None = None
    """With ``changed``: the share of the words, in percent."""
    failed: bool = True

    @classmethod
    def of(cls, project: Mapping[str, Any]) -> Rules:
        """The rules of a checked project file."""
        section = project.get("notify")
        if isinstance(section, Mapping):
            return cls.read(section)
        return cls(1, 1, 1) if isinstance(project.get("schedule"), Mapping) else cls()

    @classmethod
    def read(cls, section: Mapping[str, Any]) -> Rules:
        text = section.get("text")
        return cls(
            **{name: section.get(name) for name in COUNTS},
            text=None if text is None else int(str(text).rstrip("%")),
            failed=section.get("failed", True),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def section(self) -> dict[str, Any]:
        """The rules as a project file has them."""
        named = {name: getattr(self, name) for name in COUNTS}
        section = {name: value for name, value in named.items() if value is not None}
        if self.text is not None:
            section["text"] = f"{self.text}%"
        if not self.failed:
            section["failed"] = False
        return section


def judge(
    rules: Rules, storage: Storage, project_dir: Path, before: str, capture: str, counts: Any
) -> Found | None:
    """What the capture ``capture``, which follows ``before``, found that the rules name."""
    enough = {
        # what is back is there again, and what is only not found is as good as news of a loss
        "new": counts["new"] + counts["returned"],
        "changed": counts["changed"],
        "gone": counts["gone"] + counts["missing"],
    }
    counted = None
    if rules.text is not None and rules.changed is not None and enough["changed"] >= rules.changed:
        counted = _large_changes(storage, project_dir, before, capture, rules.text / 100)
        enough["changed"] = counted
    named = {name: getattr(rules, name) for name in COUNTS}
    if any(least is not None and enough[name] >= least for name, least in named.items()):
        return Found(capture, counts, counted)
    return None


def _large_changes(
    storage: Storage, project_dir: Path, before: str, capture: str, share: float
) -> int:
    """How many of the changed objects differ by more than a small edit of their text."""
    until = time.monotonic() + TEXT_SECONDS
    found = seen = 0
    cursor = None
    while True:
        page = compare_captures(
            storage,
            project_dir,
            [before, capture],
            change="changed",
            texts=True,
            screenshots=False,
            limit=TEXTS_AT_ONCE,
            cursor=cursor,
        )
        for item in page["items"]:
            small = item.get("fields") == ["text"] and item["text_share"] < share
            found += not small
        seen += len(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            return found
        if time.monotonic() > until:
            return found + int(page["total"]) - seen


def stored_rules(folder: Path) -> tuple[Rules, bool]:
    """The rules of the project in ``folder``, and whether its file has them itself."""
    try:
        data = load_project(folder / "project.yaml").data
        return Rules.of(data), isinstance(data.get("notify"), Mapping)
    except ProjectFileError as exc:
        raise InvalidProject(exc.problems) from None


def set_rules(text: str, rules: Rules | None) -> str:
    """The text of a project file with other rules, or without the section."""

    def change(data: Any) -> None:
        put_section(data, "notify", None if rules is None else rules.section())
        if rules is not None:
            need_format(data, FORMAT)

    return rewrite(text, change)


def change_rules(
    folder: Path, rules: Rules | None, strategies: Mapping[str, type[Strategy]] | None = None
) -> list[Problem]:
    """Write other rules into the stored file of a project, or take the section out, as
    :func:`maruvan_core.scheduler.change_schedule` does with the schedule."""
    return change_stored(folder, lambda text: set_rules(text, rules), "notify", strategies)
