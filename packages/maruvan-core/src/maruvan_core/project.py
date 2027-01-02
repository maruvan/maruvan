"""Project files (``project.yaml``): safe parsing, validation, environment substitution.

Rules (spec section 5.5, ADR-0011):

* a safe subset of YAML 1.2: no anchors, aliases or custom tags, no duplicate keys;
* JSON is accepted as well, since JSON is valid YAML 1.2;
* the file is validated against the ``project`` schema and the options schema of the
  selected strategy; unknown fields are errors except ``x-*``;
* secrets are not allowed in the file: credentials are referenced by name;
* ``${VAR}`` and ``${VAR:-default}`` are substituted in string values, except in ``kind``,
  ``id`` and ``name``; a capture keeps the file as written, without substitution. The
  variables with the secrets of credentials are not available to it.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from jsonschema import Draft202012Validator
from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import MarkedYAMLError, YAMLError
from ruamel.yaml.events import AliasEvent, CollectionStartEvent, ScalarEvent

import maruvan_schemas

from . import PROJECT_FORMATS
from .plugin_api import Strategy, saves_changes_only
from .routes import route_of
from .schedule import Schedule, ScheduleError

__all__ = [
    "Problem",
    "ProjectFile",
    "ProjectFileError",
    "interpolate_env",
    "load_project",
    "needed_format",
    "parse_project_text",
    "validate_project",
]

PathKey = tuple[str | int, ...]
Severity = Literal["error", "warning"]

_STANDARD_TAG_PREFIX = "tag:yaml.org,2002:"
_SECRET_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "client_secret",
        "token",
        "access_token",
        "refresh_token",
        "api_key",
        "apikey",
        "api_hash",
        "cookie",
        "cookies",
        "authorization",
    }
)
_ENV_PATTERN = re.compile(r"\$\$|\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_NO_SUBSTITUTION_KEYS = frozenset({"kind", "id", "name"})
_CREDENTIAL_VARIABLES = ("MARUVAN_CRED_", "MARUVAN_TG_")
"""Variables with the secrets of credentials: ``${VAR}`` would put them into a URL or a header
of any site the project names (FR-AUTH-11)."""


@dataclass(frozen=True)
class Problem:
    """One problem found in a project file. ``line`` and ``column`` are 1-based."""

    message: str
    path: str = ""
    line: int | None = None
    column: int | None = None
    severity: Severity = "error"

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "message": self.message,
            "path": self.path,
            "line": self.line,
            "column": self.column,
        }


class ProjectFileError(Exception):
    """The file cannot be read as a project file at all."""

    def __init__(self, problems: list[Problem]) -> None:
        super().__init__("; ".join(p.message for p in problems))
        self.problems = problems


@dataclass
class ProjectFile:
    """A parsed project file: plain data plus source positions for error messages."""

    data: dict[str, Any]
    source: str = "<string>"
    positions: dict[PathKey, tuple[int, int]] = field(default_factory=dict)

    def position(self, path: PathKey) -> tuple[int | None, int | None]:
        """Position of the longest known prefix of ``path``."""
        for end in range(len(path), -1, -1):
            pos = self.positions.get(path[:end])
            if pos is not None:
                return pos
        return None, None


def load_project(path: Path) -> ProjectFile:
    """Read and parse a project file. Raises ``ProjectFileError`` on unreadable input."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProjectFileError([Problem(f"cannot read file: {exc.strerror or exc}")]) from exc
    except UnicodeDecodeError as exc:
        raise ProjectFileError([Problem("file is not valid UTF-8")]) from exc
    return parse_project_text(text, source=str(path))


def parse_project_text(text: str, source: str = "<string>") -> ProjectFile:
    """Parse project file text with the safe YAML subset."""
    _reject_unsafe_constructs(text)
    yaml = YAML(typ="rt")
    yaml.allow_duplicate_keys = False
    try:
        root = yaml.load(text)
    except MarkedYAMLError as exc:
        raise ProjectFileError([_problem_from_mark(exc)]) from exc
    except YAMLError as exc:
        raise ProjectFileError([Problem(f"invalid YAML: {exc}")]) from exc
    if not isinstance(root, CommentedMap):
        raise ProjectFileError([Problem("project file must be a mapping at the top level", line=1)])
    positions: dict[PathKey, tuple[int, int]] = {(): (1, 1)}
    problems: list[Problem] = []
    data = _to_plain(root, (), positions, problems)
    if problems:
        raise ProjectFileError(problems)
    assert isinstance(data, dict)
    return ProjectFile(data=data, source=source, positions=positions)


