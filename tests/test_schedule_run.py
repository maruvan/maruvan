"""Projects that run by themselves, for real: ``maruvan schedule``, ``maruvan worker``,
``maruvan serve`` and MCP (AC-26: FR-SCH-01…03, FR-PRJ-07, FR-NET-08, ADR-0050).

The runs are processes against a server of the test. The rules of the clock, one by one, are in
``test_scheduler.py``."""

from __future__ import annotations

import datetime as dt
import json
import socket
import threading
from collections.abc import Callable, Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from typer.testing import CliRunner

from http_server import FILE_BODY, serve
from maruvan_cli import worker as worker_module
from maruvan_cli.app import app
from maruvan_cli.mcp.server import build_server
from maruvan_cli.serve import Interface
from maruvan_cli.worker import Worker
from maruvan_core.catalog import Catalog, list_jobs
from maruvan_core.catalog.db import utc_now
from maruvan_core.connection import needs_network, online
from maruvan_core.exitcodes import ExitCode
from maruvan_core.export import capture_dirs, iter_entities
from maruvan_core.project import load_project
from maruvan_core.scheduler import Scheduler, is_paused
from maruvan_core.storage import read_id
from test_mcp_server import answer, call, config, failing
from test_serve import ask, wait_for
from test_view import _Site

runner = CliRunner()
DAY = dt.timedelta(days=1)


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    return tmp_path / "storage"


def cli(storage: Path, *args: str, code: int = 0) -> Any:
    result = runner.invoke(app, [*args, "--storage", str(storage)])
    assert result.exit_code == code, result.output
    return json.loads(result.stdout) if "--json" in args else result


