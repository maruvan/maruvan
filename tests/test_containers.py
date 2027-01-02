"""Docker and Podman, and tools that come as a container image (FR-TOOL-06, ADR-0068).

The tests use a fake engine (``container_fixture``), never the real one.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import maruvan_schemas
from container_fixture import DOCKER, FakeEngine
from maruvan_cli.app import app
from maruvan_core import containers
from maruvan_core.containers import ENGINE_ENV, Container, ContainerImage, find_engine
from maruvan_core.describe import describe
from maruvan_core.toolinstall import MARKER
from maruvan_core.tools import find_tool
from maruvan_strategies.external_tools import BROWSERTRIX

assert BROWSERTRIX.image is not None
IMAGE = BROWSERTRIX.image.reference
OLD = f"{BROWSERTRIX.image.repository}@sha256:{'0' * 64}"


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeEngine:
    fake = FakeEngine(tmp_path)
    monkeypatch.setenv(ENGINE_ENV, str(fake.path))
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))
    return fake


def cli(*args: str) -> Any:
    return CliRunner().invoke(app, list(args))


# --- the engine -----------------------------------------------------------------------------


def test_fr_tool_06_docker_and_podman_are_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENGINE_ENV)
    docker, podman = FakeEngine(tmp_path), FakeEngine(tmp_path, "podman")

    def found(*engines: FakeEngine) -> containers.EngineStatus:
        return find_engine(os.pathsep.join(str(one.bin) for one in engines))

    assert found().engine is None and "neither Docker nor Podman" in found().message
    both = found(podman, docker).engine
    assert both is not None and both.software() == {"name": "docker", "version": "29.8.2"}
    # Podman on Linux has no server part, and names its architecture in one word with the system
    alone = found(podman).engine
    assert alone is not None and (alone.name, alone.version) == ("podman", "5.7.1")
    assert alone.architecture == "amd64"
    # one that does not run is passed over for one that does
    docker.say(silent=True)
    second = found(docker, podman).engine
    assert second is not None and second.name == "podman"
    status = found(docker)
    assert status.engine is None and status.executable == str(docker.path)
    assert "does not answer" in status.message and "start Docker" in status.message
    assert "Cannot connect to the Docker daemon" in status.message


def test_fr_tool_06_podman_under_the_name_of_docker(tmp_path: Path) -> None:
    version = {"Client": {"Name": "podman", "Version": "4.9.3", "OsArch": "linux/arm64"}}
    fake = FakeEngine(tmp_path, version=version)
    found = containers._ask(str(fake.path))
    assert found.engine is not None and found.engine.name == "podman"


def test_fr_tool_06_windows_containers_are_no_use(engine: FakeEngine) -> None:
    engine.say(version={**DOCKER, "Server": {"Version": "29", "Os": "windows", "Arch": "amd64"}})
    status = find_engine()
    assert status.engine is None and "windows containers" in status.message


def test_fr_tool_06_states_of_a_tool_in_a_container(
    tmp_path: Path, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = find_tool(BROWSERTRIX)
    assert missing.state == "missing" and not missing.usable
    assert "maruvan tools install browsertrix-crawler (~1 GB" in missing.message
    engine.has(IMAGE)
    status = find_tool(BROWSERTRIX)
    assert status.usable and status.source == "container" and status.version == BROWSERTRIX.pinned
    assert status.tool().software() == {
        "name": "browsertrix-crawler",
        "version": BROWSERTRIX.pinned,
        "image": IMAGE,
    }
    engine.say(silent=True)
    assert find_tool(BROWSERTRIX).state == "broken"
    engine.say(silent=False, version={"Server": {"Version": "1", "Os": "linux", "Arch": "s390x"}})
    assert find_tool(BROWSERTRIX).state == "unsupported"
    monkeypatch.setenv(ENGINE_ENV, "no-such-engine")
    absent = find_tool(BROWSERTRIX)
    assert absent.state == "missing" and ENGINE_ENV in absent.message


def test_fr_tool_06_describe_and_status(engine: FakeEngine) -> None:
    def told() -> dict[str, Any]:
        document = describe()
        Draft202012Validator(maruvan_schemas.load("describe")).validate(document)
        return next(one for one in document["tools"] if one["name"] == "browsertrix-crawler")

    assert told()["installable"] is True and told()["state"] == "missing"
    engine.has(IMAGE)
    tool = told()
    assert tool["image"] == IMAGE and tool["source"] == "container"
    assert tool["engine"] == {"name": "docker", "version": "29.8.2"}
    result = cli("tools", "status", "browsertrix-crawler", "--json")
    assert result.exit_code == 0, result.output


def test_a_password_never_goes_to_the_engine(
    engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, str]] = []
    monkeypatch.setenv("MARUVAN_CRED_WORK", "s3cr3t")
    real = containers.subprocess.run

    def run(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["env"])
        return real(*args, **kwargs)

    monkeypatch.setattr(containers.subprocess, "run", run)
    assert find_engine().engine is not None
    assert seen and all("MARUVAN_CRED_WORK" not in env for env in seen)


# --- a container ----------------------------------------------------------------------------


def started(engine: FakeEngine, folder: Path, **kwargs: Any) -> Container:
    found = find_engine().engine
    assert found is not None and BROWSERTRIX.image is not None
    return Container(found, BROWSERTRIX.image, "maruvan-x", {folder: "/crawls"}, **kwargs)


def test_the_arguments_of_a_container(
    tmp_path: Path, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(containers, "SELINUX", tmp_path / "no-selinux")
    folder = tmp_path / "a, b"
    command = started(engine, folder, hosts={"site.example": "192.0.2.1"}).command(["crawl"])
    assert command[:6] == ["run", "--rm", "--pull", "never", "--name", "maruvan-x"]
    assert command[-2:] == [IMAGE, "crawl"]
    assert "--add-host" in command and "site.example:192.0.2.1" in command
    # not --mount: Docker Desktop does not find a folder by it that was deleted and made again
    assert command[command.index("--volume") + 1] == f"{folder}:/crawls"
    assert not {"-p", "--publish", "--privileged", "--network"} & set(command)
    (tmp_path / "enforce").write_text("1")
    monkeypatch.setattr(containers, "SELINUX", tmp_path / "enforce")
    assert f"{folder}:/crawls:Z" in started(engine, folder).command(["crawl"])


@pytest.mark.skipif(sys.platform == "win32", reason="no colon in a path of Windows")
def test_a_folder_with_a_colon_in_its_name(tmp_path: Path, engine: FakeEngine) -> None:
    folder = tmp_path / "10:30, notes"  # --volume would end the path at the colon
    command = started(engine, folder).command(["crawl"])
    assert f'type=bind,"source={folder}",target=/crawls' in command


def test_a_container_is_asked_twice_and_then_removed(tmp_path: Path, engine: FakeEngine) -> None:
    container = started(engine, tmp_path, grace=0.2)
    container.stop(lambda: False)
    assert (engine.home / "signals").read_text().split() == ["TERM", "TERM"]
    assert (engine.home / "removed").read_text().split() == ["maruvan-x"]
    container.stop(lambda: True)
    assert len((engine.home / "signals").read_text().split()) == 3
    assert (engine.home / "removed").read_text().split() == ["maruvan-x"]


# --- maruvan tools install ------------------------------------------------------------------


def test_fr_tool_03_an_image_is_downloaded_only_after_a_yes(
    tmp_path: Path, engine: FakeEngine
) -> None:
    refused = cli("tools", "install", "browsertrix-crawler")
    assert refused.exit_code == 2
    assert IMAGE in refused.output and "~1 GB" in refused.output
    assert "AGPL-3.0-or-later" in refused.output
    assert not [call for call in engine.calls if call[0] == "pull"]
    done = cli("tools", "install", "browsertrix-crawler", "--yes", "--json")
    assert done.exit_code == 0, done.output
    assert engine.images == [IMAGE]
    assert ["pull", "--quiet", IMAGE] in engine.calls
    marker = tmp_path / "tools" / "browsertrix-crawler" / str(BROWSERTRIX.pinned) / MARKER
    assert json.loads(marker.read_text())["image"] == IMAGE
    again = cli("tools", "install", "browsertrix-crawler", "--yes")
    assert again.exit_code == 0
    assert len([call for call in engine.calls if call[0] == "pull"]) == 1


def test_fr_tool_03_an_update_removes_the_image_that_maruvan_downloaded(
    tmp_path: Path, engine: FakeEngine
) -> None:
    others = "docker.io/library/postgres@sha256:1"
    engine.has(OLD, others)
    old = tmp_path / "tools" / "browsertrix-crawler" / "1.0.0"
    old.mkdir(parents=True)
    (old / MARKER).write_text(json.dumps({"image": OLD, "version": "1.0.0"}))
    done = cli("tools", "update", "browsertrix-crawler", "--yes")
    assert done.exit_code == 0, done.output
    assert engine.images == [others, IMAGE]
    assert not old.exists()


def test_an_image_without_an_engine(engine: FakeEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    engine.say(offline=True)
    failed = cli("tools", "install", "browsertrix-crawler", "--yes")
    assert failed.exit_code == 1 and "registry-1.docker.io" in failed.output
    monkeypatch.setenv(ENGINE_ENV, "no-such-engine")
    assert cli("tools", "install", "browsertrix-crawler", "--yes").exit_code == 4


def test_every_image_is_fixed_by_its_digest() -> None:
    assert BROWSERTRIX.image is not None and BROWSERTRIX.copyleft
    name, _, digest = BROWSERTRIX.image.reference.partition("@sha256:")
    assert name.startswith("docker.io/") and len(digest) == 64
    assert replace(BROWSERTRIX, image=None).installable is False
    assert ContainerImage("a/b", "sha256:1").reference == "a/b@sha256:1"