def validate_project(
    project: ProjectFile,
    strategies: Mapping[str, type[Strategy]] | None = None,
) -> list[Problem]:
    """Validate a parsed project file. Returns errors and warnings, errors first."""
    problems: list[Problem] = []
    validator = Draft202012Validator(maruvan_schemas.load("project"))
    for error in sorted(validator.iter_errors(project.data), key=lambda e: list(e.absolute_path)):
        path = tuple(error.absolute_path)
        line, column = project.position(path)
        problems.append(Problem(error.message, _format_path(path), line, column))

    problems.extend(_check_secrets(project))
    problems.extend(_check_masked_headers(project))
    problems.extend(_check_format_version(project))
    problems.extend(_check_not_applied(project))
    problems.extend(_check_notify(project))
    problems.extend(_check_keep(project))
    if not any(problem.path.startswith("schedule") for problem in problems):
        problems.extend(_check_schedule(project))
    if strategies is not None:
        problems.extend(_check_strategy(project, strategies))
    problems.sort(key=lambda p: (p.severity != "error", p.line or 0, p.column or 0))
    return problems


def interpolate_env(
    data: dict[str, Any], env: Mapping[str, str]
) -> tuple[dict[str, Any], list[Problem]]:
    """Return a copy of ``data`` with ``${VAR}`` substituted.

    Also returns problems for variables that are not set and have no default.
    """
    problems: list[Problem] = []

    def substitute(value: str, path: PathKey) -> str:
        def repl(match: re.Match[str]) -> str:
            if match.group(0) == "$$":
                return "$"
            name, default = match.group(1), match.group(2)
            if name in env:
                return env[name]
            if default is not None:
                return default
            problems.append(Problem(f"environment variable {name} is not set", _format_path(path)))
            return match.group(0)

        return _ENV_PATTERN.sub(repl, value)

    def walk(value: Any, path: PathKey) -> Any:
        if isinstance(value, dict):
            return {
                key: (
                    item
                    if len(path) == 0 and key in _NO_SUBSTITUTION_KEYS
                    else walk(item, (*path, key))
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [walk(item, (*path, index)) for index, item in enumerate(value)]
        if isinstance(value, str):
            return substitute(value, path)
        return value

    result = walk(data, ())
    assert isinstance(result, dict)
    return result, problems


def _reject_unsafe_constructs(text: str) -> None:
    problems: list[Problem] = []
    yaml = YAML(typ="rt")
    try:
        for event in yaml.parse(text):
            line = event.start_mark.line + 1 if event.start_mark is not None else None
            column = event.start_mark.column + 1 if event.start_mark is not None else None
            if isinstance(event, AliasEvent):
                problems.append(
                    Problem("YAML aliases (*name) are not allowed", line=line, column=column)
                )
            elif isinstance(event, ScalarEvent | CollectionStartEvent):
                if event.anchor:
                    problems.append(
                        Problem("YAML anchors (&name) are not allowed", line=line, column=column)
                    )
                tag = event.tag
                if tag and tag != "!" and not str(tag).startswith(_STANDARD_TAG_PREFIX):
                    problems.append(
                        Problem(f"custom YAML tag {tag} is not allowed", line=line, column=column)
                    )
    except MarkedYAMLError as exc:
        raise ProjectFileError([_problem_from_mark(exc)]) from exc
    except YAMLError as exc:
        raise ProjectFileError([Problem(f"invalid YAML: {exc}")]) from exc
    if problems:
        raise ProjectFileError(problems)


def _to_plain(
    node: Any,
    path: PathKey,
    positions: dict[PathKey, tuple[int, int]],
    problems: list[Problem],
) -> Any:
    if isinstance(node, CommentedMap):
        result: dict[str, Any] = {}
        for key, value in node.items():
            try:
                line, column = node.lc.key(key)
                positions[(*path, str(key))] = (line + 1, column + 1)
            except (KeyError, TypeError):
                line, column = -1, -1
            if not isinstance(key, str):
                problems.append(
                    Problem(
                        f"keys must be strings, got {key!r}",
                        _format_path(path),
                        line + 1,
                        column + 1,
                    )
                )
                continue
            result[key] = _to_plain(value, (*path, key), positions, problems)
        return result
    if isinstance(node, CommentedSeq):
        items: list[Any] = []
        for index, value in enumerate(node):
            try:
                line, column = node.lc.item(index)
                positions[(*path, index)] = (line + 1, column + 1)
            except (KeyError, TypeError, IndexError):
                pass
            items.append(_to_plain(value, (*path, index), positions, problems))
        return items
    if isinstance(node, bool) or node is None:
        return node
    if isinstance(node, int):
        return int(node)
    if isinstance(node, float):
        return float(node)
    if isinstance(node, dt.datetime | dt.date):
        return node.isoformat()
    if isinstance(node, str):
        return str(node)
    return node


def _check_secrets(project: ProjectFile) -> list[Problem]:
    problems: list[Problem] = []
    listed = project.data.get("credentials")
    references = {item for item in listed if isinstance(item, str)} if listed else set()

    def is_reference(key: str, item: Any, path: PathKey) -> bool:
        """A strategy option may name a listed credential of its kind: ``api_key: api_key:NAME``."""
        return (
            path[:2] == ("strategy", "options")
            and isinstance(item, str)
            and item in references
            and item.partition(":")[0] == key.lower()
        )

    def walk(value: Any, path: PathKey) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                child = (*path, key)
                if (
                    key.lower() in _SECRET_KEYS
                    and item not in (None, "", [], {})
                    and not is_reference(key, item, path)
                ):
                    line, column = project.position(child)
                    problems.append(
                        Problem(
                            f"secrets are not allowed in a project file ({key!r}); "
                            "store them with `maruvan auth login` "
                            "and reference them in `credentials`",
                            _format_path(child),
                            line,
                            column,
                        )
                    )
                walk(item, child)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, (*path, index))
        elif isinstance(value, str):
            for match in _ENV_PATTERN.finditer(value):
                # Windows takes the name in any case
                if (match.group(1) or "").upper().startswith(_CREDENTIAL_VARIABLES):
                    line, column = project.position(path)
                    problems.append(
                        Problem(
                            f"{match.group(1)} is the secret of a credential, and a project file "
                            "cannot read it: list the credential in `credentials` (FR-AUTH-11)",
                            _format_path(path),
                            line,
                            column,
                        )
                    )

    walk(project.data, ())
    return problems


def _check_masked_headers(project: ProjectFile) -> list[Problem]:
    """A header of ``network.mask_headers`` is a secret: ``network.headers`` takes it from the
    environment, never from the file (FR-REC-05)."""
    network = project.data.get("network")
    if not isinstance(network, dict):
        return []
    listed, headers = network.get("mask_headers"), network.get("headers")
    if not isinstance(listed, list) or not isinstance(headers, dict):
        return []
    secret = {name.lower() for name in listed if isinstance(name, str)}
    problems: list[Problem] = []
    for name, value in headers.items():
        if str(name).lower() not in secret or not isinstance(value, str):
            continue
        references = list(_ENV_PATTERN.finditer(value))
        if any(m.group(1) for m in references) and not any(m.group(2) for m in references):
            continue
        variable = re.sub(r"[^A-Z0-9]+", "_", str(name).upper()).strip("_")
        line, column = project.position(("network", "headers", name))
        problems.append(
            Problem(
                f"{name} is in network.mask_headers, so its value is a secret and cannot be "
                f'in a project file: take it from the environment, like "${{{variable}}}", '
                "without a default",
                _format_path(("network", "headers", name)),
                line,
                column,
            )
        )
    return problems


_NEEDS_FORMAT: tuple[tuple[str, str | None, tuple[int, int]], ...] = (
    ("target", "path", (1, 1)),
    ("network", "mask_headers", (1, 2)),
    ("schedule", "full_after", (1, 3)),
    ("notify", None, (1, 3)),
    ("keep", None, (1, 3)),
)
"""Optional fields, or whole sections, and the minor format that added them: a reader of an
older format rejects what it does not know, so the file must say which format it uses."""


def _new_fields(data: Mapping[str, Any]) -> Iterator[tuple[tuple[str, ...], tuple[int, int]]]:
    """The fields of a project that format 1.0 did not have, with the format that added them."""
    for section, key, needed in (*_NEEDS_FORMAT, ("schedule", "every", (1, 3))):
        value = data.get(section)
        if not isinstance(value, dict) or (key is not None and key not in value):
            continue
        if key == "every" and not str(value[key]).endswith("mo"):
            continue  # only months are new
        yield (section,) if key is None else (section, key), needed


def needed_format(data: Mapping[str, Any]) -> str:
    """The oldest format that has all fields of a project."""
    major, minor = max((needed for _, needed in _new_fields(data)), default=(1, 0))
    return f"{major}.{minor}"


def _check_format_version(project: ProjectFile) -> list[Problem]:
    version = project.data.get("maruvan")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", version):
        return []
    major, minor = (int(part) for part in version.split("."))
    supported = [tuple(int(p) for p in v.split(".")) for v in PROJECT_FORMATS]
    same_major = [s for s in supported if s[0] == major]
    if same_major and minor > max(s[1] for s in same_major):
        line, column = project.position(("maruvan",))
        return [
            Problem(
                f"format version {version} is newer than this release reads "
                f"({', '.join(PROJECT_FORMATS)}); update maruvan",
                "maruvan",
                line,
                column,
                "warning",
            )
        ]
    problems: list[Problem] = []
    for path, needed in _new_fields(project.data):
        if (major, minor) >= needed:
            continue
        where = what = ".".join(path)
        if where == "schedule.every":
            what += " in months"
        line, column = project.position(path)
        format_ = f"{needed[0]}.{needed[1]}"
        problems.append(
            Problem(
                f'{what} needs format {format_}: write maruvan: "{format_}"',
                where,
                line,
                column,
            )
        )
    return problems


def _check_notify(project: ProjectFile) -> list[Problem]:
    """Rules of notifications that the schema takes, but that cannot work (FR-SCH-04)."""
    section = project.data.get("notify")
    if not isinstance(section, dict):
        return []
    if "text" in section and "changed" not in section:
        line, column = project.position(("notify", "text"))
        message = "text only says which changes count for changed, and changed is not given"
        return [Problem(message, "notify.text", line, column, "warning")]
    return []


KEEP_COUNTS = ("last", "daily", "weekly", "monthly", "yearly")
"""The rules of the section ``keep`` that name captures (FR-SCH-06)."""


def _check_keep(project: ProjectFile) -> list[Problem]:
    """Rules that keep no capture at all are a mistake (FR-SCH-06)."""
    section = project.data.get("keep")
    if not isinstance(section, dict) or any(name in section for name in KEEP_COUNTS):
        return []
    line, column = project.position(("keep",))
    message = f"keep has to say which captures stay: give {', '.join(KEEP_COUNTS[:-1])} or yearly"
    return [Problem(message, "keep", line, column)]


def _check_schedule(project: ProjectFile) -> list[Problem]:
    """A schedule that the schema takes, but that says no time (FR-SCH-01)."""
    section = project.data.get("schedule")
    if not isinstance(section, dict):
        return []
    try:
        schedule = Schedule.read(section)
    except ScheduleError as exc:
        line, column = project.position(("schedule", exc.field))
        return [Problem(str(exc), f"schedule.{exc.field}", line, column)]
    if "full_after" in section and schedule.mode != "incremental":
        line, column = project.position(("schedule", "full_after"))
        message = "full_after is for mode: incremental; every run is a full capture now"
        return [Problem(message, "schedule.full_after", line, column, "warning")]
    return []


# Sections of the format that this release validates but does not act on yet: a
# project keeps them for later releases, and a warning says so (FR-STR-05, FR-JOB-08)
_NOT_APPLIED = {
    "export": "export is not applied by this release; use `maruvan export` after the run",
    "llm": "llm is not applied by this release",
}


def _check_not_applied(project: ProjectFile) -> list[Problem]:
    problems: list[Problem] = []
    for key, message in _NOT_APPLIED.items():
        if project.data.get(key):
            line, column = project.position((key,))
            problems.append(Problem(message, key, line, column, "warning"))
    network = project.data.get("network")
    if isinstance(network, dict) and network.get("tls_verify") is False:
        # FR-NET-03: allowed, recorded in the manifest, and never silent
        line, column = project.position(("network", "tls_verify"))
        problems.append(
            Problem(
                "TLS certificate checks are off: the capture cannot prove it came from the "
                "real site (recorded in the manifest)",
                "network.tls_verify",
                line,
                column,
                "warning",
            )
        )
    return problems


def _check_strategy(
    project: ProjectFile, strategies: Mapping[str, type[Strategy]]
) -> list[Problem]:
    strategy = project.data.get("strategy")
    if not isinstance(strategy, dict) or not isinstance(strategy.get("id"), str):
        return []
    strategy_id = strategy["id"]
    cls = strategies.get(strategy_id)
    if cls is None:
        line, column = project.position(("strategy", "id"))
        return [
            Problem(
                f"strategy {strategy_id!r} is not installed; options are not checked",
                "strategy.id",
                line,
                column,
                "warning",
            )
        ]
    problems = _check_route(project, strategy, cls)
    schedule = project.data.get("schedule")
    asked = isinstance(schedule, dict) and schedule.get("mode") == "incremental"
    if asked and not saves_changes_only(cls):
        line, column = project.position(("schedule", "mode"))
        message = f"{strategy_id} has no incremental captures: every run is a full one"
        problems.append(Problem(message, "schedule.mode", line, column, "warning"))
    limits = project.data.get("limits")
    if isinstance(limits, dict):
        # FR-JOB-16: a limit the strategy has no option for is not applied
        from .limits import LIMIT_OPTIONS, skipped_limits

        for key in skipped_limits(cls.Options, limits):
            line, column = project.position(("limits", key))
            names = " or ".join(LIMIT_OPTIONS[key])
            problems.append(
                Problem(
                    f"limits.{key} does not apply to strategy {strategy_id}: it has no "
                    f"{names} option",
                    f"limits.{key}",
                    line,
                    column,
                    "warning",
                )
            )
    options = strategy.get("options", {})
    if not isinstance(options, dict):
        return problems
    try:
        cls.Options.model_validate(options)
    except ValidationError as exc:
        for err in exc.errors():
            path: PathKey = (
                "strategy",
                "options",
                *(str(p) if not isinstance(p, int) else p for p in err["loc"]),
            )
            line, column = project.position(path)
            problems.append(Problem(str(err["msg"]), _format_path(path), line, column))
    return problems


def _check_route(
    project: ProjectFile, strategy: Mapping[str, Any], cls: type[Strategy]
) -> list[Problem]:
    """A web strategy without a browser saves another page than ``/#/about`` (ADR-0056)."""
    target = project.data.get("target")
    url = target.get("url") if isinstance(target, dict) else None
    route = route_of(url) if isinstance(url, str) else ""
    web = cls.resource_types & {"web.page", "website"}
    opens_routes = "needs_browser" in cls.capabilities or "hash_routes" in cls.Options.model_fields
    if not route or not web or opens_routes:
        return []
    options = strategy.get("options")
    if route.startswith("!") and isinstance(options, dict) and options.get("escaped_fragment"):
        return []  # the old sites that give #!news to an HTTP client too (FR-CRW-16)
    line, column = project.position(("target", "url"))
    message = (
        f"only a browser can open the address after the #: {strategy['id']} saves the page "
        "without it; use web.page.browser for this page, or web.site.browser for the site"
    )
    return [Problem(message, "target.url", line, column, "warning")]


def _problem_from_mark(exc: MarkedYAMLError) -> Problem:
    mark = exc.problem_mark or exc.context_mark
    line = mark.line + 1 if mark is not None else None
    column = mark.column + 1 if mark is not None else None
    message = exc.problem or exc.context or "invalid YAML"
    return Problem(f"invalid YAML: {message}", line=line, column=column)


def _format_path(path: PathKey) -> str:
    out = ""
    for part in path:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out
