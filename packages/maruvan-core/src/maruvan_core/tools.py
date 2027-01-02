"""External tools run as separate processes (FR-STR-11, FR-TOOL-01…07, ADR-0009).

A strategy that wraps a tool (wparc, ydiskarc, readpst) declares it in ``requires`` as
``tool:<name>`` (or in ``optional_requires`` when the strategy works without it) and runs
it through :class:`Tool`. Tools are described by :class:`ToolSpec` objects that plugins
register in the ``maruvan.tools`` entry point group.

The adapter:

- finds the tool in the managed folder ``<user data>/tools/<name>/<version>/`` or on
  ``PATH`` and checks its version against the spec; it never downloads or installs a
  tool by itself (FR-TOOL-03);
- runs it with a list of arguments, never through a shell (NFR-SEC-05), so GPL and AGPL
  tools stay separate programs (ADR-0001);
- passes the proxy and the CA bundle of the project through the environment and hides
  the passphrases of Maruvan credentials (``MARUVAN_CRED_*``) from the tool;
- writes the tool's output to ``data/logs/<name>.log`` with secrets and local paths
  masked; the native output of the tool goes to ``data/raw/<name>/``;
- turns JSON progress lines (the contract of the Ruarxive tools, docs/tools/README.md)
  and the growth of the output folder into job events;
- maps exit codes to the error classes of Maruvan (FR-JOB-07);
- on cancellation sends SIGTERM, waits up to 30 seconds, then kills the tool;
- runs a tool that comes as a container image in Docker or Podman (FR-TOOL-06, ADR-0068);
- records the tool and its version for the manifest (FR-TOOL-05).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import warnings
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, ClassVar, Literal

import platformdirs

from .containers import Container, ContainerImage, Engine, find_engine
from .credentials import PASSWORD_ENV_PREFIX
from .errors import (
    AccessDenied,
    Blocked,
    ConflictError,
    MaruvanError,
    Unavailable,
    UsageError,
)
from .exitcodes import ExitCode
from .plugin_api import TOOL_ENTRY_POINT_GROUP
from .warc import mask_written_url

if TYPE_CHECKING:
    from .context import JobContext
    from .events import Emitter

TOOLS_ENV = "MARUVAN_TOOLS_DIR"
"""Overrides the managed tools folder (tests, portable installations)."""
TERMINATE_GRACE = 30.0
"""Seconds between SIGTERM and SIGKILL when a tool is cancelled (ADR-0009)."""
CLIENT_GRACE = 10.0
"""Seconds for the client of a container engine to see that its container is gone."""
WATCH_INTERVAL = 5.0
"""Seconds between checks of the output folder and of the time limit."""
VERSION_TIMEOUT = 30.0
TAIL_LINES = 20
OLD_AFTER_DAYS = 60
"""A tool that follows platforms is called old after this time (FR-TOOL-04)."""
MAX_EVENT_TEXT = 500
TOOL_REF_PREFIX = "tool:"

RUARXIVE_EXIT_CODES: Mapping[int, ExitCode] = {int(code): code for code in ExitCode}
"""Exit codes of the common contract of the Ruarxive tools (docs/tools/README.md, §7)."""
TOOL_EXIT_MEANINGS: Mapping[ExitCode, str] = {
    ExitCode.ERROR: "runtime error",
    ExitCode.USAGE: "invalid arguments",
    ExitCode.NEEDS_ACCESS: "access needed: a key, cookies or a login",
    ExitCode.INVALID: "verification failed",
    ExitCode.CONFLICT: "the output folder is used by another run",
    ExitCode.BLOCKED: "the source blocks requests or rate limits hard",
    ExitCode.UNAVAILABLE: "the source is unavailable: deleted, not found or closed",
}

ToolState = Literal["ok", "missing", "unsupported", "broken", "unknown"]
"""``ok``: usable; ``missing``: not found; ``unsupported``: a version outside the spec;
``broken``: found but cannot be started; ``unknown``: no spec of that name is installed."""
ToolSource = Literal["managed", "path", "container"]

LineHandler = Callable[[str, str], None]
"""Called with ``(stream, line)`` for every output line that is not a JSON event; a
strategy uses it to turn log lines of a tool into progress."""

_VERSION_CLAUSE = re.compile(r"^\s*(>=|<=|==|!=|>|<)?\s*(\d+(?:\.\d+)*)\s*$")
_VERSION_NUMBER = re.compile(r"\d+(?:\.\d+)*")
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>]+")


# --- versions ------------------------------------------------------------------------------


def parse_version(text: str) -> tuple[int, ...] | None:
    """The leading dotted number of a version, ``"1.0.8rc1"`` as ``(1, 0, 8)``."""
    match = _VERSION_NUMBER.match(text.strip().lstrip("vV"))
    return tuple(int(part) for part in match.group(0).split(".")) if match else None


def version_day(version: str) -> dt.date | None:
    """The day that a version such as ``2026.12.12`` names."""
    parts = (parse_version(version) or ())[:3]
    try:
        return dt.date(*parts) if len(parts) == 3 and parts[0] >= 2000 else None
    except ValueError:
        return None


def _clauses(constraint: str) -> list[tuple[str, tuple[int, ...]]]:
    clauses = []
    for clause in constraint.split(","):
        if not clause.strip():
            continue
        match = _VERSION_CLAUSE.match(clause)
        if match is None:
            raise ValueError(f"not a version constraint: {clause.strip()!r}")
        clauses.append((match.group(1) or "==", tuple(int(p) for p in match.group(2).split("."))))
    return clauses


def version_matches(version: str, constraint: str) -> bool:
    """Whether ``version`` satisfies a constraint such as ``">=1.0.8,<2"``.

    Missing parts count as zero: ``"1.1"`` equals ``"1.1.0"``.
    """
    parsed = parse_version(version)
    if parsed is None:
        return False
    for op, bound in _clauses(constraint):
        width = max(len(parsed), len(bound))
        left = parsed + (0,) * (width - len(parsed))
        right = bound + (0,) * (width - len(bound))
        ok = {
            "==": left == right,
            "!=": left != right,
            ">=": left >= right,
            "<=": left <= right,
            ">": left > right,
            "<": left < right,
        }[op]
        if not ok:
            return False
    return True


# --- specs and the registry ----------------------------------------------------------------


@dataclass(frozen=True)
class ToolSpec:
    """What Maruvan knows about an external tool (FR-TOOL-01)."""

    name: str
    """Name in ``tool:<name>`` references, in ``data/raw/<name>/`` and in the manifest."""
    title: str = ""
    executable: str = ""
    """Command to look for; the name by default."""
    versions: str = ""
    """Supported versions, such as ``">=1.0.8,<2"``; empty accepts any version."""
    pinned: str | None = None
    """The version Maruvan recommends and would install into the managed folder."""
    version_args: tuple[str, ...] = ("--version",)
    """Arguments that print the version; empty when the tool has no such command."""
    version_pattern: str = r"v?(\d+(?:\.\d+)+)"
    distribution: str | None = None
    """Python distribution of the tool: its version is read from the package metadata
    next to the executable, without running it."""
    license: str = ""
    copyleft: bool = False
    """GPL or AGPL: only ever run as a separate process (ADR-0001)."""
    homepage: str = ""
    install_hint: str = ""
    """How a person installs the tool; Maruvan never installs it silently (FR-TOOL-03)."""
    install_size: str = ""
    """About how much disk the install takes, such as ``"~5 MB"``; shown before
    ``maruvan tools install`` asks (FR-TOOL-03)."""
    exit_codes: Mapping[int, ExitCode] = field(
        default_factory=lambda: RUARXIVE_EXIT_CODES, hash=False
    )
    """Exit code of the tool to the Maruvan exit code; other non-zero codes are errors."""
    json_progress: bool = False
    """The tool writes Ruarxive JSON Lines events (``--progress json``)."""
    extras: tuple[str, ...] = ()
    """Extras of the distribution that ``maruvan tools install`` asks for."""
    rolling: bool = False
    """The tool follows platforms that change, and an old version stops working: ``maruvan tools
    install`` and ``update`` take the newest version, not :attr:`pinned` (FR-TOOL-04)."""
    also_install: tuple[str, ...] = ()
    """Names of Python distributions that the pinned version imports but does not declare;
    ``maruvan tools install`` puts them into its environment too."""
    image: ContainerImage | None = None
    """The tool runs in a container of this image, which has the version :attr:`pinned`."""

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", self.name):
            raise ValueError(f"invalid tool name {self.name!r}")
        _clauses(self.versions)  # fails early on a typo in a plugin

    @property
    def command(self) -> str:
        return self.executable or self.name

    @property
    def installable(self) -> bool:
        """``maruvan tools install`` can install it (FR-TOOL-03)."""
        return bool(self.pinned and (self.distribution or self.image))

    @property
    def requirement(self) -> str | None:
        """The distribution with its extras, as an installer takes it."""
        extras = f"[{','.join(self.extras)}]" if self.extras else ""
        return f"{self.distribution}{extras}" if self.distribution else None

    def age_note(self, version: str | None, today: dt.date | None = None) -> str:
        """What to say about an old version of a :attr:`rolling` tool whose version is the day
        of its release; empty when there is nothing to say."""
        day = version_day(version) if self.rolling and version else None
        age = ((today or dt.date.today()) - day).days if day else 0
        if age <= OLD_AFTER_DAYS:
            return ""
        return (
            f"{self.name} {version} is {age} days old and platforms change often; update it: "
            f"maruvan tools update {self.name}"
        )


def discover_tools() -> dict[str, ToolSpec]:
    """Tool specs from the ``maruvan.tools`` entry points, by name.

    A broken plugin is skipped with a warning, as with strategies (NFR-REL-04).
    """
    found: dict[str, ToolSpec] = {}
    for ep in entry_points(group=TOOL_ENTRY_POINT_GROUP):
        try:
            obj: Any = ep.load()
            if callable(obj) and not isinstance(obj, ToolSpec):
                obj = obj()
        except Exception as exc:  # a broken plugin must not break the CLI
            warnings.warn(f"tool plugin {ep.name!r} failed to load: {exc}", stacklevel=2)
            continue
        if not isinstance(obj, ToolSpec):
            warnings.warn(f"entry point {ep.name!r} is not a ToolSpec", stacklevel=2)
            continue
        found.setdefault(obj.name, obj)
    return dict(sorted(found.items()))


def strategy_tools(cls: type) -> list[tuple[str, bool]]:
    """``(tool name, required)`` pairs a strategy class declares.

    ``requires`` lists hard dependencies (``tool:wparc``); the optional
    ``optional_requires`` lists tools that only extend a strategy, such as readpst for
    PST files in ``import.mail``.
    """
    pairs: list[tuple[str, bool]] = []
    seen: set[str] = set()
    for attr, required in (("requires", True), ("optional_requires", False)):
        for ref in getattr(cls, attr, ()) or ():
            if isinstance(ref, str) and ref.startswith(TOOL_REF_PREFIX):
                name = ref[len(TOOL_REF_PREFIX) :]
                if name not in seen:
                    seen.add(name)
                    pairs.append((name, required))
    return pairs


# --- finding a tool ------------------------------------------------------------------------


def default_tools_root() -> Path:
    env = os.environ.get(TOOLS_ENV)
    if env:
        return Path(env).expanduser()
    return platformdirs.user_data_path("maruvan", appauthor=False) / "tools"


@dataclass(frozen=True)
class ToolStatus:
    """Whether a tool is usable on this computer (FR-TOOL-02, FR-TOOL-07)."""

    name: str
    state: ToolState
    spec: ToolSpec | None = None
    executable: str | None = None
    version: str | None = None
    source: ToolSource | None = None
    message: str = ""
    engine: Engine | None = None
    """What runs the container of a tool that comes as an image."""

    @property
    def usable(self) -> bool:
        return self.state == "ok"

    def tool(self) -> Tool:
        """The usable tool, or :class:`ToolMissing` with what to do about it."""
        if not self.usable or self.spec is None or self.executable is None:
            raise ToolMissing(self.message, tool=self.name)
        return Tool(
            self.spec, self.executable, self.version, self.source or "path", engine=self.engine
        )

    def describe(self) -> dict[str, Any]:
        spec = self.spec
        info: dict[str, Any] = {
            "name": self.name,
            "state": self.state,
            "version": self.version,
            "path": self.executable,
            "source": self.source,
            "message": self.message,
        }
        if spec is not None:
            info.update(
                {
                    "title": spec.title,
                    "versions": spec.versions,
                    "pinned": spec.pinned,
                    "license": spec.license,
                    "copyleft": spec.copyleft,
                    "homepage": spec.homepage,
                    "install_hint": spec.install_hint,
                    # FR-TOOL-03: `maruvan tools install NAME` can install it
                    "installable": spec.installable,
                }
            )
            if spec.image is not None:
                info["image"] = spec.image.reference
                info["engine"] = self.engine.software() if self.engine is not None else None
        return info


def find_tool(
    spec: ToolSpec | str,
    *,
    registry: Mapping[str, ToolSpec] | None = None,
    tools_root: Path | None = None,
    path: str | None = None,
) -> ToolStatus:
    """Look for a tool: first the managed folder, newest version first, then ``PATH``.

    The first candidate with a supported version wins. A version that cannot be read
    does not make a tool unusable; it is reported in the message.
    """
    if isinstance(spec, str):
        specs = discover_tools() if registry is None else registry
        found_spec = specs.get(spec)
        if found_spec is None:
            return ToolStatus(
                spec,
                "unknown",
                message=f"no external tool named {spec!r} is registered by installed plugins",
            )
        spec = found_spec
    if spec.image is not None:
        return _find_image(spec, spec.image, path)
    root = default_tools_root() if tools_root is None else tools_root
    rejected: ToolStatus | None = None
    for executable, source in _candidates(spec, root, path):
        version, error = probe_version(spec, executable)
        if error is not None:
            status = ToolStatus(
                spec.name,
                "broken",
                spec,
                executable,
                source=source,
                message=f"{spec.name} at {executable} cannot be started: {error}",
            )
        elif version is not None and spec.versions and not version_matches(version, spec.versions):
            status = ToolStatus(
                spec.name,
                "unsupported",
                spec,
                executable,
                version,
                source,
                message=(
                    f"{spec.name} {version} is not supported: Maruvan needs {spec.versions}"
                    + (f"; {spec.install_hint}" if spec.install_hint else "")
                ),
            )
        else:
            note = spec.age_note(version)
            if version is None and spec.versions:
                note = f"version unknown; Maruvan expects {spec.versions}"
            return ToolStatus(spec.name, "ok", spec, executable, version, source, message=note)
        rejected = rejected or status
    if rejected is not None:
        return rejected
    hint = f": {spec.install_hint}" if spec.install_hint else ""
    return ToolStatus(spec.name, "missing", spec, message=f"{spec.name} is not installed{hint}")


def _find_image(spec: ToolSpec, image: ContainerImage, path: str | None) -> ToolStatus:
    """A tool in a container (FR-TOOL-06): an engine that runs, and the image on its disk."""
    found = find_engine(path)
    engine = found.engine
    if engine is None:
        return ToolStatus(
            spec.name,
            "broken" if found.executable else "missing",
            spec,
            found.executable,
            source="container" if found.executable else None,
            message=f"{spec.name} runs in a container, and {found.message}",
        )
    if engine.architecture and engine.architecture not in image.architectures:
        return ToolStatus(
            spec.name,
            "unsupported",
            spec,
            engine.executable,
            source="container",
            message=f"{spec.name} has no image for {engine.architecture}",
            engine=engine,
        )
    if not engine.has(image):
        size = f" ({spec.install_size})" if spec.install_size else ""
        return ToolStatus(
            spec.name,
            "missing",
            spec,
            engine.executable,
            source="container",
            message=f"the image of {spec.name} {spec.pinned} is not downloaded: "
            f"maruvan tools install {spec.name}{size}",
            engine=engine,
        )
    return ToolStatus(
        spec.name, "ok", spec, engine.executable, spec.pinned, "container", engine=engine
    )


def require_tool(spec: ToolSpec | str, **kwargs: Any) -> Tool:
    """A usable tool or :class:`ToolMissing`."""
    return find_tool(spec, **kwargs).tool()


def tool_statuses(
    strategies: Iterable[type] = (),
    *,
    registry: Mapping[str, ToolSpec] | None = None,
    tools_root: Path | None = None,
    path: str | None = None,
) -> dict[str, ToolStatus]:
    """Status of every registered tool and of every tool the strategies refer to."""
    specs = discover_tools() if registry is None else dict(registry)
    names = list(specs)
    for cls in strategies:
        names += [name for name, _ in strategy_tools(cls) if name not in names]
    result: dict[str, ToolStatus] = {}
    for name in sorted(names):
        spec = specs.get(name)
        result[name] = find_tool(
            spec if spec is not None else name, registry=specs, tools_root=tools_root, path=path
        )
    return result


def missing_tools(cls: type, statuses: Mapping[str, ToolStatus]) -> list[ToolStatus]:
    """Required tools of a strategy that are not usable here."""
    return [
        statuses[name]
        for name, required in strategy_tools(cls)
        if required and name in statuses and not statuses[name].usable
    ]


def unusable_tools(
    cls: type,
    *,
    registry: Mapping[str, ToolSpec] | None = None,
    tools_root: Path | None = None,
    path: str | None = None,
) -> list[ToolStatus]:
    """Required tools of one strategy that are not usable here (FR-TOOL-07)."""
    required = [name for name, needed in strategy_tools(cls) if needed]
    if not required:
        return []
    specs = discover_tools() if registry is None else registry
    statuses = [
        find_tool(specs.get(name) or name, registry=specs, tools_root=tools_root, path=path)
        for name in required
    ]
    return [status for status in statuses if not status.usable]


def _candidates(spec: ToolSpec, root: Path, path: str | None) -> list[tuple[str, ToolSource]]:
    found: list[tuple[str, ToolSource]] = []
    managed = root / spec.name
    if managed.is_dir():
        versions = [d for d in managed.iterdir() if d.is_dir() and parse_version(d.name)]
        versions.sort(key=lambda d: parse_version(d.name) or (), reverse=True)
        for directory in versions:
            # a uv or venv environment keeps scripts in bin/ (Scripts\ on Windows); a
            # downloaded binary lies in the version folder itself
            folders = (directory / "bin", directory / "Scripts", directory)
            hit = shutil.which(spec.command, path=os.pathsep.join(str(f) for f in folders))
            if hit is not None:
                found.append((hit, "managed"))
    on_path = shutil.which(spec.command, path=path)
    if on_path is not None and all(on_path != hit for hit, _ in found):
        found.append((on_path, "path"))
    return found


_VERSION_CACHE: dict[tuple[str, str, int, int], tuple[str | None, str | None]] = {}


def probe_version(spec: ToolSpec, executable: str) -> tuple[str | None, str | None]:
    """``(version, error)`` of an executable; the result is cached by file and mtime."""
    try:
        stat = Path(executable).stat()
    except OSError as exc:
        return None, exc.strerror or str(exc)
    key = (spec.name, executable, stat.st_mtime_ns, stat.st_size)
    if key not in _VERSION_CACHE:
        _VERSION_CACHE[key] = _probe_version(spec, executable)
    return _VERSION_CACHE[key]


def _probe_version(spec: ToolSpec, executable: str) -> tuple[str | None, str | None]:
    if spec.distribution:
        version = distribution_version(executable, spec.distribution)
        if version is not None:
            return version, None
    if not spec.version_args:
        return None, None
    try:
        completed = subprocess.run(  # a list of arguments, no shell (NFR-SEC-05)
            [executable, *spec.version_args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=VERSION_TIMEOUT,
            env=tool_environment(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, None
    except OSError as exc:
        return None, exc.strerror or str(exc)
    text = (completed.stdout + b"\n" + completed.stderr).decode("utf-8", "replace")
    match = re.search(spec.version_pattern, text)
    if match is None:
        return None, None
    return (match.group(1) if match.groups() else match.group(0)), None


def distribution_version(executable: str, distribution: str) -> str | None:
    """Version of a Python distribution installed in the environment of ``executable``.

    ``uv tool install`` and ``pipx`` put a script in ``<env>/bin`` (often linked from
    ``~/.local/bin``) whose interpreter lives in the same environment; the version is
    read from ``<env>/lib/python*/site-packages/<name>-<version>.dist-info``, or from the
    ``<name>-<version>-py3.x.egg-info`` that ``setup.py install`` leaves.
    """
    wanted = _normalize(distribution)
    script = Path(executable)
    roots = [script.resolve().parent.parent]
    interpreter = _shebang(script)
    if interpreter is not None:
        roots.append(Path(interpreter).parent.parent)  # not resolved: venv python is a link
    for env_root in roots:
        sites = [*env_root.glob("lib/python*/site-packages"), env_root / "Lib" / "site-packages"]
        for site in sites:
            if not site.is_dir():
                continue
            for info in (*site.glob("*.dist-info"), *site.glob("*.egg-info")):
                name, _, version = info.stem.partition("-")
                version = version.partition("-")[0]
                if version and _normalize(name) == wanted:
                    return version
    return None


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _shebang(script: Path) -> str | None:
    try:
        with script.open("rb") as fh:
            first = fh.readline(512)
    except OSError:
        return None
    if not first.startswith(b"#!"):
        return None
    command = first[2:].decode("utf-8", "replace").strip().split()
    if not command or command[0].endswith("/env"):
        return None
    return command[0]


# --- running a tool ------------------------------------------------------------------------


def tool_environment(
    network: Mapping[str, Any] | None = None, extra: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Environment of a tool process.

    The passphrases of Maruvan credentials are removed; the proxy and the CA bundle of
    the project go into the variables that requests, httpx, aiohttp and curl read.
    """
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(PASSWORD_ENV_PREFIX)}
    network = network or {}
    proxy = network.get("proxy")
    if proxy:
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env[name] = str(proxy)
    ca_bundle = network.get("ca_bundle")
    if ca_bundle:
        for name in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "CURL_CA_BUNDLE"):
            env[name] = str(ca_bundle)
    if extra:
        env.update(extra)
    return env


