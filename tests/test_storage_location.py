"""The root folder of the storage: chosen, moved with its data, away with its disk (FR-STO-14)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, ClassVar

import anyio
import pytest
from click.testing import Result
from mcp.client import Client
from pydantic import BaseModel
from typer.testing import CliRunner

import maruvan_cli.app as cli_app
from http_server import Handler, serve
from maruvan_cli.mcp.server import ServerConfig, build_server
from maruvan_cli.worker import Worker
from maruvan_core import relocate, runner, storage
from maruvan_core.catalog import Catalog, JobRecorder, get_job, list_jobs
from maruvan_core.diskspace import DiskSpace
from maruvan_core.errors import ConflictError, MaruvanError, StorageUnavailable, UsageError
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.export import export_bagit
from maruvan_core.location import (
    MARKER,
    MOVING,
    StorageWatch,
    is_storage,
    storage_problem,
    use_storage,
)
from maruvan_core.package import PackageWriter, delete_tree
from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput
from maruvan_core.relocate import PART, move_storage, plan_move
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.settings import set_storage_setting, settings_path, storage_setting
from maruvan_core.storage import Storage, default_storage_root
from maruvan_core.verify import verify_capture

needs_permissions = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture(autouse=True)
def builtin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The storage of a user who chose none, in the folder of the test."""
    monkeypatch.delenv("MARUVAN_STORAGE", raising=False)
    monkeypatch.setattr(storage.platformdirs, "user_data_path", lambda *a, **k: tmp_path / "data")
    return tmp_path / "data" / "storage"


def write_project(folder: Path, url: str, name: str = "report") -> Path:
    path = folder / f"{name}.yaml"
    path.write_text(
        f'maruvan: "1.0"\nkind: project\nname: {name}\ntitle: Annual report\n'
        "description: A file on the site.\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\nstrategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return path


def cli(*args: str, stdin: str | None = None) -> Result:
    return CliRunner().invoke(cli_app.app, list(args), input=stdin)


def document(*args: str, code: int = 0) -> Any:
    result = cli(*args, "--json")
    assert result.exit_code == code, result.output
    return json.loads(result.stdout)


def plug_in(root: Path, away: Path) -> None:
    """The disk is back. The process of the run would have ended by now, and its lock would
    be stale; here it is the process of the tests."""
    if root.exists():  # folders that the run made before it noticed; a mounted disk hides them
        shutil.rmtree(root)
    away.rename(root)
    for lock in root.glob("collections/*/projects/*/.lock"):
        lock.unlink()


def capture(root: Path, project: Path) -> Path:
    result = run_project(RunRequest(path=project, storage_root=root))
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    return result.capture_dir


# --- the setting ----------------------------------------------------------------------------


def test_fr_sto_14_the_flag_the_variable_and_the_setting(
    tmp_path: Path, builtin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert default_storage_root() == builtin
    shown = document("storage", "show")
    assert (shown["storage"], shown["source"]) == (str(builtin), "default")
    assert shown["available"] and not shown["exists"]  # the first capture makes it

    chosen = document("storage", "use", str(tmp_path / "disk" / "archive"))
    assert chosen["created"] and chosen["previous"] == str(builtin)
    assert (tmp_path / "disk" / "archive" / MARKER).is_file()
    assert default_storage_root() == tmp_path / "disk" / "archive"
    assert document("storage", "show")["source"] == "setting"

    monkeypatch.setenv("MARUVAN_STORAGE", str(tmp_path / "env"))
    assert default_storage_root() == tmp_path / "env"
    shown = document("storage", "show")
    assert (shown["storage"], shown["source"]) == (str(tmp_path / "env"), "environment")
    shown = document("storage", "show", "--storage", str(tmp_path / "flag"))
    assert (shown["storage"], shown["source"]) == (str(tmp_path / "flag"), "option")
    warned = cli("storage", "use", str(tmp_path / "third"))
    assert warned.exit_code == 0 and "MARUVAN_STORAGE is" in warned.stderr
    monkeypatch.delenv("MARUVAN_STORAGE")

    # back to the built-in folder: no setting is needed for it
    assert document("storage", "use", str(builtin))["created"]
    assert storage_setting() is None and default_storage_root() == builtin


def test_fr_sto_14_the_settings_file_keeps_the_rest(tmp_path: Path) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True)
    path.write_text("# my settings\nstorage: /old  # the old disk\n# the end", encoding="utf-8")
    strange = tmp_path / 'a "b" \\1: #c'
    set_storage_setting(strange)
    assert storage_setting() == strange
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# my settings\nstorage: ") and text.endswith("\n# the end")
    set_storage_setting(None)
    assert path.read_text(encoding="utf-8") == "# my settings\n# the end"
    set_storage_setting(tmp_path)
    assert storage_setting() == tmp_path


@pytest.mark.skipif(sys.platform == "win32", reason="links need a privilege on Windows")
def test_a_linked_settings_file_stays_a_link(tmp_path: Path) -> None:
    dotfiles = tmp_path / "dotfiles.yaml"
    dotfiles.write_text("", encoding="utf-8")
    settings_path().parent.mkdir(parents=True)
    settings_path().symlink_to(dotfiles)
    set_storage_setting(tmp_path / "s")
    assert settings_path().is_symlink() and storage_setting() == tmp_path / "s"
    assert "storage:" in dotfiles.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("storge: /disk\n", "unknown settings: storge"),
        ("storage: archive\n", "must be an absolute path"),
        ("storage: [a, b]\n", "must be an absolute path"),
        ("storage: [a\n", "not valid YAML"),
        ("just text\n", "must have settings"),
    ],
)
def test_fr_sto_14_a_wrong_settings_file_stops_the_command(
    tmp_path: Path, base_url: str, builtin: Path, text: str, message: str
) -> None:
    settings_path().parent.mkdir(parents=True)
    settings_path().write_text(text, encoding="utf-8")
    project = write_project(tmp_path, f"{base_url}/file.bin")
    for args in (["run", str(project)], ["storage", "show"], ["captures", "list", "report"]):
        assert message in document(*args, code=ExitCode.USAGE)["message"]
    assert not builtin.exists()  # nothing went to the built-in folder
    if "absolute" not in message:
        with pytest.raises(UsageError):
            set_storage_setting(tmp_path / "s")
    assert settings_path().read_text(encoding="utf-8") == text
    # a storage named on the command line does not need the file
    assert cli("run", str(project), "--storage", str(tmp_path / "s")).exit_code == 0


