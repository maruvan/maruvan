"""Project files in and out of a storage: ``project export``, ``project import`` (FR-PRJ-10)
and new projects of the MCP server and of ``maruvan serve``.

Only the project file moves, with its ``id``, so the project stays the same project in the
other storage (AC-16). Captures are not copied. Project files hold no secrets (FR-PRJ-04).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml.error import YAMLError

from .errors import ConflictError, MaruvanError, UsageError
from .exitcodes import ExitCode
from .export import find_project
from .plugin_api import Strategy
from .project import (
    Problem,
    ProjectFile,
    ProjectFileError,
    load_project,
    needed_format,
    parse_project_text,
    validate_project,
)
from .project_edit import need_format, rewrite
from .storage import (
    DEFAULT_COLLECTION,
    RegisteredProject,
    Storage,
    file_sha,
    read_id,
    write_text,
)

_WRITING = threading.Lock()
"""Two requests of the interface must not write the same file at once."""


class InvalidProject(MaruvanError):
    """The project file has errors; nothing was stored."""

    exit_code = ExitCode.INVALID
    error_class = "invalid"

    def __init__(self, problems: list[Problem]) -> None:
        super().__init__("invalid project file; nothing was stored")
        self.problems = problems


class FileChanged(ConflictError):
    """Somebody else changed the project file since it was read."""

    def __init__(self) -> None:
        super().__init__("the project file was changed since it was read here; nothing was written")


class ProjectExists(ConflictError):
    """The collection has a project with this name."""

    def __init__(self, collection: str, name: str) -> None:
        super().__init__(f"project {collection}/{name} exists")
        self.collection = collection
        self.name = name


@dataclass(frozen=True)
class StoredProject:
    project: ProjectFile
    registered: RegisteredProject
    problems: list[Problem]
    """Warnings: a project with errors is not stored."""


@dataclass(frozen=True)
class ExportedProject:
    name: str
    collection: str
    id: str | None
    text: str


@dataclass(frozen=True)
class StoredText:
    """The project file of the storage as it is now, also a broken one."""

    text: str
    sha256: str
    data: dict[str, Any] | None
    """None: the file cannot be read as a project file, see ``problems``."""
    problems: list[Problem]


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


def change_stored(
    folder: Path,
    edit: Callable[[str], str],
    part: str = "",
    strategies: Mapping[str, type[Strategy]] | None = None,
    *,
    expected: str | None = None,
) -> list[Problem]:
    """Change the stored file of a project with ``edit``; returns the warnings about its section
    ``part``. :class:`InvalidProject` when the file is wrong then or is one of another project,
    :class:`FileChanged` when it is not the one with the SHA-256 ``expected`` any more; nothing
    is written in both cases."""
    path = folder / "project.yaml"
    with _WRITING:
        before = path.read_text(encoding="utf-8")
        if expected is not None and file_sha(before) != expected:
            raise FileChanged
        try:
            try:
                text = edit(before)
            except YAMLError:
                parse_project_text(before)  # says where the file is broken
                raise
            project = parse_project_text(text)
        except ProjectFileError as exc:
            raise InvalidProject(exc.problems) from None
        problems = [*_moved(folder, before, project), *validate_project(project, strategies)]
        if any(p.severity == "error" for p in problems):
            raise InvalidProject(problems)
        if text != before:
            write_text(path, text)
    return [p for p in problems if p.path.startswith(part)]


def _moved(folder: Path, before: str, project: ProjectFile) -> list[Problem]:
    """What would make another project of a stored file: its folder has the name and the
    collection, and its captures have the id."""
    kept = {
        "id": read_id(before),
        "name": folder.name,
        "collection": folder.parents[1].name,
    }
    why = {
        "id": "the id of a project never changes",
        "name": "rename the project with `maruvan project rename`",
        "collection": "a project stays in its collection",
    }
    problems = []
    for key, value in kept.items():
        given = project.data.get(key, DEFAULT_COLLECTION if key == "collection" else None)
        if value is not None and given != value:
            line, column = project.position((key,))
            problems.append(Problem(f"{key} must be {value}: {why[key]}", key, line, column))
    return problems


def read_stored(folder: Path, strategies: Mapping[str, type[Strategy]] | None = None) -> StoredText:
    """The stored file of a project with what is wrong in it."""
    text = (folder / "project.yaml").read_text(encoding="utf-8")
    try:
        project = parse_project_text(text)
    except ProjectFileError as exc:
        return StoredText(text, file_sha(text), None, exc.problems)
    problems = validate_project(project, strategies)
    return StoredText(text, file_sha(text), project.data, problems)


def merge_patch(text: str, change: Mapping[str, Any]) -> str:
    """The text of a project file after a JSON Merge Patch (RFC 7396): ``null`` takes a field
    out, and a section goes with its last field."""

    def merge(document: dict[str, Any], patch: Mapping[str, Any]) -> None:
        for key, value in patch.items():
            if value is None:
                document.pop(key, None)
            elif isinstance(value, Mapping):
                current = document.get(key)
                section = current if isinstance(current, dict) else {}
                merge(section, value)
                if section:
                    document[key] = section
                else:
                    document.pop(key, None)
            else:
                document[key] = value

    def edit(document: Any) -> None:
        merge(document, change)
        need_format(document, needed_format(document))

    return rewrite(text, edit)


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


def store_project(
    storage: Storage,
    text: str,
    strategies: Mapping[str, type[Strategy]],
    *,
    replace: bool = False,
) -> StoredProject:
    """Validate the text of a project file and register it (FR-PRJ-03). An existing project
    of that name is a conflict unless ``replace``, which updates its file."""
    try:
        project = parse_project_text(text)
    except ProjectFileError as exc:
        raise InvalidProject(exc.problems) from None
    problems = validate_project(project, strategies)
    if any(p.severity == "error" for p in problems):
        raise InvalidProject(problems)
    collection = str(project.data.get("collection") or DEFAULT_COLLECTION)
    name = str(project.data["name"])
    if (storage.project_dir(collection, name) / "project.yaml").exists() and not replace:
        raise ProjectExists(collection, name)
    return StoredProject(project, storage.register(project.data, text), problems)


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
