"""Installing external tools into the managed folder (FR-TOOL-03, FR-TOOL-09).

Maruvan installs a tool only when the user asks for it (``maruvan tools install``), after a
confirmation that names the version, where it goes and about how large it is. A Python
tool, one whose :class:`~maruvan_core.tools.ToolSpec` has ``distribution`` and ``pinned``,
goes into an environment of its own, ``<tools>/<name>/<version>/``, made by uv from the
pinned version: isolated from Maruvan and from the other tools, and found there first by
:func:`~maruvan_core.tools.find_tool`. A tool packaged by the operating system, such as
readpst, is not installed by Maruvan; its install hint says how.

``maruvan-install.json`` in the environment marks it as installed by Maruvan: only such
environments are removed when ``maruvan tools update`` replaces a version. Downloaded
binaries with checksums are not part of this yet.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import MaruvanError, UsageError
from .tools import ToolMissing, ToolSpec, distribution_version, parse_version

UV_ENV = "MARUVAN_UV"
"""The uv executable to use; by default ``uv`` on ``PATH``."""
MARKER = "maruvan-install.json"
TIMEOUT = 900.0
"""Seconds one uv command may take: a slow mirror, a large dependency."""


@dataclass(frozen=True)
class InstallPlan:
    """What ``maruvan tools install`` would do for one tool."""

    spec: ToolSpec
    version: str
    target: Path
    installed: bool
    """The pinned version is already in the managed folder, installed by Maruvan."""

    @property
    def size(self) -> str | None:
        return self.spec.install_size or None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.spec.name,
            "distribution": self.spec.distribution,
            "version": self.version,
            "with": list(self.spec.also_install),
            "path": str(self.target),
            "size": self.size,
            "installed": self.installed,
        }


@dataclass(frozen=True)
class Installed:
    """A tool that ``install`` put into the managed folder."""

    plan: InstallPlan
    executable: Path
    bytes: int
    removed: tuple[Path, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.plan.to_dict(),
            "installed": True,
            "executable": str(self.executable),
            "bytes": self.bytes,
            "removed": [str(path) for path in self.removed],
        }


def not_installable(spec: ToolSpec) -> str | None:
    """Why Maruvan cannot install the tool, or ``None`` when it can."""
    if spec.distribution and spec.pinned:
        return None
    hint = f": {spec.install_hint}" if spec.install_hint else ""
    return f"{spec.name} is not a Python tool that Maruvan installs; install it yourself{hint}"


def plan_install(spec: ToolSpec, root: Path) -> InstallPlan:
    """The install of the pinned version of a Python tool into ``root``."""
    reason = not_installable(spec)
    if reason is not None:
        raise UsageError(reason)
    assert spec.pinned is not None
    target = root / spec.name / spec.pinned
    return InstallPlan(spec, spec.pinned, target, _usable(spec, target, spec.pinned))


def managed_installs(spec: ToolSpec, root: Path) -> list[Path]:
    """Environments of the tool that Maruvan installed, newest version first."""
    folder = root / spec.name
    if not folder.is_dir():
        return []
    found = [d for d in folder.iterdir() if (d / MARKER).is_file() and parse_version(d.name)]
    return sorted(found, key=lambda d: parse_version(d.name) or (), reverse=True)


def find_uv() -> str:
    """The uv executable: ``MARUVAN_UV``, or ``uv`` on ``PATH``."""
    configured = os.environ.get(UV_ENV, "").strip()
    found = shutil.which(configured) if configured else shutil.which("uv")
    if found is None:
        where = f"{UV_ENV}={configured!r} is not an executable" if configured else "no uv on PATH"
        raise ToolMissing(
            f"installing a Python tool needs uv ({where}): see "
            "https://docs.astral.sh/uv/getting-started/installation/",
            tool="uv",
        )
    return found


def install(
    plan: InstallPlan,
    *,
    replace_older: bool = False,
    uv: str | None = None,
    say: Callable[[str], None] | None = None,
) -> Installed:
    """Make the environment of ``plan`` with uv and install the pinned version into it.

    With ``replace_older``, environments of other versions that Maruvan installed are
    removed afterwards (``maruvan tools update``)."""
    spec = plan.spec
    assert spec.distribution is not None
    command = uv or find_uv()
    target = plan.target
    if target.exists():
        _remove(target)  # a broken or unfinished environment of the same version
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        if say is not None:
            say(f"making the environment {target}")
        _uv(command, ["venv", "--quiet", "--python", sys.executable, str(target)])
        if say is not None:
            packages = " and ".join([f"{spec.distribution}=={plan.version}", *spec.also_install])
            say(f"installing {packages} with uv")
        _uv(
            command,
            [
                "pip",
                "install",
                "--quiet",
                "--python",
                str(target),
                f"{spec.distribution}=={plan.version}",
                *spec.also_install,
            ],
        )
        executable = _executable(spec, target)
        version = distribution_version(str(executable), spec.distribution)
        if version != plan.version:
            raise MaruvanError(
                f"uv installed {spec.distribution} {version or 'of an unknown version'}, "
                f"not {plan.version}"
            )
        record = {
            "tool": spec.name,
            "distribution": spec.distribution,
            "version": plan.version,
            "installer": "uv",
            "installed_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        (target / MARKER).write_text(json.dumps(record, indent=2), encoding="utf-8")
    except BaseException:
        _remove(target)
        raise
    removed: list[Path] = []
    if replace_older:
        for other in managed_installs(spec, target.parent.parent):
            if other.resolve() != target.resolve():
                _remove(other)
                removed.append(other)
    return Installed(plan, executable, _size(target), tuple(removed))


# --- internals ----------------------------------------------------------------------------


def _usable(spec: ToolSpec, target: Path, version: str) -> bool:
    if not (target / MARKER).is_file() or spec.distribution is None:
        return False
    try:
        executable = _executable(spec, target)
    except MaruvanError:
        return False
    if distribution_version(str(executable), spec.distribution) != version:
        return False
    # an environment that an earlier Maruvan made without them is made again
    return all(distribution_version(str(executable), name) for name in spec.also_install)


def _executable(spec: ToolSpec, target: Path) -> Path:
    folders = os.pathsep.join(str(target / name) for name in ("bin", "Scripts"))
    found = shutil.which(spec.command, path=folders)
    if found is None:
        raise MaruvanError(
            f"the environment {target} has no {spec.command} after the install of "
            f"{spec.distribution}"
        )
    return Path(found)


def _uv(command: str, args: list[str]) -> None:
    environment = {**os.environ, "UV_PYTHON_DOWNLOADS": "never", "NO_COLOR": "1"}
    try:
        done = subprocess.run(
            [command, *args],
            capture_output=True,
            encoding="utf-8",  # not that of the system: a path may have any letters
            errors="replace",
            timeout=TIMEOUT,
            env=environment,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise MaruvanError(f"uv {args[0]} did not finish in {TIMEOUT:.0f} s") from None
    except OSError as exc:
        raise ToolMissing(
            f"cannot start uv at {command}: {exc.strerror or exc}", tool="uv"
        ) from exc
    if done.returncode != 0:
        lines = [line for line in (done.stderr or done.stdout or "").splitlines() if line.strip()]
        tail = lines[-1].strip() if lines else f"exit code {done.returncode}"
        raise MaruvanError(f"uv {' '.join(args[:2])} failed: {tail}")


def _remove(path: Path) -> None:
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise MaruvanError(f"cannot remove {path}: {exc.strerror or exc}") from exc


def _size(path: Path) -> int:
    total = 0
    for folder, _dirs, names in os.walk(path):
        for name in names:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                continue
    return total