class ToolError(MaruvanError):
    """A tool ended with an error; the exit code follows the error class of the subclass."""

    def __init__(self, message: str, *, tool: str, returncode: int | None = None) -> None:
        super().__init__(message)
        self.tool = tool
        self.returncode = returncode


class ToolMissing(ToolError):
    """The tool is not installed or its version is not supported (FR-TOOL-07).

    A person has to install it (FR-TOOL-03), like a missing browser.
    """

    exit_code = ExitCode.NEEDS_ACCESS


class ToolFailed(ToolError):
    exit_code = ExitCode.ERROR


class ToolUsageError(ToolError, UsageError):
    pass


class ToolAccessDenied(ToolError, AccessDenied):
    pass


class ToolInvalid(ToolError):
    exit_code = ExitCode.INVALID


class ToolConflict(ToolError, ConflictError):
    pass


class ToolBlocked(ToolError, Blocked):
    pass


class ToolUnavailable(ToolError, Unavailable):
    pass


_ERRORS: dict[ExitCode, type[ToolError]] = {
    ExitCode.USAGE: ToolUsageError,
    ExitCode.NEEDS_ACCESS: ToolAccessDenied,
    ExitCode.INVALID: ToolInvalid,
    ExitCode.CONFLICT: ToolConflict,
    ExitCode.BLOCKED: ToolBlocked,
    ExitCode.UNAVAILABLE: ToolUnavailable,
}


