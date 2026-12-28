"""Bringing project files to the format of this release (FR-PRJ-13, ``maruvan project upgrade``).

So far there are only minor versions of the format, which add optional fields: a file of an older
one is read as it is, and an upgrade writes the new version into it, so that a later edit may use
the new fields. The rest of the file stays as the user wrote it. The file as it was is kept beside
it, as ``project.yaml.1.0.bak``; nothing is written when the new file has an error.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import PROJECT_FORMATS
from .errors import UsageError
from .plugin_api import Strategy
from .project import Problem, ProjectFileError, parse_project_text, validate_project
from .storage import SYNC_FILE, Storage, file_sha, write_text
from .transfer import InvalidProject

CURRENT = PROJECT_FORMATS[-1]
_VERSION_LINE = re.compile(
    r"^(maruvan[ \t]*:[ \t]*)([\"']?)[0-9.]+\2(?=[ \t]*(?:#|$))", re.MULTILINE
)


@dataclass(frozen=True)
class Upgrade:
    path: Path
    old: str
    new: str
    backup: Path | None = None
    """The file as it was; None when nothing was written."""
    problems: list[Problem] = field(default_factory=list)
    """Warnings about the new file."""

    @property
    def needed(self) -> bool:
        return self.old != self.new

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "from": self.old,
            "to": self.new,
            "changed": self.needed,
            "backup": None if self.backup is None else str(self.backup),
            "problems": [problem.to_dict() for problem in self.problems],
        }


def upgrade_file(
    path: Path,
    strategies: Mapping[str, type[Strategy]] | None = None,
    *,
    dry_run: bool = False,
) -> Upgrade:
    """Bring a project file to :data:`CURRENT`. The stored file of a project is changed under
    the lock of the project, and the user's own file of it still runs without a conflict."""
    path = path.resolve()  # a link stays a link
    stored = (path.parent / SYNC_FILE).is_file()
    with Storage.lock(path.parent) if stored and not dry_run else nullcontext():
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise UsageError(f"cannot read {path}: {exc}") from None
        old, new_text = upgraded(text, path)
        if old == CURRENT:
            return Upgrade(path, old, old)
        problems = _check(new_text, strategies)
        if dry_run:
            return Upgrade(path, old, CURRENT, problems=problems)
        try:
            backup = _keep(path, text, old)
            write_text(path, new_text)
            if stored:
                _still_in_sync(path.parent / SYNC_FILE, text, new_text)
        except OSError as exc:
            raise UsageError(f"cannot write {path}: {exc.strerror or exc}") from None
        return Upgrade(path, old, CURRENT, backup, problems)


def upgraded(text: str, path: Path) -> tuple[str, str]:
    """The format of a project file and its text in the format of this release."""
    try:
        data = parse_project_text(text, str(path)).data
    except ProjectFileError as exc:
        raise InvalidProject(exc.problems) from None
    version = data.get("maruvan")
    # `maruvan: 1.0` without quotes is a number in YAML: the upgrade writes it as it should be
    old = str(version) if isinstance(version, str | float) else ""
    if data.get("kind") != "project" or not re.fullmatch(r"[0-9]+\.[0-9]+", old):
        raise UsageError(f'{path} is not a project file: it needs maruvan: "{CURRENT}" and kind')
    if _order(old) > _order(CURRENT):
        raise UsageError(
            f"{path} has the format {old}, newer than this release writes ({CURRENT}): update "
            "maruvan"
        )
    if isinstance(version, str) and old == CURRENT:
        return old, text
    if text.lstrip().startswith("{"):
        document = json.loads(text)
        document["maruvan"] = CURRENT
        return old, json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    new, count = _VERSION_LINE.subn(rf'\g<1>"{CURRENT}"', text, count=1)
    if not count:
        raise UsageError(f"{path} has no line `maruvan:` at the top level: change it by hand")
    return old, new


def _check(text: str, strategies: Mapping[str, type[Strategy]] | None) -> list[Problem]:
    problems = validate_project(parse_project_text(text), strategies)
    if any(problem.severity == "error" for problem in problems):
        raise InvalidProject(problems)
    return problems


def _keep(path: Path, text: str, version: str) -> Path:
    """Write the file as it was beside it; an earlier copy is never written over."""
    number = 1
    while True:
        ending = f".{version}.bak" if number == 1 else f".{version}.bak{number}"
        backup = path.with_name(path.name + ending)
        if not backup.exists():
            break
        if backup.read_text(encoding="utf-8", errors="replace") == text:
            return backup
        number += 1
    write_text(backup, text)
    return backup


def _still_in_sync(sync: Path, before: str, after: str) -> None:
    """An upgrade is no edit of the user: their own file must not run into a conflict."""
    state = json.loads(sync.read_text(encoding="utf-8"))
    if state.get("stored_sha256") == file_sha(before):
        state["stored_sha256"] = file_sha(after)
        write_text(sync, json.dumps(state, indent=2))


def _order(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))
