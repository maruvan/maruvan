"""Moving project files between storages: ``project export`` and ``project import`` (FR-PRJ-10).

Only the project file moves, with its ``id``, so the project stays the same project in the
other storage (AC-16). Captures are not copied. Project files hold no secrets (FR-PRJ-04).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ConflictError, UsageError
from .export import find_project
from .plugin_api import Strategy
from .project import Problem, ProjectFileError, load_project, validate_project
from .storage import RegisteredProject, Storage, read_id


@dataclass(frozen=True)
class ExportedProject:
    name: str
    collection: str
    id: str | None
    text: str


@dataclass
class ImportResult:
    path: Path
    problems: list[Problem] = field(default_factory=list)
    registered: RegisteredProject | None = None
    conflict: str | None = None

    @property
    def valid(self) -> bool:
        return not any(p.severity == "error" for p in self.problems)

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "path": str(self.path),
            "valid": self.valid,
            "problems": [p.to_dict() for p in self.problems],
            "conflict": self.conflict,
            "project": None,
        }
        if self.registered is not None:
            result["project"] = {
                "id": self.registered.id,
                "name": self.registered.name,
                "collection": self.registered.collection,
                "directory": str(self.registered.directory),
            }
        return result


def export_project(storage: Storage, name: str, collection: str | None = None) -> ExportedProject:
    """The stored project file of a registered project, with its ``id``."""
    directory = find_project(storage, name, collection)
    try:
        text = (directory / "project.yaml").read_text(encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"cannot read the project file of {name!r}: {exc}") from exc
    return ExportedProject(
        name=directory.name,
        collection=directory.parents[1].name,
        id=read_id(text),
        text=text,
    )


def import_project(
    storage: Storage,
    path: Path,
    strategies: Mapping[str, type[Strategy]],
    *,
    force: bool = False,
) -> ImportResult:
    """Validate a project file and register it in the storage, keeping its ``id``."""
    result = ImportResult(path=path)
    try:
        project = load_project(path)
        result.problems = validate_project(project, strategies)
    except ProjectFileError as exc:
        result.problems = exc.problems
        return result
    if not result.valid:
        return result
    text = path.read_text(encoding="utf-8")
    try:
        result.registered = storage.register(project.data, text, force=force)
    except ConflictError as exc:
        result.conflict = str(exc)
    return result