def _see(log: str) -> str:
    """Where to read more; a dry run has no log."""
    return f"; see {log}" if log else ""


@dataclass(frozen=True)
class ToolResult:
    tool: str
    returncode: int
    exit_code: ExitCode
    log: str
    """The log file, relative to the package root (``data/logs/<tool>.log``); empty without a
    package."""
    tail: tuple[str, ...] = ()
    """Last output lines, masked, for messages."""
    finished: dict[str, Any] | None = None
    """The ``finished`` event of a tool with JSON progress."""
    seconds: float = 0.0
    meaningful: bool = False
    """The tool follows a known exit code contract for this code."""

    @property
    def ok(self) -> bool:
        return self.exit_code == ExitCode.OK

    @property
    def partial(self) -> bool:
        return self.exit_code == ExitCode.PARTIAL

    def error(self) -> ToolError | None:
        """The error for this result; ``None`` for success and a partial result."""
        if self.exit_code in (ExitCode.OK, ExitCode.PARTIAL):
            return None
        if self.returncode < 0:
            what = f"was stopped by signal {-self.returncode}"
        else:
            what = f"ended with exit code {self.returncode}"
            if self.meaningful and self.exit_code in TOOL_EXIT_MEANINGS:
                what += f" ({TOOL_EXIT_MEANINGS[self.exit_code]})"
        last = next((line for line in reversed(self.tail) if line.strip()), "")
        message = f"{self.tool} {what}" + (f": {last}" if last else "") + _see(self.log)
        cls = _ERRORS.get(self.exit_code, ToolFailed)
        return cls(message, tool=self.tool, returncode=self.returncode)

    def check(self) -> ToolResult:
        """This result, or the mapped :class:`ToolError` (a partial result passes)."""
        error = self.error()
        if error is not None:
            raise error
        return self


