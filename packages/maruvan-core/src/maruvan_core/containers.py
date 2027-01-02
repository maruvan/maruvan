"""Docker and Podman for the tools that come as a container image (FR-TOOL-06, ADR-0068).

Maruvan talks to the command-line client of the engine, never to its socket. The engine has to be
there and run already: Maruvan does not install or start it. An image is named by its digest, so
it is the same one on every computer, and it is downloaded only by ``maruvan tools install``
(FR-TOOL-03): a container is started with ``--pull never``.

A container has a name that Maruvan gave it, because its process belongs to the engine and not to
the client that Maruvan started: to stop the client does not stop it.
"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .credentials import PASSWORD_ENV_PREFIX

ENGINE_ENV = "MARUVAN_CONTAINER_ENGINE"
"""The engine to use: ``docker``, ``podman`` or a path; by default the first that runs."""
ENGINES = ("docker", "podman")
ANSWER_TIMEOUT = 15.0
"""Seconds for a question to the engine. One that starts up or hangs does not answer."""
CALL_TIMEOUT = 60.0
ARCHITECTURES = {"x86_64": "amd64", "aarch64": "arm64"}
HOST_NAME = "host.docker.internal"
"""The computer itself, as a container sees it."""
HOST_NAMES = (HOST_NAME, "gateway.docker.internal", "host.containers.internal")
"""All names that Docker and Podman give the computer in a container."""
NOWHERE = "255.255.255.255"
"""For :attr:`Container.hosts`: a name that leads nowhere. The system refuses it at once."""
SELINUX = Path("/sys/fs/selinux/enforce")
NO_ENGINE = (
    "install Docker (https://docs.docker.com/get-started/get-docker/) or Podman "
    "(https://podman.io/docs/installation)"
)


@dataclass(frozen=True)
class ContainerImage:
    """An image that a tool runs in."""

    repository: str
    """With its registry, which Podman needs: ``docker.io/webrecorder/browsertrix-crawler``."""
    digest: str
    """``sha256:…`` of the index of the image, the same for every architecture."""
    architectures: tuple[str, ...] = ("amd64", "arm64")

    @property
    def reference(self) -> str:
        return f"{self.repository}@{self.digest}"


@dataclass(frozen=True)
class Engine:
    """Docker or Podman that answers."""

    executable: str
    name: str
    """``docker`` or ``podman``."""
    version: str
    architecture: str = ""

    def software(self) -> dict[str, str]:
        return {"name": self.name, "version": self.version}

    def call(
        self, *args: str, timeout: float = CALL_TIMEOUT
    ) -> subprocess.CompletedProcess[str] | None:
        """Run a command of the engine; ``None`` when it cannot be started or does not answer."""
        return _call(self.executable, *args, timeout=timeout)

    def has(self, image: ContainerImage) -> bool:
        done = self.call("image", "inspect", "--format", "{{.Id}}", image.reference)
        return done is not None and done.returncode == 0

    def signal(self, container: str) -> None:
        """Ask the program in a container to end."""
        self.call("kill", "--signal", "TERM", container)

    def remove(self, container: str) -> None:
        """Stop a container at once, if it is there."""
        self.call("rm", "--force", container)


@dataclass(frozen=True)
class EngineStatus:
    engine: Engine | None = None
    executable: str | None = None
    """What was found, also when it does not answer."""
    message: str = ""


def find_engine(path: str | None = None) -> EngineStatus:
    """The container engine of this computer: Docker, then Podman, the first that runs."""
    chosen = os.environ.get(ENGINE_ENV, "").strip()
    silent: EngineStatus | None = None
    for name in (chosen,) if chosen else ENGINES:
        executable = shutil.which(name, path=path)
        if executable is None:
            continue
        status = _ask(executable)
        if status.engine is not None:
            return status
        silent = silent or status
    if silent is not None:
        return silent
    if chosen:
        return EngineStatus(message=f"{ENGINE_ENV}={chosen!r} is not an executable")
    return EngineStatus(message=f"neither Docker nor Podman is installed: {NO_ENGINE}")


def _ask(executable: str) -> EngineStatus:
    """What an engine says of itself. ``version`` of Podman on Linux has no part about a server:
    there is none, the client does the work."""
    command = Path(executable).stem.lower()
    shown = {"docker": "Docker", "podman": "Podman"}.get(command, command)
    done = _call(executable, "version", "--format", "{{json .}}", timeout=ANSWER_TIMEOUT)
    answer: Mapping[str, Any] = {}
    if done is not None:
        try:
            found = json.loads(done.stdout)
            answer = found if isinstance(found, dict) else {}
        except ValueError:
            pass
    server, client = answer.get("Server"), answer.get("Client")
    client = client if isinstance(client, dict) else {}
    # `docker` may be Podman under another name (the package podman-docker)
    podman = command == "podman" or "podman" in str(client.get("Name") or "").lower()
    about = server if isinstance(server, dict) else client if podman else {}
    if done is None or done.returncode != 0 or not about.get("Version"):
        said = "" if done is None else _last_line(done.stderr)
        start = "start Podman (podman machine start)" if podman else "start Docker"
        return EngineStatus(
            None,
            executable,
            f"{shown} is installed but does not answer{f' ({said})' if said else ''}: {start}",
        )
    system, _, architecture = str(about.get("OsArch") or "").partition("/")
    system = str(about.get("Os") or system).lower()
    architecture = str(about.get("Arch") or architecture).lower()
    if system and system != "linux":
        return EngineStatus(
            None,
            executable,
            f"{shown} runs {system} containers, and Linux containers are needed: switch it",
        )
    engine = Engine(
        executable,
        "podman" if podman else "docker",
        str(about["Version"]),
        ARCHITECTURES.get(architecture, architecture),
    )
    return EngineStatus(engine, executable)


def download(
    engine: Engine, image: ContainerImage, *, timeout: float
) -> subprocess.CompletedProcess[str] | None:
    """Download an image. Its digest is checked by the engine."""
    return engine.call("pull", "--quiet", image.reference, timeout=timeout)


@dataclass(frozen=True)
class Container:
    """A container to start: its name, and what it sees of this computer."""

    engine: Engine
    image: ContainerImage
    name: str
    folders: Mapping[Path, str] = field(default_factory=dict)
    """Folders of this computer and where they are in the container."""
    hosts: Mapping[str, str] = field(default_factory=dict)
    """Names and their addresses, besides those of the DNS."""

    grace: float = 30.0
    """Seconds that the program has to end when it is asked to."""
    wait: Callable[[float], None] = time.sleep

    def command(self, args: Sequence[str]) -> list[str]:
        """The arguments of the engine that start it with ``args`` as its program."""
        command = ["run", "--rm", "--pull", "never", "--name", self.name]
        for folder, place in self.folders.items():
            command += _bind(folder, place)
        for host, address in self.hosts.items():
            command += ["--add-host", f"{host}:{address}"]
        return [*command, self.image.reference, *args]

    def stop(self, ended: Callable[[], bool]) -> None:
        """End it: a signal, another one in the middle of the grace, for a program that takes the
        first as "finish what you do" and the second as "save and leave", then by force."""
        for _ in range(2):
            self.engine.signal(self.name)
            until = time.monotonic() + self.grace / 2
            while time.monotonic() < until:
                if ended():
                    return
                self.wait(0.1)
        self.engine.remove(self.name)


def _bind(folder: Path, place: str) -> list[str]:
    """``--volume``, because Docker Desktop does not find a folder by ``--mount`` when one above it
    was deleted and made again. Only ``--mount`` takes a path with a colon of its own."""
    if ":" not in str(folder)[len(folder.drive) :]:
        # with SELinux the folder needs a label
        return ["--volume", f"{folder}:{place}{':Z' if SELINUX.exists() else ''}"]
    line = io.StringIO()  # a comma in a path is quoted as in CSV
    csv.writer(line, lineterminator="").writerow(
        ("type=bind", f"source={folder}", f"target={place}")
    )
    return ["--mount", line.getvalue()]


def _call(executable: str, *args: str, timeout: float) -> subprocess.CompletedProcess[str] | None:
    hidden = {k: v for k, v in os.environ.items() if not k.upper().startswith(PASSWORD_ENV_PREFIX)}
    try:
        return subprocess.run(  # a list of arguments, no shell (NFR-SEC-05)
            [executable, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=hidden,
            check=False,
            # a console program of Windows opens a window of its own otherwise
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else ""


__all__ = [
    "ENGINE_ENV",
    "HOST_NAME",
    "HOST_NAMES",
    "NOWHERE",
    "Container",
    "ContainerImage",
    "Engine",
    "EngineStatus",
    "download",
    "find_engine",
]