def write(folder: Path, url: str, name: str = "report", schedule: str = "", **more: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.yaml"
    path.write_text(
        f'maruvan: "1.0"\nkind: project\nname: {name}\ntitle: Annual report\n'
        f"description: A file.\ntarget:\n  url: {url}\n  type: {more.get('type', 'file')}\n"
        f"strategy:\n  id: {more.get('strategy', 'file.http')}\n"
        + (f"schedule: {schedule}\n" if schedule else ""),
        encoding="utf-8",
    )
    return path


def folder_of(storage: Path, name: str = "report") -> Path:
    return storage / "collections" / "default" / "projects" / name


def jobs_of(storage: Path) -> list[dict[str, Any]]:
    """All jobs, the oldest first."""
    with Catalog.open(storage) as catalog:
        return list_jobs(catalog, limit=100)[::-1]


def content_of(capture: Path) -> list[tuple[Any, ...]]:
    """What a capture saved, without its own ids and times."""
    return sorted(
        (one["kind"], one["url"], one["title"], one["content_hash"], one["native_id"])
        for one in iter_entities(capture)
    )


class Clocked:
    """``maruvan worker`` with a clock that the test turns. It ends when it has nothing to do."""

    def __init__(self, storage: Path) -> None:
        self.storage = storage
        self.now = utc_now()
        self.scheduler = Scheduler(storage)
        self.said: list[tuple[str, dict[str, Any]]] = []

    def work(self) -> list[dict[str, Any]]:
        worker = Worker(
            self.storage,
            workers=2,
            exit_when_idle=True,
            scheduler=self.scheduler,
            clock=lambda: self.now,
            report=lambda kind, item: self.said.append((kind, item)),
        )
        with Catalog.open(self.storage) as catalog:
            worker.run(catalog)
        return worker.finished


# --- the worker and tick ------------------------------------------------------------------


def test_ac_26_tick_gives_what_maruvan_run_gives(
    tmp_path: Path, storage: Path, base_url: str
) -> None:
    path = write(tmp_path, f"{base_url}/file.bin", schedule="{every: 1d}")
    imported = cli(storage, "project", "import", str(path), "--json")
    assert imported["files"][0]["problems"] == []
    assert not (folder_of(storage) / "captures").exists()

    ticked = cli(storage, "schedule", "tick", "--json")
    [job] = ticked["jobs"]
    assert job["origin"] == "schedule" and job["state"] == "completed" and ticked["exit_code"] == 0
    [by_schedule] = capture_dirs(folder_of(storage))
    direct = tmp_path / "direct"
    cli(direct, "run", str(path), "--json")
    [by_hand] = capture_dirs(folder_of(direct))
    assert content_of(by_schedule) == content_of(by_hand) != []
    [saved] = [p for p in (by_schedule / "data" / "files").rglob("*") if p.is_file()]
    assert saved.read_bytes() == FILE_BODY
    told = [json.loads((c / "maruvan.json").read_text())["mode"] for c in (by_schedule, by_hand)]
    assert told == ["full", "full"]

    again = cli(storage, "schedule", "tick")
    assert "nothing was due" in again.output
    [item] = cli(storage, "schedule", "list", "--json")["schedules"]
    assert item["last_job_id"] == job["job_id"] and item["project"] == "report"
    late = dt.datetime.fromisoformat(item["next_run_at"]) - utc_now()
    assert dt.timedelta(hours=23) < late <= DAY + dt.timedelta(hours=1)  # the clocks may change


def test_ac_26_the_worker_runs_in_time_and_once_after_a_pause(
    tmp_path: Path, storage: Path, base_url: str
) -> None:
    cli(storage, "run", str(write(tmp_path, f"{base_url}/file.bin", schedule="{every: 1d}")))
    cli(storage, "run", str(write(tmp_path, f"{base_url}/file.bin", "quiet")))
    clocked = Clocked(storage)
    assert clocked.work() == []  # a day after the capture of `maruvan run`
    for days in (1.01, 7):  # and then the computer is off for a week
        clocked.now += days * DAY
        [job] = clocked.work()
        assert (job["project"], job["origin"], job["state"]) == ("report", "schedule", "completed")
        assert clocked.work() == []
    assert len(capture_dirs(folder_of(storage))) == 3
    assert len(capture_dirs(folder_of(storage, "quiet"))) == 1


def test_ac_26_the_worker_starts_only_in_the_window(
    tmp_path: Path, storage: Path, base_url: str
) -> None:
    schedule = "{every: 6h, window: {start: '22:00', end: '06:00'}}"
    path = write(tmp_path, f"{base_url}/file.bin", schedule=schedule)
    cli(storage, "project", "import", str(path))
    clocked = Clocked(storage)
    noon = dt.datetime.now().replace(hour=12, minute=0, second=0).astimezone(dt.UTC)
    ran = []
    for hour in range(0, 24):
        clocked.now = noon + hour * dt.timedelta(hours=1)
        if clocked.work():
            ran.append(clocked.now.astimezone().hour)
    assert ran == [22, 0]  # what was due at 12:00 and 18:00, then the next of the grid


def test_fr_sch_02_the_mode_of_the_schedule(tmp_path: Path, storage: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    pages = {
        "/": ("text/html", "<title>Lighthouse</title><a href='/keeper.html'>keeper</a>"),
        "/keeper.html": ("text/html", "<title>Keeper</title><p>Anna</p>"),
    }
    server.pages = pages  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        path = write(
            tmp_path,
            f"http://127.0.0.1:{server.server_port}/",
            type="website",
            strategy="web.site.http",
            schedule="{every: 1d, mode: incremental, full_after: 1}",
        )
        path.write_text(path.read_text().replace('"1.0"', '"1.3"'), encoding="utf-8")
        cli(storage, "project", "import", str(path))
        clocked = Clocked(storage)
        for number in range(3):
            pages["/keeper.html"] = ("text/html", f"<title>Keeper</title><p>Anna {number}</p>")
            assert [job["exit_code"] for job in clocked.work()] == [0]
            clocked.now += DAY * 1.01
    finally:
        server.shutdown()
        server.server_close()
    captures = capture_dirs(folder_of(storage))
    modes = [json.loads((c / "maruvan.json").read_text())["mode"] for c in captures]
    assert modes == ["full", "incremental", "full"]  # the first has nothing to stand on


def test_fr_net_08_without_a_network_only_what_needs_none_runs(
    tmp_path: Path, storage: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = write(tmp_path, f"{base_url}/file.bin", "here")
    away = write(tmp_path, "https://example.org/report.pdf", "away")
    for path in (away, here):
        cli(storage, "run", str(path), "--queue")
    monkeypatch.setattr(worker_module, "online", lambda: False)
    clocked = Clocked(storage)
    assert [job["project"] for job in clocked.work()] == ["here"]
    waiting = {job["project"]: job["state"] for job in jobs_of(storage)}
    assert waiting == {"away": "queued", "here": "completed"}
    [warning] = [item["message"] for kind, item in clocked.said if kind == "warning"]
    assert "no network connection" in warning
    assert needs_network({"target": str(away)}) and not needs_network({"target": str(here)})
    assert not needs_network({"target": str(tmp_path / "nowhere.yaml")})


def test_the_network_is_told_without_a_word_to_it(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []

    class Socket:
        def __init__(self, *kind: Any) -> None:
            assert kind[1] == socket.SOCK_DGRAM  # which sends nothing when it connects

        def __enter__(self) -> Socket:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def connect(self, address: Any) -> None:
            asked.append(address[0])
            raise OSError(self.error, "no route")

    monkeypatch.setattr("maruvan_core.connection.socket.socket", Socket)
    Socket.error = 51 if hasattr(socket, "AF_SYSTEM") else 101  # type: ignore[attr-defined]
    assert online() is False and asked == ["192.0.2.1", "2001:db8::1"]
    Socket.error = 13  # type: ignore[attr-defined]  # not allowed to ask
    assert online() is True


def test_fr_job_07_a_run_that_finds_no_server_is_tried_again(
    tmp_path: Path, storage: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run itself, which asks for a while before it gives up, is a script here."""
    told = {"exit_code": 9, "error_class": "unreachable", "message": "nobody answers"}
    real = worker_module._spawn

    def spawn(args: list[str], *rest: Any, **more: Any) -> Any:
        assert args[1:4] == ["-m", "maruvan_cli", "run"]
        script = f"import sys; print({json.dumps(told)!r}); sys.exit(9)"
        return real([args[0], "-c", script], *rest, **more)

    monkeypatch.setattr(worker_module, "_spawn", spawn)
    path = write(tmp_path, f"{base_url}/file.bin", schedule="{every: 1d}")
    cli(storage, "project", "import", str(path))
    clocked = Clocked(storage)
    [job] = clocked.work()
    assert job["state"] == "queued" and job["attempts"] == 1
    assert job["message"] == "nobody answers; tried again after 1 of 3 attempts"
    assert clocked.work() == []
    clocked.now += dt.timedelta(seconds=61)
    monkeypatch.undo()
    [job] = clocked.work()
    assert job["attempts"] == 2 and job["state"] == "completed" and job["message"] is None


# --- the commands -------------------------------------------------------------------------


def test_the_commands_of_a_schedule(tmp_path: Path, storage: Path, base_url: str) -> None:
    path = write(tmp_path, f"{base_url}/file.bin")
    assert "no project has a schedule" in cli(storage, "schedule", "list").output
    cli(storage, "schedule", "set", "report", "--every", "1d", code=ExitCode.USAGE)  # no project
    cli(storage, "run", str(path))
    cli(storage, "schedule", "pause", "report", code=ExitCode.USAGE)
    cli(storage, "schedule", "set", "report", code=ExitCode.USAGE)
    both = ("--every", "1d", "--cron", "0 3 * * *")
    cli(storage, "schedule", "set", "report", *both, code=ExitCode.USAGE)
    wrong = cli(storage, "schedule", "set", "report", "--cron", "0 25 * * *", code=ExitCode.INVALID)
    assert "schedule.cron" in wrong.output

    stored = folder_of(storage) / "project.yaml"
    before = stored.read_text(encoding="utf-8")
    item = cli(storage, "schedule", "set", "report", "--every", "1d", "--json")
    assert item["schedule"] == {"every": "1d"} and item["exit_code"] == 0 and not item["paused"]
    options = ("--window", "22:00-06:00", "--no-catch-up", "--cron", "0 23 * * *")
    item = cli(storage, "schedule", "set", "report", *options, "--json")
    window = {"start": "22:00", "end": "06:00"}
    assert item["schedule"] == {"cron": "0 23 * * *", "catch_up": False, "window": window}
    item = cli(storage, "schedule", "set", "report", "--window", "any", "--json")
    assert "window" not in item["schedule"] and item["schedule"]["cron"] == "0 23 * * *"
    warned = cli(storage, "schedule", "set", "report", "--incremental")
    assert "file.http" in warned.output and "`maruvan worker`" in warned.output
    listed = cli(storage, "schedule", "list")
    assert "default/report" in listed.output and "cron 0 23 * * *, incremental" in listed.output

    paused = cli(storage, "schedule", "pause", "report", "--json")
    assert paused["paused"] and paused["next_run_at"] is None
    assert "paused" in cli(storage, "schedule", "list").output
    assert not cli(storage, "schedule", "resume", "report", "--json")["paused"]
    cli(storage, "schedule", "pause", "report")
    cli(storage, "schedule", "set", "report", "--every", "2d")
    assert not is_paused(folder_of(storage))  # what the user sets, runs

    # the file of the user does not know the schedule: a run of it must not take it away
    conflict = cli(storage, "run", str(path), "--json", code=ExitCode.CONFLICT)
    assert "project.yaml" in conflict["message"]
    cli(storage, "run", "report")
    assert load_project(stored).data["schedule"]["every"] == "2d"
    assert cli(storage, "schedule", "remove", "report", "--json")["removed"]
    assert not cli(storage, "schedule", "remove", "report", "--json")["removed"]
    assert stored.read_text(encoding="utf-8") == before
    cli(storage, "run", str(path))


def test_the_schedule_of_a_package_from_elsewhere_waits_for_the_user(
    tmp_path: Path, storage: Path, base_url: str
) -> None:
    path = write(tmp_path, f"{base_url}/file.bin", schedule="{every: 1d}")
    cli(storage, "run", str(path))
    package = tmp_path / "report.zip"
    cli(storage, "export", "report", "--format", "bagit", "--output", str(package))
    there = tmp_path / "there"
    imported = cli(there, "import", str(package))
    assert "schedule" in imported.output and "maruvan schedule resume" in imported.output
    [item] = cli(there, "schedule", "list", "--json")["schedules"]
    assert item["paused"]
    clocked = Clocked(there)
    clocked.now += 9 * DAY
    assert clocked.work() == []
    cli(there, "schedule", "resume", "report")
    clocked.now += dt.timedelta(minutes=1)  # until it looks again
    assert len(clocked.work()) == 1


def test_fr_prj_12_a_renamed_project_keeps_its_schedule_and_its_job(
    tmp_path: Path, storage: Path, base_url: str
) -> None:
    path = write(tmp_path, f"{base_url}/file.bin", schedule="{every: 1d}")
    cli(storage, "project", "import", str(path))
    with Catalog.open(storage) as catalog:
        assert len(Scheduler(storage).tick(catalog)) == 1
    cli(storage, "project", "rename", "report", "annual")
    [job] = Clocked(storage).work()
    assert job["project"] == "annual" and job["state"] == "completed", job
    [item] = cli(storage, "schedule", "list", "--json")["schedules"]
    assert item["project"] == "annual" and item["last_job_id"] == job["job_id"]


# --- the interface ------------------------------------------------------------------------


@pytest.fixture
def interface(tmp_path: Path, storage: Path, base_url: str) -> Iterator[Interface]:
    cli(storage, "run", str(write(tmp_path, f"{base_url}/file.bin")))
    with Interface(storage, verify_every=0) as running:
        yield running


def test_fr_sch_01_the_schedule_in_the_interface(interface: Interface, storage: Path) -> None:
    project_id = read_id((folder_of(storage) / "project.yaml").read_text(encoding="utf-8"))
    path = f"/schedules/{project_id}"
    assert ask(interface, "GET", "/schedules") == (200, {"schedules": []})
    status, item = ask(interface, "GET", path)
    assert status == 200 and item["schedule"] is None and item["next_run_at"] is None

    status, item = ask(interface, "PUT", path, {"every": "1d", "window": None})
    assert status == 200, item
    assert item["schedule"]["every"] == "1d" and item["schedule"]["cron"] is None
    assert item["next_run_at"] and item["title"] == "Annual report"
    assert load_project(folder_of(storage) / "project.yaml").data["schedule"] == {"every": "1d"}
    assert ask(interface, "GET", "/schedules")[1]["schedules"] == [item]

    for body in ({"cron": "0 25 * * *"}, {"every": "soon"}, {}):
        status, refused = ask(interface, "PUT", path, body)
        assert status == 422 and refused["error"]["code"] == "invalid", refused
    assert "schedule.cron" in json.dumps(ask(interface, "PUT", path, {"cron": "0 25 * * *"})[1])
    assert ask(interface, "PUT", path, {"every": "1d", "sometimes": True})[0] == 422
    assert ask(interface, "GET", path)[1] == item  # nothing was written

    assert ask(interface, "POST", f"{path}/pause")[1]["paused"]
    assert not ask(interface, "POST", f"{path}/resume")[1]["paused"]
    status, item = ask(interface, "DELETE", path)
    assert status == 200 and item["schedule"] is None
    assert ask(interface, "GET", "/schedules/prj_none")[0] == 404
    assert ask(interface, "PUT", "/schedules/prj_none", {"every": "1d"})[0] == 404


def test_ac_26_the_interface_runs_what_is_due(
    interface: Interface, storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_id = read_id((folder_of(storage) / "project.yaml").read_text(encoding="utf-8"))
    monkeypatch.setattr(interface.worker.scheduler, "settled", 0.0)
    ask(interface, "PUT", f"/schedules/{project_id}", {"every": "1d"})
    monkeypatch.setattr(interface.worker, "clock", lambda: utc_now() + 2 * DAY)
    interface.worker.scheduler.hurry()

    def done() -> Any:
        found = ask(interface, "GET", "/jobs?group=finished")[1]["jobs"]
        return [job for job in found if job["origin"] == "schedule"]

    [job] = wait_for(done, "the run of the schedule")
    assert job["project_id"] == project_id
    assert len(capture_dirs(folder_of(storage))) == 2


# --- MCP ----------------------------------------------------------------------------------


def test_an_agent_cannot_start_a_schedule_without_a_word(
    tmp_path: Path, storage: Path, base_url: str
) -> None:
    """The yes to one capture is a yes to those that follow only when the question names them."""
    asked: list[str] = []
    path = write(tmp_path / "work", f"{base_url}/file.bin", schedule="{every: 12h}")
    settings = config(tmp_path, project_roots=(tmp_path / "work",))

    reply: Callable[..., Any] = answer("decline", asked=asked)

    async def before() -> None:
        async with Client(build_server(settings), elicitation_callback=reply) as c:
            plan = await call(c, "run_project", project=str(path), dry_run=True)
            await failing(c, "run_project", project=str(path), plan_id=plan["plan_id"])
            assert "runs again by itself, every 12h" in asked[0]
        # a client that cannot ask: an approval of the call says nothing of a schedule
        async with Client(build_server(settings)) as c:
            plan = await call(c, "run_project", project=str(path), dry_run=True)
            refused = await failing(c, "run_project", project=str(path), plan_id=plan["plan_id"])
            assert "has a schedule (every 12h)" in refused["message"]

    async def after() -> None:
        async with Client(build_server(settings), elicitation_callback=reply) as c:
            plan = await call(c, "run_project", project=str(path), dry_run=True)
            await failing(c, "run_project", project=str(path), plan_id=plan["plan_id"])
            assert "by itself" not in asked[1]

    anyio.run(before)
    assert not folder_of(storage).exists()
    cli(storage, "run", str(path))  # the user starts it: one more capture is no more than that
    anyio.run(after)