@dataclass(frozen=True)
class Tool:
    """A found tool, ready to run."""

    spec: ToolSpec
    executable: str
    version: str | None
    source: ToolSource = "path"
    engine: Engine | None = None
    """Of a tool in a container: :attr:`executable` is the client of this engine."""

    terminate_grace: ClassVar[float] = TERMINATE_GRACE
    watch_interval: ClassVar[float] = WATCH_INTERVAL

    @property
    def name(self) -> str:
        return self.spec.name

    def software(self) -> dict[str, str]:
        """Entry of ``software`` in the manifest (FR-TOOL-05)."""
        image = {"image": self.spec.image.reference} if self.spec.image is not None else {}
        return {"name": self.name, "version": self.version or "unknown", **image}

    def raw_dir(self, ctx: JobContext) -> Path:
        """``data/raw/<tool>/`` of the capture: the native output of the tool (FR-STR-11)."""
        return ctx.require_package().path(f"raw/{self.name}/.keep").parent

    async def run(
        self,
        args: Sequence[str | os.PathLike[str]],
        ctx: JobContext,
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        secrets: Sequence[str] = (),
        on_line: LineHandler | None = None,
        watch: Path | None = None,
        timeout: float | None = None,
        log: str | None = None,
        output: Path | None = None,
    ) -> ToolResult:
        """Run the tool and wait for it; cancelling the task stops the tool.

        ``cwd`` defaults to ``data/raw/<tool>/``. ``secrets`` are masked in the log and in
        events. ``watch`` is a folder whose growth is reported as progress while the tool
        has no JSON progress. ``output`` is a file for the standard output of a tool that
        answers there: it is not in the log and not masked. Without a package, in a dry run,
        ``cwd`` is needed and there is no log. A non-zero exit code is not raised: call
        :meth:`ToolResult.check` or look at :attr:`ToolResult.exit_code`.
        """
        guard = getattr(ctx, "disk_guard", None)
        if guard is not None:
            await guard.wait(now=True)  # FR-JOB-09: a tool does not start on a full disk
        from .gate import Gate  # it needs the network settings, and they need this module

        environment = tool_environment(ctx.network, env)
        async with Gate(ctx.network) as gate:
            if gate.limited:  # FR-NET-07: what the tool loads is counted
                await gate.lead(environment)
                secrets = [*secrets, gate.password]
            run = self._prepare(
                *(args, ctx, cwd, environment, secrets, on_line, watch, timeout, log, output)
            )
            try:
                returncode = await run.wait_async()
            finally:
                run.close()
        return run.result(returncode)

    async def run_container(
        self,
        args: Sequence[str],
        ctx: JobContext,
        *,
        name: str,
        folders: Mapping[Path, str],
        hosts: Mapping[str, str] | None = None,
        secrets: Sequence[str] = (),
        on_line: LineHandler | None = None,
        log: str | None = None,
    ) -> ToolResult:
        """:meth:`run` for a tool in a container (FR-TOOL-06). ``args`` are those of its program,
        ``name`` is that of the container, and ``folders`` are what it sees of this computer.

        A container of that name that an earlier run left is removed first: a killed Maruvan
        cannot stop it. Its program gets no variables and no proxy of this computer."""
        assert self.engine is not None and self.spec.image is not None
        container = Container(
            self.engine,
            self.spec.image,
            name,
            folders=folders,
            hosts=hosts or {},
            grace=self.terminate_grace,
        )
        guard = getattr(ctx, "disk_guard", None)
        if guard is not None:
            await guard.wait(now=True)
        await asyncio.to_thread(self.engine.remove, name)
        if self.engine.software() not in ctx.software:
            ctx.software.append(self.engine.software())
        run = self._prepare(
            container.command(args),
            ctx,
            next(iter(folders)),
            tool_environment(ctx.network),
            secrets,
            on_line,
            None,
            None,
            log,
            None,
            container=container,
        )
        try:
            returncode = await run.wait_async()
        finally:
            run.close()
            # the client can be gone while the container runs on
            await asyncio.to_thread(self.engine.remove, name)
        return run.result(returncode)

    def run_sync(
        self,
        args: Sequence[str | os.PathLike[str]],
        ctx: JobContext,
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        secrets: Sequence[str] = (),
        on_line: LineHandler | None = None,
        watch: Path | None = None,
        timeout: float | None = None,
        log: str | None = None,
        output: Path | None = None,
    ) -> ToolResult:
        """:meth:`run` for synchronous strategy code; Ctrl+C stops the tool. For a tool that does
        not use the network: the bandwidth limit does not reach it."""
        environment = tool_environment(ctx.network, env)
        run = self._prepare(
            *(args, ctx, cwd, environment, secrets, on_line, watch, timeout, log, output)
        )
        try:
            returncode = run.wait_sync()
        finally:
            run.close()
        return run.result(returncode)

    def _prepare(
        self,
        args: Sequence[str | os.PathLike[str]],
        ctx: JobContext,
        cwd: Path | None,
        env: dict[str, str],
        secrets: Sequence[str],
        on_line: LineHandler | None,
        watch: Path | None,
        timeout: float | None,
        log: str | None,
        output: Path | None,
        *,
        container: Container | None = None,
    ) -> _Run:
        package = ctx.package if cwd is not None else ctx.require_package()
        log_rel = log or f"logs/{self.name}.log"
        if package is None:
            log_path, log_rel = Path(os.devnull), ""
        else:
            log_path = package.path(log_rel)
            package.register(log_rel, "log", "text/plain")
        directory = cwd if cwd is not None else self.raw_dir(ctx)
        directory.mkdir(parents=True, exist_ok=True)
        if self.software() not in ctx.software:
            ctx.software.append(self.software())
        masker = LogMasker(secrets, directory if package is None else package.root)
        command = [self.executable, *(os.fspath(a) for a in args)]
        program = container.engine.name if container is not None else self.name
        shown = " ".join([program, *(masker(os.fspath(a)) for a in args)])
        ctx.events.emit("log", level="info", message=f"running {shown}")
        return _Run(
            tool=self,
            command=command,
            cwd=directory,
            env=env,
            events=ctx.events,
            log_path=log_path,
            log_rel=f"data/{Path(log_rel).as_posix()}" if log_rel else "",
            shown=shown,
            masker=masker,
            on_line=on_line,
            watch=watch,
            timeout=timeout,
            output=output,
            container=container,
        )