def test_fr_sto_14_use_takes_a_storage_or_an_empty_folder(tmp_path: Path, base_url: str) -> None:
    documents = tmp_path / "documents"
    documents.mkdir()
    (documents / "letter.txt").write_text("Dear", encoding="utf-8")
    refused = document("storage", "use", str(documents), code=ExitCode.CONFLICT)
    assert "is not a Maruvan storage" in refused["message"]
    assert document("storage", "use", str(documents / "letter.txt"), code=ExitCode.USAGE)
    assert storage_setting() is None and os.listdir(documents) == ["letter.txt"]

    disk = tmp_path / "disk"  # the root of a disk has files of the system
    (disk / ".Trashes").mkdir(parents=True)
    (disk / "lost+found").mkdir()
    assert document("storage", "use", str(disk))["created"]

    old = tmp_path / "old"  # a storage of a version that did not mark it
    capture(old, write_project(tmp_path, f"{base_url}/file.bin"))
    assert not (old / MARKER).exists()
    assert not document("storage", "use", str(old))["created"]
    assert document("captures", "list", "report")


@needs_permissions
def test_fr_sto_14_a_folder_that_cannot_be_made(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root writes everywhere")
    closed = tmp_path / "volumes"
    closed.mkdir()
    closed.chmod(0o500)
    try:
        refused = document("storage", "use", str(closed / "disk"), code=ExitCode.UNAVAILABLE)
        assert "is its disk connected?" in refused["message"]
        project = write_project(tmp_path, "http://127.0.0.1:1/file.bin")
        run = document(
            "run", str(project), "--storage", str(closed / "disk"), code=ExitCode.UNAVAILABLE
        )
        assert "cannot write to the storage" in run["message"]
    finally:
        closed.chmod(0o700)


# --- the first run --------------------------------------------------------------------------


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_app, "can_ask", lambda: True)


