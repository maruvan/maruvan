"""Installing external tools into the managed folder (FR-TOOL-03, FR-TOOL-09).

Maruvan installs a tool only when the user asks for it (``maruvan tools install``), after a
confirmation that names the version, where it goes and about how large it is. A Python
tool, one whose :class:`~maruvan_core.tools.ToolSpec` has ``distribution`` and ``pinned``,
goes into an environment of its own, ``<tools>/<name>/<version>/``, made by uv from the
pinned version: isolated from Maruvan and from the other tools, and found there first by
:func:`~maruvan_core.tools.find_tool`. A tool packaged by the operating system, such as
readpst, is not installed by Maruvan; its install hint says how.

A tool that follows platforms, such as yt-dlp, is ``rolling`` (FR-TOOL-04): its newest version
is installed, which the index of Python packages names (:func:`newest_version`). Nobody asks the
index before the user runs ``maruvan tools install`` or ``maruvan tools update``.

A tool that comes as a container image (FR-TOOL-06) is downloaded by Docker or Podman, by the
digest of the image. In the managed folder it has only ``maruvan-install.json``, which names the
engine and the image, so ``maruvan tools update`` knows which older images to remove.

``maruvan-install.json`` in the environment marks it as installed by Maruvan: only such
environments are removed when ``maruvan tools update`` replaces a version. Downloaded
binaries with checksums are not part of this yet.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .containers import ContainerImage, Engine, download, find_engine
from .errors import MaruvanError, Unreachable, UsageError
from .tools import (
    ToolMissing,
    ToolSpec,
    distribution_version,
    parse_version,
    version_matches,
)

UV_ENV = "MARUVAN_UV"
"""The uv executable to use; by default ``uv`` on ``PATH``."""
INDEX_ENV = "MARUVAN_PACKAGE_INDEX"
"""Where the newest version of a tool is asked for, by default :data:`INDEX`."""
INDEX = "https://pypi.org/pypi"
INDEX_TIMEOUT = 30.0
MARKER = "maruvan-install.json"
_VERSION = re.compile(r"\d+(\.\d+)*((\.?(post|dev)|a|b|rc)\d+)*")
TIMEOUT = 900.0
"""Seconds one uv command may take: a slow mirror, a large dependency."""
IMAGE_TIMEOUT = 3 * 3600.0
"""Seconds the download of an image may take: it has a gigabyte or more."""


@dataclass(frozen=True)
class InstallPlan:
    """What ``maruvan tools install`` would do for one tool."""

    spec: ToolSpec
    version: str
    target: Path
    installed: bool
    """This version is already in the managed folder, installed by Maruvan."""
    note: str = ""
    """Why it is not the newest version, when it should be."""
    engine: Engine | None = None
    """What downloads the image of a tool that runs in a container."""

    @property
    def size(self) -> str | None:
        return self.spec.install_size or None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.spec.name,
            "distribution": self.spec.distribution,
            "version": self.version,
            "with": list(self.spec.also_install),
            **({"image": self.spec.image.reference} if self.spec.image is not None else {}),
            **({"engine": self.engine.software()} if self.engine is not None else {}),
            "path": str(self.target),
            "size": self.size,
            "installed": self.installed,
            **({"note": self.note} if self.note else {}),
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
    if spec.installable:
        return None
    hint = f": {spec.install_hint}" if spec.install_hint else ""
    return f"{spec.name} is not a Python tool that Maruvan installs; install it yourself{hint}"


def plan_install(spec: ToolSpec, root: Path, *, update: bool = False) -> InstallPlan:
    """The install of a Python tool into ``root``: of the pinned version, or of the newest one of
    a ``rolling`` tool. Without an answer of the index an install takes the pinned version, and
    an ``update`` fails: it would change nothing and look as if it did."""
    reason = not_installable(spec)
    if reason is not None:
        raise UsageError(reason)
    assert spec.pinned is not None
    if spec.image is not None:
        found = find_engine()
        if found.engine is None:
            raise ToolMissing(
                f"{spec.name} runs in a container, and {found.message}", tool="docker"
            )
        target = root / spec.name / spec.pinned
        there = found.engine.has(spec.image)
        return InstallPlan(spec, spec.pinned, target, there, engine=found.engine)
    version, note = spec.pinned, ""
    if spec.rolling:
        try:
            version, note = newest_version(spec)
        except Unreachable as exc:
            if update:
                raise
            newer = _newest_installed(spec, root)
            if newer is not None:
                return InstallPlan(spec, newer, root / spec.name / newer, True, str(exc))
            note = f"{exc}; {version} is the version this Maruvan was made with"
    target = root / spec.name / version
    return InstallPlan(spec, version, target, _usable(spec, target, version), note)


def _newest_installed(spec: ToolSpec, root: Path) -> str | None:
    """The newest version that Maruvan installed here, if it is newer than the pinned one."""
    folders = (root / spec.name).iterdir() if (root / spec.name).is_dir() else ()
    found = [one.name for one in folders if _usable(spec, one, one.name)]
    newest = max(found, key=lambda one: parse_version(one) or (), default=None)
    pinned = parse_version(spec.pinned or "") or ()
    return newest if newest is not None and (parse_version(newest) or ()) > pinned else None


def newest_version(spec: ToolSpec) -> tuple[str, str]:
    """The newest release of a tool that Maruvan supports, and why it is not the newest of all.

    The index names it; a version outside ``spec.versions`` is not taken."""
    assert spec.distribution is not None and spec.pinned is not None
    index = (os.environ.get(INDEX_ENV, "").strip() or INDEX).rstrip("/")
    url = f"{index}/{spec.distribution}/json"
    try:
        answer = httpx.get(url, timeout=INDEX_TIMEOUT, follow_redirects=True)
        answer.raise_for_status()
        newest = str(answer.json()["info"]["version"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise Unreachable(
            f"the newest version of {spec.name} is not known: {url} did not answer as expected "
            f"({type(exc).__name__})"
        ) from None
    if _VERSION.fullmatch(newest) is None:  # it becomes the name of a folder
        raise Unreachable(f"{url} gives no version of {spec.name}")
    if spec.versions and not version_matches(newest, spec.versions):
        return spec.pinned, f"{newest} is not supported by this Maruvan ({spec.versions})"
    return newest, ""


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
    if spec.image is not None:
        return _install_image(plan, spec.image, replace_older=replace_older, say=say)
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
            packages = " and ".join([f"{spec.requirement}=={plan.version}", *spec.also_install])
            say(f"installing {packages} with uv")
        _uv(
            command,
            [
                "pip",
                "install",
                "--quiet",
                "--python",
                str(target),
                f"{spec.requirement}=={plan.version}",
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
            **({"extras": list(spec.extras)} if spec.extras else {}),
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


def _install_image(
    plan: InstallPlan,
    image: ContainerImage,
    *,
    replace_older: bool,
    say: Callable[[str], None] | None,
) -> Installed:
    """Download the image of a tool, and with ``replace_older`` remove the earlier ones that
    Maruvan downloaded. An image that a container uses stays: the engine refuses it."""
    engine = plan.engine
    assert engine is not None
    if not engine.has(image):
        if say is not None:
            say(f"downloading {image.reference} with {engine.name}: this takes a while")
        done = download(engine, image, timeout=IMAGE_TIMEOUT)
        if done is None:
            raise MaruvanError(f"{engine.name} did not download {image.reference}")
        if done.returncode != 0 or not engine.has(image):
            lines = [line.strip() for line in (done.stderr or "").splitlines() if line.strip()]
            tail = lines[-1] if lines else f"exit code {done.returncode}"
            raise MaruvanError(f"{engine.name} pull failed: {tail}")
    record = {
        "tool": plan.spec.name,
        "image": image.reference,
        "version": plan.version,
        "installer": engine.name,
        "installed_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    plan.target.mkdir(parents=True, exist_ok=True)
    (plan.target / MARKER).write_text(json.dumps(record, indent=2), encoding="utf-8")
    removed: list[Path] = []
    for other in managed_installs(plan.spec, plan.target.parent.parent) if replace_older else ():
        if other.resolve() == plan.target.resolve():
            continue
        old = json.loads((other / MARKER).read_text(encoding="utf-8")).get("image")
        if (
            isinstance(old, str)
            and old.startswith(f"{image.repository}@")
            and old != image.reference
        ):
            engine.call("image", "rm", old)
        _remove(other)
        removed.append(other)
    return Installed(plan, Path(engine.executable), _image_size(engine, image), tuple(removed))


def _image_size(engine: Engine, image: ContainerImage) -> int:
    done = engine.call("image", "inspect", "--format", "{{.Size}}", image.reference)
    said = done.stdout.strip() if done is not None and done.returncode == 0 else ""
    return int(said) if said.isdigit() else 0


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