class LogMasker:
    """Secrets become ``***``; the capture folder and the home folder are not disclosed."""

    def __init__(self, secrets: Sequence[str], capture: Path) -> None:
        pairs = [(s, "***") for s in secrets if s]
        pairs += [(str(capture), "<capture>"), (str(capture.resolve()), "<capture>")]
        home = str(Path.home())
        if len(home) > 1:
            pairs.append((home, "~"))
        # longer first: a secret inside a path is still masked
        self.pairs = sorted(set(pairs), key=lambda p: len(p[0]), reverse=True)

    def __call__(self, text: str) -> str:
        for old, new in self.pairs:
            if old in text:
                text = text.replace(old, new)
        if "://" in text:
            text = _URL.sub(lambda m: mask_written_url(m.group(0)), text)
        return text


class _Run:
    """One process of a tool: output handling shared by the async and the sync driver."""

    def __init__(
        self,
        *,
        tool: Tool,
        command: list[str],
        cwd: Path,
        env: dict[str, str],
        events: Emitter,
        log_path: Path,
        log_rel: str,
        shown: str,
        masker: LogMasker,
        on_line: LineHandler | None,
        watch: Path | None,
        timeout: float | None,
        output: Path | None,
        container: Container | None = None,
    ) -> None:
        self.tool = tool
        self.container = container
        self.command = command
        self.cwd = cwd
        self.env = env
        self.events = events
        self.log_rel = log_rel
        self.mask = masker
        self.on_line = on_line
        self.watch = watch
        self.timeout = timeout
        self.tail: deque[str] = deque(maxlen=TAIL_LINES)
        self.finished: dict[str, Any] | None = None
        self.buffers: dict[str, bytes] = {"stdout": b"", "stderr": b""}
        self.started = time.monotonic()
        self.last_growth: tuple[int, int] | None = None
        self.timed_out = False
        self.output: IO[bytes] | None = None if output is None else output.open("wb")
        self.log: IO[bytes] = log_path.open("ab")
        self.log.write(f"$ {shown}\n".encode())
        self.log.flush()

    # output

    def feed(self, stream: str, chunk: bytes) -> None:
        data = self.buffers[stream] + chunk
        *lines, rest = data.split(b"\n")
        for line in lines:
            self.line(stream, line)
        if len(rest) > 1024 * 1024:  # a huge line without an end: keep it out of memory
            self.line(stream, rest)
            rest = b""
        self.buffers[stream] = rest

    def flush(self) -> None:
        for stream, rest in self.buffers.items():
            if rest:
                self.line(stream, rest)
            self.buffers[stream] = b""

    def line(self, stream: str, raw: bytes) -> None:
        text = self.mask(raw.decode("utf-8", "replace").rstrip("\r"))
        self.log.write(text.encode("utf-8") + b"\n")
        if self.tool.spec.json_progress and text.startswith("{") and self._event(text):
            return
        if not text.strip():
            return
        self.tail.append(text)
        self.events.emit("log", level="debug", message=f"{self.tool.name}: {text[:MAX_EVENT_TEXT]}")
        if self.on_line is not None:
            self.on_line(stream, text)

    def _event(self, text: str) -> bool:
        """Forward a JSON progress event of the tool; ``False`` if it is not one."""
        try:
            event = json.loads(text)
        except ValueError:
            return False
        if not isinstance(event, dict) or not isinstance(event.get("event"), str):
            return False
        name = self.tool.name
        kind = event["event"]
        message = event.get("message")
        message = str(message)[:MAX_EVENT_TEXT] if message else None
        if kind == "progress":
            current = event.get("current")
            self.events.progress(
                str(event.get("phase") or name),
                done=_int(event.get("done")),
                total=_int(event.get("total")),
                bytes_=_int(event.get("bytes")),
                current=mask_written_url(str(current)) if current else None,
                message=message,
            )
        elif kind == "warning":
            self.events.warning(f"{name}: {message or 'warning'}")
        elif kind == "error":
            self.tail.append(message or "error")
            self.events.error(f"{name}: {message or 'error'}")
        elif kind == "wait":
            seconds = event.get("seconds")
            self.events.wait(
                float(seconds) if isinstance(seconds, int | float) else 0.0,
                f"{name}: {message or 'waiting'}",
            )
        elif kind == "blocked":
            self.events.emit("blocked", level="warning", message=f"{name}: {message or 'blocked'}")
        elif kind == "finished":
            self.finished = event
            self.events.emit("log", level="debug", message=f"{name}: finished ({message or ''})")
        else:
            self.events.emit("log", level="debug", message=f"{name}: {message or kind}")
        return True

    def tick(self) -> None:
        """Report the growth of the watched folder; enforce the time limit."""
        if self.watch is not None and self.watch.is_dir():
            files = size = 0
            for path in self.watch.rglob("*"):
                if path.is_file() and not path.is_symlink():
                    files += 1
                    size += path.stat().st_size
            if (files, size) != self.last_growth:
                self.last_growth = (files, size)
                self.events.progress(
                    self.tool.name, done=files, bytes_=size, message="files written"
                )
        self.log.flush()
        if self.timeout is not None and time.monotonic() - self.started > self.timeout:
            self.timed_out = True
            raise _Timeout

    # drivers

    async def wait_async(self) -> int:
        process = await asyncio.create_subprocess_exec(  # no shell (NFR-SEC-05)
            *self.command,
            cwd=self.cwd,
            env=self.env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=self.output or asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        async def pump(reader: asyncio.StreamReader | None, stream: str) -> None:
            if reader is None:
                return
            while chunk := await reader.read(65536):
                self.feed(stream, chunk)

        pumps = [
            asyncio.ensure_future(pump(process.stdout, "stdout")),
            asyncio.ensure_future(pump(process.stderr, "stderr")),
        ]
        waiter = asyncio.ensure_future(process.wait())
        try:
            while not waiter.done():
                await asyncio.wait({waiter}, timeout=self.tool.watch_interval)
                if not waiter.done():
                    self.tick()
            await asyncio.gather(*pumps)
        except BaseException:
            for task in pumps:
                task.cancel()
            await self._stop_async(process, waiter)
            if self.timed_out:
                raise self._timeout_error() from None
            raise
        return waiter.result()

    async def _stop_async(self, process: asyncio.subprocess.Process, waiter: Any) -> None:
        if process.returncode is not None:
            return
        if self.container is not None:
            # the client passes no signal on everywhere, and its end is not that of the container
            self._note(f"stopping the container {self.container.name}")
            await asyncio.to_thread(self.container.stop, waiter.done)
            try:
                await asyncio.wait_for(asyncio.shield(waiter), CLIENT_GRACE)
            except TimeoutError:
                process.kill()
                await asyncio.shield(waiter)
            return
        self._note("stopping: SIGTERM")
        try:
            process.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(asyncio.shield(waiter), self.tool.terminate_grace)
        except TimeoutError:
            self._note(f"still running after {self.tool.terminate_grace:.0f} s: SIGKILL")
            process.kill()
            await asyncio.shield(waiter)

    def wait_sync(self) -> int:
        process = subprocess.Popen(  # no shell (NFR-SEC-05)
            self.command,
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=self.output or subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        chunks: queue.Queue[tuple[str, bytes | None]] = queue.Queue()

        def pump(reader: IO[bytes] | None, stream: str) -> None:
            if reader is None:
                chunks.put((stream, None))
                return
            try:
                while chunk := os.read(reader.fileno(), 65536):
                    chunks.put((stream, chunk))
            except (OSError, ValueError):
                pass
            finally:
                chunks.put((stream, None))

        threads = [
            threading.Thread(target=pump, args=(process.stdout, "stdout"), daemon=True),
            threading.Thread(target=pump, args=(process.stderr, "stderr"), daemon=True),
        ]
        for thread in threads:
            thread.start()
        try:
            open_streams = len(threads)
            while open_streams:
                try:
                    stream, chunk = chunks.get(timeout=self.tool.watch_interval)
                except queue.Empty:
                    self.tick()
                    continue
                if chunk is None:
                    open_streams -= 1
                else:
                    self.feed(stream, chunk)
            returncode = process.wait()
        except BaseException:
            self._stop_sync(process)
            if self.timed_out:
                raise self._timeout_error() from None
            raise
        finally:
            for thread in threads:
                thread.join(timeout=1)
        return returncode

    def _stop_sync(self, process: subprocess.Popen[bytes]) -> None:
        if process.poll() is not None:
            return
        self._note("stopping: SIGTERM")
        process.terminate()
        try:
            process.wait(self.tool.terminate_grace)
        except subprocess.TimeoutExpired:
            self._note(f"still running after {self.tool.terminate_grace:.0f} s: SIGKILL")
            process.kill()
            process.wait()

    def _note(self, text: str) -> None:
        self.log.write(f"maruvan: {text}\n".encode())
        self.log.flush()
        self.events.emit("log", level="info", message=f"{self.tool.name}: {text}")

    def _timeout_error(self) -> ToolFailed:
        return ToolFailed(
            f"{self.tool.name} did not finish in {self.timeout:.0f} s and was stopped"
            + _see(self.log_rel),
            tool=self.tool.name,
        )

    def close(self) -> None:
        self.flush()
        self.log.close()
        if self.output is not None:
            self.output.close()

    def result(self, returncode: int) -> ToolResult:
        known = self.tool.spec.exit_codes
        if returncode == 0:
            exit_code = ExitCode.OK
        elif returncode > 0:
            exit_code = known.get(returncode, ExitCode.ERROR)
        else:  # stopped by a signal
            exit_code = ExitCode.ERROR
        with open(self.log.name, "ab") as fh:
            fh.write(f"exit code {returncode}\n".encode())
        seconds = time.monotonic() - self.started
        self.events.emit(
            "log",
            level="info" if exit_code in (ExitCode.OK, ExitCode.PARTIAL) else "warning",
            message=f"{self.tool.name} ended with exit code {returncode} in {seconds:.1f} s",
        )
        return ToolResult(
            self.tool.name,
            returncode,
            exit_code,
            self.log_rel,
            tuple(self.tail),
            self.finished,
            seconds,
            returncode in known,
        )


class _Timeout(Exception):
    """The time limit of a tool run is over."""


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


__all__ = [
    "RUARXIVE_EXIT_CODES",
    "TOOLS_ENV",
    "Tool",
    "ToolError",
    "ToolFailed",
    "ToolMissing",
    "ToolResult",
    "ToolSpec",
    "ToolStatus",
    "default_tools_root",
    "discover_tools",
    "distribution_version",
    "find_tool",
    "missing_tools",
    "parse_version",
    "probe_version",
    "require_tool",
    "strategy_tools",
    "tool_environment",
    "tool_statuses",
    "unusable_tools",
    "version_day",
    "version_matches",
]