def test_fr_sto_14_the_first_capture_asks_where(
    tmp_path: Path, base_url: str, builtin: Path, terminal: None
) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin")
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents" / "letter.txt").write_text("Dear", encoding="utf-8")
    answers = f"{tmp_path / 'documents'}\n{tmp_path / 'archive'}\n"
    result = cli("run", str(project), stdin=answers)
    assert result.exit_code == 0, result.output
    assert str(builtin) in result.stderr  # offered as the usual place
    assert "is not a Maruvan storage" in result.stderr  # and asked again
    assert storage_setting() == tmp_path / "archive"
    assert (tmp_path / "archive" / "collections").is_dir() and not builtin.exists()

    again = cli("run", str(project))
    assert again.exit_code == 0 and "Storage folder" not in again.stderr


def test_fr_sto_14_enter_keeps_the_usual_folder(
    tmp_path: Path, base_url: str, builtin: Path, terminal: None
) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin")
    assert cli("project", "import", str(project), stdin="\n").exit_code == 0
    assert is_storage(builtin) and storage_setting() is None
    again = cli("run", "report")
    assert again.exit_code == 0 and "Storage folder" not in again.stderr


@pytest.mark.parametrize("args", [["--json"], ["--yes"], ["--dry-run"], ["--storage", "s"]])
def test_fr_cli_02_nothing_asks_where_it_should_not(
    tmp_path: Path, base_url: str, terminal: None, args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    project = write_project(tmp_path, f"{base_url}/file.bin")
    result = cli("run", str(project), *args)
    assert result.exit_code == 0 and "Storage folder" not in result.output


# --- the disk is not there ------------------------------------------------------------------


@pytest.mark.parametrize("mount_point_stays", [False, True])
def test_fr_sto_14_a_missing_disk_is_not_an_empty_storage(
    tmp_path: Path, base_url: str, mount_point_stays: bool
) -> None:
    disk = tmp_path / "disk"
    use_storage(disk)
    project = write_project(tmp_path, f"{base_url}/file.bin")
    assert document("run", str(project))["exit_code"] == 0
    disk.rename(tmp_path / "unplugged")
    if mount_point_stays:  # as /mnt/disk after umount
        disk.mkdir()

    for args in (
        ["run", str(project)],
        ["run", str(project), "--queue"],
        ["run", str(project), "--dry-run"],
        ["run", "report"],
        ["captures", "list", "report"],
        ["project", "export", "report"],
        ["search", "report"],
        ["jobs", "list"],
        ["worker", "--exit-when-idle"],
        ["storage", "show"],
        ["storage", "move", str(tmp_path / "new")],
    ):
        refused = document(*args, code=ExitCode.UNAVAILABLE)
        assert "connect its disk" in refused["message"], args
    assert list(disk.iterdir()) == [] if mount_point_stays else not disk.exists()
    # what does not need the storage works
    output = ["--no-register", "--output", str(tmp_path / "out")]
    assert document("run", str(project), *output)["exit_code"] == 0

    if mount_point_stays:
        disk.rmdir()
    (tmp_path / "unplugged").rename(disk)
    assert len(document("captures", "list", "report")) == 1


class NoOptions(BaseModel):
    pass


class Stubborn:
    """Goes on after every error, as a crawl does after an error of one page."""

    id: ClassVar[str] = "test.stubborn"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {"en": "Stubborn"}
    description: ClassVar[dict[str, str]] = {"en": "Stubborn"}
    resource_types: ClassVar[frozenset[str]] = frozenset({"file"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    Options: ClassVar[type[BaseModel]] = NoOptions
    resumed: ClassVar[list[bool]] = []
    unplug: ClassVar[Callable[[], object] | None] = None

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        return Assessment(applicable=True, score=0.5)

    async def estimate(self, ctx: Any, candidate: Any, options: Any) -> dict[str, Any]:
        return {}

    async def run(self, ctx: Any, candidate: Any, options: Any) -> RunOutput:
        Stubborn.resumed.append(ctx.resume)
        unplug = Stubborn.unplug
        if unplug is not None:
            unplug()
            while True:
                try:
                    ctx.package.root.joinpath("state").write_text("x", encoding="utf-8")
                    ctx.events.emit("log", level="info", message="a page")
                    await asyncio.sleep(0.01)
                except Exception:
                    await asyncio.sleep(0.01)
        ctx.package.path("raw/file.txt").write_text("saved", encoding="utf-8")
        return RunOutput()


def test_fr_sto_14_a_run_stops_when_its_disk_goes_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "STORAGE_CHECK", 0.05)
    root, away = tmp_path / "disk", tmp_path / "unplugged"
    monkeypatch.setattr(Stubborn, "resumed", [])
    monkeypatch.setattr(Stubborn, "unplug", lambda: root.rename(away))
    project = write_project(tmp_path, "http://127.0.0.1:1/file")
    project.write_text(
        project.read_text(encoding="utf-8").replace("file.http", Stubborn.id), encoding="utf-8"
    )
    events: list[dict[str, Any]] = []
    # not the storage of the setting: it was there when the run started, that is enough
    request = RunRequest(
        path=project,
        storage_root=root,
        strategies={Stubborn.id: Stubborn},
        events=Emitter(events.append),
    )
    result = run_project(request)
    assert result.exit_code == ExitCode.UNAVAILABLE, result.message
    assert "connect its disk" in (result.message or "")
    assert not root.exists()  # and no new storage grew in its place
    assert events[-1]["event"] == "finished" and events[-1]["exit_code"] == ExitCode.UNAVAILABLE

    plug_in(root, away)
    [partial] = root.glob("collections/*/projects/*/captures/*.partial")
    with Catalog.open(root) as catalog:
        [job] = list_jobs(catalog)
    assert job["state"] == "running"  # nobody could write its end; its lease runs out
    monkeypatch.setattr(Stubborn, "unplug", None)
    again = run_project(request)
    assert again.exit_code == 0, again.message
    assert again.capture_dir and again.capture_dir.name == partial.name.removesuffix(".partial")
    assert Stubborn.resumed == [False, True]


def test_fr_sto_14_a_crawl_goes_on_after_the_disk_is_back(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "STORAGE_CHECK", 0.02)  # sooner than the next page
    root, away = tmp_path / "disk", tmp_path / "unplugged"
    project = tmp_path / "site.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: site\ntitle: Site\ndescription: A site.\n'
        f"target:\n  url: {base_url}/site/\n"
        "network:\n  per_host_rps: 12\n  per_host_connections: 1\n"
        "strategy:\n  id: web.site.http\n  options:\n    max_query_variants: 2\n",
        encoding="utf-8",
    )
    pages = 0

    def unplug(event: dict[str, Any]) -> None:
        nonlocal pages
        pages += event["event"] == "progress" and event.get("phase") == "crawl"
        if pages == 4 and root.exists():
            root.rename(away)

    request = RunRequest(path=project, storage_root=root, http_backoff=0)
    stopped = run_project(RunRequest(**{**request.__dict__, "events": Emitter(unplug)}))
    assert stopped.exit_code == ExitCode.UNAVAILABLE, stopped.message
    plug_in(root, away)
    done = run_project(request)
    assert done.exit_code == 0, done.message
    assert done.manifest is not None and done.manifest["status"] == "complete", done.manifest
    assert done.capture_dir is not None and verify_capture(done.capture_dir).valid


def test_fr_sto_14_the_worker_waits_for_the_disk(tmp_path: Path, base_url: str) -> None:
    root, away = tmp_path / "disk", tmp_path / "unplugged"
    project = write_project(
        tmp_path, f"{base_url}/crw/retry/slow"
    )  # slow at the first request only
    Handler.hits.pop("/crw/retry/slow", None)  # another test may have asked for it
    job_id = document("run", str(project), "--queue", "--storage", str(root))["job_id"]
    reports: list[tuple[str, dict[str, Any]]] = []
    worker = Worker(root, workers=1, report=lambda kind, item: reports.append((kind, item)))

    def until(ready: Callable[[], object]) -> None:
        deadline = time.monotonic() + 40
        while not ready():
            assert time.monotonic() < deadline, reports
            time.sleep(0.05)

    def kinds() -> list[str]:
        return [kind for kind, _ in reports]

    failure: list[BaseException] = []

    def user() -> None:
        try:
            until(lambda: list(root.glob("collections/*/projects/*/captures/*.partial")))
            root.rename(away)
            until(lambda: worker.away is not None)
            until(lambda: all(run.process.poll() is not None for run in worker.runs.values()))
            plug_in(root, away)
            until(lambda: "resumed" in kinds())
            until(lambda: any(k == "finished" and i["exit_code"] == 0 for k, i in reports))
        except BaseException as exc:
            failure.append(exc)
        finally:
            worker.stop()

    thread = threading.Thread(target=user)
    thread.start()
    with Catalog.open(root) as catalog:
        worker.run(catalog)
    thread.join()
    assert not failure, failure
    with Catalog.open(root) as catalog:
        job = get_job(catalog, job_id)
    assert job["state"] == "completed", job
    assert job["attempts"] == 1  # the stop because of the disk is not an attempt
    assert "the jobs wait until it is back" in reports[1][1]["message"]
    back = next(item for kind, item in reports if kind == "finished")
    assert back["state"] == "queued" and "storage was away" in back["message"]


def test_fr_sto_14_folders_made_again_are_not_the_storage(tmp_path: Path, base_url: str) -> None:
    root, away = tmp_path / "disk", tmp_path / "unplugged"
    package = capture(root, write_project(tmp_path, f"{base_url}/file.bin"))
    watch = StorageWatch(root)
    assert watch.problem() is None
    root.rename(away)
    package.mkdir(parents=True)  # a run that did not notice yet
    assert isinstance(watch.problem(), StorageUnavailable)
    writer = PackageWriter(tmp_path / "package")
    writer.root.rename(tmp_path / "gone")
    with pytest.raises(FileNotFoundError):
        writer.path("raw/file.bin")
    assert not writer.root.exists()


def test_fr_sto_14_a_worker_that_should_end_does_not_wait(tmp_path: Path, base_url: str) -> None:
    root = tmp_path / "disk"
    capture(root, write_project(tmp_path, f"{base_url}/file.bin"))
    worker = Worker(root, workers=1, exit_when_idle=True)
    with Catalog.open(root) as catalog:
        root.rename(tmp_path / "unplugged")
        with pytest.raises(StorageUnavailable, match="connect its disk"):
            worker.run(catalog)


def test_fr_sto_14_the_mcp_tools_say_the_disk_is_away(tmp_path: Path, base_url: str) -> None:
    root, away = tmp_path / "disk", tmp_path / "unplugged"
    capture(root, write_project(tmp_path, f"{base_url}/file.bin"))

    async def scenario() -> None:
        async with Client(build_server(ServerConfig(storage_root=root))) as client:

            async def call(tool: str, **arguments: Any) -> dict[str, Any]:
                result = await client.call_tool(tool, arguments)
                assert result.structured_content is not None
                return result.structured_content

            assert len((await call("list_jobs"))["items"]) == 1
            root.rename(away)
            for tool, arguments in (
                ("list_projects", {}),
                ("list_jobs", {}),
                ("search", {"query": "report"}),
                ("create_project", {"url": f"{base_url}/file.bin", "name": "other"}),
            ):
                answer = await call(tool, **arguments)
                assert answer["exit_code"] == ExitCode.UNAVAILABLE, answer
                assert "connect its disk" in answer["message"]
            assert (await call("describe"))["exit_code"] == 0
            assert not root.exists()
            away.rename(root)
            assert len((await call("list_jobs"))["items"]) == 1
            assert (await call("list_projects"))["total"] == 1

    anyio.run(scenario)


# --- moving ---------------------------------------------------------------------------------


@pytest.fixture
def other_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """The target cannot be reached by a rename, as on another disk."""
    monkeypatch.setattr(relocate, "_rename", lambda source, target: False)


def test_fr_sto_14_move_on_one_disk(tmp_path: Path, base_url: str) -> None:
    old, new = tmp_path / "old", tmp_path / "disk" / "new"
    use_storage(old)
    project = write_project(tmp_path, f"{base_url}/file.bin")
    saved = document("run", str(project))
    queued = document("run", "report", "--queue")["job_id"]  # its target is the stored copy
    direct = saved["job_id"]

    refused = document("storage", "move", str(new), code=ExitCode.USAGE)
    assert refused["plan"]["same_disk"] and "--yes" in refused["message"]
    assert old.is_dir() and not new.exists()

    moved = document("storage", "move", str(new), "--yes")
    assert (moved["copied"], moved["leftover"]) == (False, None)
    assert not old.exists() and not (new / MOVING).exists() and (new / MARKER).is_file()
    assert storage_setting() == new
    [item] = document("captures", "list", "report")
    assert Path(item["path"]).is_relative_to(new.resolve()) or str(new) in item["path"]
    assert cli("search", "report").exit_code == 0
    with Catalog.open(new) as catalog:
        target = get_job(catalog, queued)["options"]["target"]
        assert get_job(catalog, direct)["state"] == "completed"
    assert Path(target).is_file() and Path(target).is_relative_to(new.resolve())
    worked = document("worker", "--exit-when-idle")
    assert [job["exit_code"] for job in worked["jobs"]] == [0]


def test_fr_sto_14_move_to_another_disk(tmp_path: Path, base_url: str, other_disk: None) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    use_storage(old)
    package = capture(old, write_project(tmp_path, f"{base_url}/file.bin"))
    (old / ".Trashes").mkdir()  # the old one was the root of a disk
    (new / "lost+found").mkdir(parents=True)  # and so is the new one
    modes = {p.name: p.stat().st_mode for p in package.iterdir() if p.is_file()}
    times = {p.name: p.stat().st_mtime for p in package.iterdir() if p.is_file()}

    moved = document("storage", "move", str(new), "--yes")
    assert moved["copied"] and moved["leftover"] is None
    assert os.listdir(old) == [".Trashes"]  # not of the storage: neither copied nor deleted
    assert (new / "lost+found").is_dir() and not (new / ".Trashes").exists()
    assert not (new / MOVING).exists() and not list(new.rglob(f"*{PART}"))
    assert storage_setting() == new
    there = new / package.relative_to(old.resolve())
    report = verify_capture(there)
    assert report.valid, report.problems
    assert {p.name: p.stat().st_mode for p in there.iterdir() if p.is_file()} == modes
    assert {p.name: p.stat().st_mtime for p in there.iterdir() if p.is_file()} == times
    assert len(document("jobs", "list")["jobs"]) == 1


def test_fr_sto_14_keep_old_copies(tmp_path: Path, base_url: str) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    capture(old, write_project(tmp_path, f"{base_url}/file.bin"))
    moved = document("storage", "move", str(new), "--keep-old", "--yes", "--storage", str(old))
    assert moved["kept"] and moved["copied"]
    assert moved["config"] is None and storage_setting() is None  # another one is in use
    for root in (old, new):
        assert storage_problem(root) is None and not (root / MOVING).exists()
        assert len(document("captures", "list", "report", "--storage", str(root))) == 1


def test_fr_sto_14_an_interrupted_move_goes_on(
    tmp_path: Path, base_url: str, other_disk: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    use_storage(old)
    capture(old, write_project(tmp_path, f"{base_url}/file.bin"))
    Catalog.open(old).close()  # the backup of the day
    before = {p.relative_to(old): p.read_bytes() for p in old.rglob("*") if p.is_file()}
    copy = relocate._copy_file
    copied: list[str] = []

    def full(source: Path, target: Path, *shared: Any) -> int:
        if len(copied) == 6:
            raise OSError(28, "No space left on device")
        copied.append(source.name)
        return copy(source, target, *shared)

    monkeypatch.setattr(relocate, "_copy_file", full)
    refused = document("storage", "move", str(new), "--yes", code=ExitCode.ERROR)
    assert "No space left on device" in refused["message"]
    assert "unchanged and still in use" in refused["message"]
    assert {p.relative_to(old): p.read_bytes() for p in old.rglob("*") if p.is_file()} == before
    assert storage_setting() == old and storage_problem(old) is None
    # nobody takes the half for a storage
    assert isinstance(storage_problem(new), ConflictError)
    assert (
        "unfinished copy" in document("storage", "use", str(new), code=ExitCode.CONFLICT)["message"]
    )
    # meanwhile a file went away, and one was cut
    (new / "collections" / "gone.txt").write_text("deleted since", encoding="utf-8")
    (new / f"x{PART}").write_text("half", encoding="utf-8")

    monkeypatch.setattr(relocate, "_copy_file", copy)
    opened: list[str] = []
    checked = relocate.sha256_file
    monkeypatch.setattr(relocate, "sha256_file", lambda p: opened.append(p.name) or checked(p))
    plan = plan_move(old, new)
    assert plan.continues
    move_storage(plan)
    assert len(opened) <= plan.files - 5  # what was copied is not copied again
    assert not old.exists() and storage_setting() == new
    after = {p.relative_to(new): p.read_bytes() for p in new.rglob("*") if p.is_file()}
    assert {k: v for k, v in after.items() if k.name != "maruvan.db"} == {
        k: v for k, v in before.items() if k.name != "maruvan.db"
    }


def test_fr_sto_14_a_bad_copy_is_noticed(
    tmp_path: Path, base_url: str, other_disk: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = tmp_path / "old"
    use_storage(old)
    capture(old, write_project(tmp_path, f"{base_url}/file.bin"))
    monkeypatch.setattr(relocate, "sha256_file", lambda path: "0" * 64)
    with pytest.raises(MaruvanError, match="the copy differs from the file"):
        move_storage(plan_move(old, tmp_path / "new"))
    assert storage_setting() == old and document("captures", "list", "report")


def test_fr_sto_14_a_move_waits_for_the_jobs(tmp_path: Path, base_url: str) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    package = capture(old, write_project(tmp_path, f"{base_url}/file.bin"))
    move = ["storage", "move", str(new), "--yes", "--storage", str(old)]
    with Catalog.open(old) as catalog:
        job = JobRecorder.start(catalog, project_id="prj_x", project_name="x", collection="default")
        refused = document(*move, code=ExitCode.CONFLICT)
        assert job.job_id in refused["message"]
        job.finish("completed", exit_code=0)
    with Storage.lock(package.parent.parent):  # a run that is not in the catalog
        assert "a run works in" in document(*move, code=ExitCode.CONFLICT)["message"]
    assert not new.exists() and storage_problem(old) is None
    assert document(*move)["exit_code"] == 0


def test_fr_sto_14_nothing_works_in_a_storage_that_moves(tmp_path: Path, base_url: str) -> None:
    root = tmp_path / "storage"
    project = write_project(tmp_path, f"{base_url}/file.bin")
    capture(root, project)
    record = {"role": "source", "to": "/new", "pid": os.getpid(), "host": socket.gethostname()}
    (root / MOVING).write_text(json.dumps(record), encoding="utf-8")
    for args in (["run", str(project)], ["captures", "list", "report"], ["jobs", "list"]):
        refused = document(*args, "--storage", str(root), code=ExitCode.CONFLICT)
        assert "is being moved to /new" in refused["message"]
    if sys.platform != "win32":  # the state of a process is not known there
        ended = subprocess.Popen([sys.executable, "-c", ""])
        ended.wait()
        (root / MOVING).write_text(json.dumps({**record, "pid": ended.pid}), encoding="utf-8")
        assert document("run", str(project), "--storage", str(root))["exit_code"] == 0


def test_fr_sto_14_where_a_storage_cannot_move(
    tmp_path: Path, base_url: str, other_disk: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = tmp_path / "old"
    capture(old, write_project(tmp_path, f"{base_url}/file.bin"))
    full = tmp_path / "full"
    full.mkdir()
    (full / "letter.txt").write_text("Dear", encoding="utf-8")

    def refused(target: Path, code: ExitCode, source: Path = old) -> str:
        args = ["storage", "move", str(target), "--yes", "--storage", str(source)]
        return str(document(*args, code=code)["message"])

    assert "is not empty" in refused(full, ExitCode.CONFLICT)
    assert "inside the other" in refused(old / "new", ExitCode.USAGE)
    assert "inside the other" in refused(old, ExitCode.USAGE)
    assert "no storage at" in refused(tmp_path / "x", ExitCode.USAGE, tmp_path / "nowhere")
    monkeypatch.setattr(relocate, "disk_space", lambda path: DiskSpace(tmp_path, 10, 100))
    assert "free some space" in refused(tmp_path / "new", ExitCode.ERROR)
    assert not (tmp_path / "new").exists() and storage_problem(old) is None


def test_fr_sto_14_move_asks_in_a_terminal(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    use_storage(old)
    capture(old, write_project(tmp_path, f"{base_url}/file.bin"))
    monkeypatch.setattr(cli_app, "_interactive", lambda: True)
    no = cli("storage", "move", str(new), stdin="n\n")
    assert no.exit_code == ExitCode.USAGE and old.is_dir()
    assert str(old) in no.stderr and "the folder is renamed" in no.stderr
    yes = cli("storage", "move", str(new), stdin="y\n")
    assert yes.exit_code == 0 and f"storage: {new}" in yes.stdout
    shutil.rmtree(new)


# --- a disk without file attributes, such as ExFAT, on macOS -------------------------------

APPLE_DOUBLE = b"\x00\x05\x16\x07\x00\x02\x00\x00" + b"\x00" * 56


def add_companions(root: Path) -> None:
    for path in [p for p in root.rglob("*") if not p.name.startswith("._")]:
        path.with_name(f"._{path.name}").write_bytes(APPLE_DOUBLE)


def test_fr_sto_14_files_that_macos_adds_are_not_in_a_package(tmp_path: Path) -> None:
    def seal(name: str, *, companions: bool) -> list[str]:
        writer = PackageWriter(tmp_path / name)
        writer.write_resume_state({})
        writer.path("raw/a.bin").write_bytes(b"a")
        writer.path("raw/b.bin").write_bytes(b"b")
        writer.path("raw/._a.bin").write_bytes(APPLE_DOUBLE)
        writer.path("raw/._b.bin").write_bytes(APPLE_DOUBLE)
        writer.register("raw/._b.bin", "raw")  # downloaded, such as from a cloud folder
        writer.path("raw/._alone.bin").write_bytes(APPLE_DOUBLE)
        if companions:
            writer.root.joinpath("._maruvan-resume.json").write_bytes(APPLE_DOUBLE)
        files: list[str] = []
        writer.finalize(
            build_manifest=lambda found: files.extend(a.path for a in found) or {},
            project_text="",
            readme="",
            bag_info={},
        )
        return [name.removeprefix("data/raw/") for name in files]

    assert seal("plain", companions=False) == [
        "._a.bin",
        "._alone.bin",
        "._b.bin",
        "a.bin",
        "b.bin",
    ]
    assert seal("exfat", companions=True) == ["._alone.bin", "._b.bin", "a.bin", "b.bin"]
    assert verify_capture(tmp_path / "exfat").valid


def test_fr_sto_14_a_capture_with_companions_is_whole(tmp_path: Path, base_url: str) -> None:
    package = capture(tmp_path / "disk", write_project(tmp_path, f"{base_url}/file.bin"))
    add_companions(package)
    assert verify_capture(package).valid
    exported = export_bagit(package, tmp_path / "bag.zip")
    with zipfile.ZipFile(exported) as archive:
        assert not [name for name in archive.namelist() if "/._" in name]
    stray = package / "data" / "._stray"
    stray.write_bytes(APPLE_DOUBLE)  # there is no file "stray"
    assert [p.kind for p in verify_capture(package).problems] == ["extra"]
    stray.unlink()
    file = next(p for p in package.rglob("._*") if p.parent.name != package.name)
    file.write_bytes(b"not attributes")
    assert [p.kind for p in verify_capture(package).problems] == ["extra"]


def test_fr_sto_14_a_tree_whose_files_go_by_themselves_is_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    for number in range(5):
        (tree / "sub" / f"{number}.txt").write_text("x")
    add_companions(tree)
    unlink = os.unlink

    def with_companion(name: str, *, dir_fd: int | None = None) -> None:
        unlink(name, dir_fd=dir_fd)
        folder, base = os.path.split(name)
        with contextlib.suppress(FileNotFoundError):
            unlink(os.path.join(folder, f"._{base}"), dir_fd=dir_fd)

    monkeypatch.setattr(os, "unlink", with_companion)
    delete_tree(tree)
    assert not tree.exists()
