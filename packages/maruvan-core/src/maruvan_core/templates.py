"""Templates of projects (FR-PRJ-11, ADR-0054): what new projects of one kind have in common.

A template is a project file without what tells one project from another: ``kind: template``, no
``id``, ``name`` and ``target``, and a ``title`` and a ``description`` of its own. ``for`` says
which resources it suits, ``scope`` what of the link is saved. All other sections go into the new
project as they are written, with their comments (:func:`fill`).

Its name is the name of its file. Built-in ones are in ``project_templates/``, those of the user in
``templates/`` beside the settings file; one of the user replaces a built-in one of the same name.
Nothing here is a secret: a template is checked like a project.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from ruamel.yaml import YAML

import maruvan_schemas

from .errors import ConflictError, UsageError
from .plugin_api import Strategy, localized
from .project import (
    Problem,
    ProjectFile,
    ProjectFileError,
    needed_format,
    parse_project_text,
    validate_project,
)
from .project_edit import need_format, rewrite
from .rename import NAME_RE
from .settings import settings_path
from .storage import write_text
from .transfer import InvalidProject

SUFFIXES = (".yaml", ".yml", ".json")
ABOUT = ("maruvan", "kind", "title", "description", "for", "scope")
"""What a template says of itself; the rest is for the projects."""
OWN = ("id", "name", "target")
"""What only a project can have."""
ORDER = (
    "maruvan",
    "kind",
    "id",
    "name",
    "title",
    "description",
    "tags",
    "language",
    "collection",
    "operator",
    "rights",
    "notes",
    "target",
    "strategy",
    "network",
    "credentials",
    "limits",
    "schedule",
    "notify",
    "keep",
    "export",
    "llm",
)
"""The sections of a project file, in the order of the documentation."""


@dataclass(frozen=True)
class Template:
    name: str
    text: str
    path: Path | None = None
    """None for a built-in one."""
    data: dict[str, Any] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)

    @property
    def builtin(self) -> bool:
        return self.path is None

    @property
    def valid(self) -> bool:
        return not any(problem.severity == "error" for problem in self.problems)

    @property
    def types(self) -> tuple[str, ...]:
        return tuple(self.data.get("for") or ())

    @property
    def scope(self) -> str | None:
        return self.data.get("scope")

    @property
    def strategy(self) -> str | None:
        return (self.data.get("strategy") or {}).get("id")

    @property
    def project(self) -> dict[str, Any]:
        """The sections that a project gets."""
        return {key: value for key, value in self.data.items() if key not in ABOUT}

    def suits(self, resource_type: str) -> bool:
        return not self.types or any(
            resource_type == one or resource_type.startswith(f"{one}.") for one in self.types
        )

    def text_of(self, name: str, language: str) -> str | None:
        """The ``title`` or the ``description`` in a language."""
        value = self.data.get(name)
        return localized(value, language) if isinstance(value, str | dict) and value else None

    def to_dict(self, language: str) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.text_of("title", language) or self.name,
            "description": self.text_of("description", language),
            "for": list(self.types),
            "scope": self.scope,
            "project": self.project,
            "builtin": self.builtin,
            "path": None if self.path is None else str(self.path),
            "valid": self.valid,
            "problems": [problem.to_dict() for problem in self.problems],
        }


class InvalidTemplate(InvalidProject):
    """The template has errors; no project is made from it."""

    def __init__(self, template: Template) -> None:
        super().__init__(template.problems)
        first = next(p for p in template.problems if p.severity == "error")
        where = f"{first.path}: " if first.path else ""
        line = "" if first.line is None else f" (line {first.line})"
        self.args = (f"the template {template.name} has an error: {where}{first.message}{line}",)


# --- where they are -----------------------------------------------------------------------


def templates_dir() -> Path:
    """The folder with the templates of the user; it may not be there yet."""
    return settings_path().parent / "templates"


def all_templates(strategies: Mapping[str, type[Strategy]] | None = None) -> list[Template]:
    """The templates by name, also those with errors."""
    found = {name: read_template(name, text, None, strategies) for name, text in _builtin()}
    for path in _own_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            problems = [Problem(f"cannot read {path}: {exc}")]
            found[path.stem] = Template(path.stem, "", path, {}, problems)
            continue
        found[path.stem] = read_template(path.stem, text, path, strategies)
    return [found[name] for name in sorted(found)]


def named_template(name: str, strategies: Mapping[str, type[Strategy]] | None = None) -> Template:
    """The template of this name; ``InvalidTemplate`` when it has errors."""
    known = all_templates(strategies)
    template = next((one for one in known if one.name == name), None)
    if template is None:
        names = ", ".join(one.name for one in known)
        raise UsageError(f"there is no template {name!r}; there are: {names}")
    return _checked(template)


def find_template(
    reference: str, strategies: Mapping[str, type[Strategy]] | None = None
) -> Template:
    """A template by its name, or a file with one."""
    path = Path(reference).expanduser()
    if path.suffix.lower() not in SUFFIXES and len(path.parts) < 2:
        return named_template(reference, strategies)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"cannot read the template {path}: {exc}") from None
    return _checked(read_template(path.stem, text, path, strategies))


def read_template(
    name: str,
    text: str,
    path: Path | None = None,
    strategies: Mapping[str, type[Strategy]] | None = None,
) -> Template:
    """A template with all that is wrong in it."""
    try:
        parsed = parse_project_text(text, str(path or name))
    except ProjectFileError as exc:
        return Template(name, text, path, {}, exc.problems)
    return Template(name, text, path, parsed.data, _check(parsed, strategies))


def _checked(template: Template) -> Template:
    if not template.valid:
        raise InvalidTemplate(template)
    return template


def _builtin() -> Iterator[tuple[str, str]]:
    folder = files(__package__) / "project_templates"
    for entry in sorted(folder.iterdir(), key=lambda one: one.name):
        if entry.name.endswith(".yaml"):
            yield entry.name.removesuffix(".yaml"), entry.read_text(encoding="utf-8")


def _own_files() -> list[Path]:
    folder = templates_dir()
    if not folder.is_dir():
        return []
    return sorted(
        path
        for path in folder.iterdir()
        if path.suffix.lower() in SUFFIXES and NAME_RE.match(path.stem) and path.is_file()
    )


# --- checking -----------------------------------------------------------------------------


def _check(template: ProjectFile, strategies: Mapping[str, type[Strategy]] | None) -> list[Problem]:
    """What is wrong with a template: its own fields by the schema, and the sections of the
    projects by the check of a project that has them."""
    schema = maruvan_schemas.load("template")
    problems = []
    own = {key: value for key, value in template.data.items() if key not in OWN}
    errors = Draft202012Validator(schema).iter_errors(own)
    for error in sorted(errors, key=lambda e: list(e.absolute_path)):
        path = tuple(error.absolute_path)
        line, column = template.position(path)
        problems.append(Problem(error.message, ".".join(map(str, path)), line, column))
    for key in OWN:
        if key in template.data:
            line, column = template.position((key,))
            message = f"a template has no {key}: every project gets its own"
            problems.append(Problem(message, key, line, column))
    if not isinstance(own.get("maruvan"), str):
        return problems
    sample = {
        "maruvan": own["maruvan"],
        "kind": "project",
        "name": "template",
        "title": "Template",
        "description": "A template.",
        "target": {"url": "https://example.org/"},
        **{
            key: value
            for key, value in own.items()
            if key not in ABOUT and (key in schema["properties"] or key.startswith("x-"))
        },
    }
    project = ProjectFile(sample, template.source, template.positions)
    problems += validate_project(project, strategies)
    problems.sort(key=lambda p: (p.severity != "error", p.line or 0, p.column or 0))
    return problems


# --- making projects ----------------------------------------------------------------------


def fill(
    draft: str,
    template: Template,
    *,
    options: Mapping[str, Any] | None = None,
    only_options: bool = False,
) -> str:
    """A drafted project with the sections of a template, as they are written there. What the
    draft has itself stays: of a section that both have, the fields of the draft win.

    ``options`` are those of the strategy that the user gave; with ``only_options`` they are all
    that the project gets."""
    head, drafted = _sections(draft)
    _, given = _sections(_as_yaml(template.text))
    parts = dict(drafted)
    both: list[str] = []
    for key, text in given.items():
        if key in ABOUT:
            continue
        if key == "collection" and key in drafted:
            continue
        if key in drafted:  # strategy or network
            both.append(key)
            text = _comments(drafted[key]) + text.lstrip("\n")
        parts[key] = text
    text = head + "".join(parts[key] for key in sorted(parts, key=_place))
    own = parse_project_text(draft).data

    def merge(document: Any) -> None:
        for key in both:
            for name, value in own[key].items():
                if not (key == "strategy" and name == "options"):
                    document[key][name] = value
        if options is not None or only_options:
            _put_options(document["strategy"], options or {}, only=only_options)
        need_format(document, needed_format(document))

    return rewrite(text, merge)


def _put_options(strategy: Any, options: Mapping[str, Any], *, only: bool) -> None:
    current = strategy.get("options")
    if not isinstance(current, dict):
        current = {}
    if only:
        for name in [name for name in current if name not in options]:
            del current[name]
    for name, value in options.items():
        if name not in current or current[name] != value:
            current[name] = value
    if not current:
        strategy.pop("options", None)
    elif strategy.get("options") is not current:
        strategy["options"] = current


def _place(key: str) -> tuple[int, str]:
    return (ORDER.index(key), "") if key in ORDER else (len(ORDER), key)


# --- templates of the user ----------------------------------------------------------------


def from_project(text: str, title: str, description: str | None = None) -> str:
    """The text of a template with the sections of a project, as they are written there."""
    _, sections = _sections(_as_yaml(text))
    project = parse_project_text(text).data
    target = project.get("target") or {}
    about: dict[str, Any] = {"maruvan": "1.0", "kind": "template", "title": title}
    if description:
        about["description"] = description
    if target.get("type"):
        about["for"] = [target["type"]]
    if target.get("scope") == "page":
        about["scope"] = "page"
    rest = "".join(
        sections[key] for key in sorted(sections, key=_place) if key not in (*ABOUT, *OWN)
    )
    return rewrite(_dump(about) + rest, lambda doc: need_format(doc, needed_format(doc)))


def save_template(
    name: str,
    text: str,
    *,
    replace: bool = False,
    strategies: Mapping[str, type[Strategy]] | None = None,
) -> Template:
    """Write a template into the folder of the user."""
    if not NAME_RE.match(name) or len(name) > 100:
        raise UsageError(
            f"{name!r} is not a template name: lowercase Latin letters, digits and hyphens"
        )
    path = templates_dir() / f"{name}.yaml"
    taken = [one for one in _own_files() if one.stem == name]
    if taken and not replace:
        raise ConflictError(f"{taken[0]} exists; use --force to replace it")
    template = _checked(read_template(name, text, path, strategies))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text(path, text)
        for other in taken:
            if other != path:
                other.unlink()  # the same name with another ending
    except OSError as exc:
        raise UsageError(f"cannot write {path}: {exc.strerror or exc}") from None
    return template


# --- the text of a file -------------------------------------------------------------------


def _as_yaml(text: str) -> str:
    """The text as YAML with its sections at the beginning of lines: JSON is written anew."""
    text = text.removeprefix("\ufeff")
    root = _compose(text)
    if not root.flow_style and all(key.start_mark.column == 0 for key, _ in root.value):
        return text
    if text.lstrip().startswith("{"):
        return _dump(json.loads(text))
    return _dump(YAML(typ="rt").load(text))


def _dump(document: Any) -> str:
    yaml = YAML(typ="rt")
    yaml.width = 4096
    yaml.indent(mapping=2, sequence=4, offset=2)
    buffer = io.StringIO()
    yaml.dump(document, buffer)
    return buffer.getvalue()


def _compose(text: str) -> Any:
    return YAML(typ="safe", pure=True).compose(text)


def _sections(text: str) -> tuple[str, dict[str, str]]:
    """The comment at the top of a YAML file, and the text of every section with the comments
    right above it."""
    marks = [(key.value, key.start_mark.index) for key, _ in _compose(text).value]
    starts = [_above(text, index) if number else index for number, (_, index) in enumerate(marks)]
    ends = [*starts[1:], len(text)]
    sections = {}
    for (key, _), start, end in zip(marks, starts, ends, strict=True):
        part = text[start:end]
        sections[key] = part if part.endswith("\n") else part + "\n"
    return text[: starts[0]], sections


def _above(text: str, index: int) -> int:
    """Where the comments and the empty lines right above a line begin."""
    while index:
        before = text.rfind("\n", 0, index - 1) + 1
        line = text[before:index].strip()
        if line and not text.startswith("#", before):
            break
        index = before
    return index


def _comments(section: str) -> str:
    """The comments above a section."""
    found = re.match(r"(?:#[^\n]*\n|[ \t]*\n)*", section)
    return found.group() if found else ""


__all__ = [
    "InvalidTemplate",
    "Template",
    "all_templates",
    "fill",
    "find_template",
    "from_project",
    "named_template",
    "read_template",
    "save_template",
    "templates_dir",
]
