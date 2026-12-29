"""Notifications for real: ``maruvan worker`` and ``maruvan schedule tick``, the commands
``maruvan notifications`` and the API of the interface (FR-SCH-04, ADR-0051). The rules, one by
one, are in ``test_notifications.py``."""

from __future__ import annotations

import datetime as dt
import json
import threading
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, event, insert, select

from maruvan_cli.serve import Interface
from maruvan_cli.serve.models import NotificationsQuery
from maruvan_core.catalog import Catalog
from maruvan_core.catalog.db import utc_now
from maruvan_core.catalog.schema import notifications, projects
from maruvan_core.exitcodes import ExitCode
from maruvan_core.export import capture_dirs
from maruvan_core.project import load_project
from maruvan_core.storage import read_id
from test_schedule_run import DAY, Clocked, cli, folder_of, write
from test_serve import ask, wait_for
from test_view import _Site

HOME = "<title>Lighthouse</title><a href='/keeper.html'>keeper</a>"


class _Counted(_Site):
    def do_GET(self) -> None:
        self.server.asked.append(self.path)  # type: ignore[attr-defined]
        super().do_GET()


class Source:
    """A site that the test changes. ``asked`` has the paths of the requests."""

    def __init__(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Counted)
        self.server.pages = self.pages = {}  # type: ignore[attr-defined]
        self.server.asked = self.asked = []  # type: ignore[attr-defined]
        self.set("/", HOME)
        self.set("/keeper.html", "<title>Keeper</title><p>Anna keeps the light</p>")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"

    def set(self, path: str, html: str) -> None:
        self.pages[path] = ("text/html", html)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def source() -> Iterator[Source]:
    made = Source()
    yield made
    made.close()


@pytest.fixture
def storage(tmp_path: Path, source: Source) -> Path:
    """A storage with a scheduled site, which was saved once."""
    storage = tmp_path / "storage"
    path = write(
        tmp_path, source.url, type="website", strategy="web.site.http", schedule="{every: 1d}"
    )
    cli(storage, "run", str(path))
    return storage


def ids_of(storage: Path) -> list[str]:
    return [path.name.partition("-")[2] for path in capture_dirs(folder_of(storage))]


def test_fr_sch_04_the_worker_tells_what_a_run_found(storage: Path, source: Source) -> None:
    clocked = Clocked(storage)
    clocked.now += DAY * 1.01
    source.set("/keeper.html", "<title>Keeper</title><p>Boris keeps the light</p>")
    source.set("/", HOME + "<a href='/boat.html'>boat</a>")
    source.set("/boat.html", "<title>Boat</title>")
    [job] = clocked.work()
    [notice] = [item for kind, item in clocked.said if kind == "notification"]
    first, second = ids_of(storage)
    assert (notice["before"], notice["capture_id"]) == (first, second)
    assert notice["changes"]["new"] == 1 and notice["changes"]["changed"] == 2
    assert notice["job_id"] == job["job_id"]

    listed = cli(storage, "notifications", "list", "--json")
    assert listed["notifications"] == [notice] and listed["unread"] == 1
    said = cli(storage, "notifications", "list").output
    assert "* " in said and "default/report  1 new, 2 changed" in said
    assert f"maruvan captures diff report {first} {second}" in said
    # the command that the list names shows the same
    diff = cli(storage, "captures", "diff", "report", first, second, "--json")
    assert diff["counts"] == notice["changes"]


def test_tick_tells_a_mail_of_cron_what_failed(storage: Path, source: Source) -> None:
    """What the run of a schedule says when nobody looks at it."""
    path = write(folder_of(storage).parent / "x", f"{source.url}none.bin", "gone")
    path.write_text(path.read_text() + "schedule: {every: 1d}\n", encoding="utf-8")
    cli(storage, "project", "import", str(path))
    ticked = cli(storage, "schedule", "tick", "--json", code=ExitCode.UNAVAILABLE)
    [told] = ticked["notifications"]
    listed = cli(storage, "notifications", "list", "--unread", "--json")
    assert listed["notifications"] == [told]
    said = cli(storage, "notifications", "list").output
    assert f"maruvan jobs show {told['job_id']}" in said and "the run failed: " in said
    cli(storage, "jobs", "show", told["job_id"])
    assert told["kind"] == "failed" and told["project"] == "gone" and told["message"]
    assert told["state"] == "failed" and ticked["jobs"][0]["job_id"] == told["job_id"]


def test_the_commands_of_notifications(storage: Path, source: Source) -> None:
    empty = folder_of(storage).parents[4] / "empty"
    assert "no notifications yet" in cli(empty, "notifications", "list").output
    assert not (empty / "maruvan.db").exists()
    cli(storage, "notifications", "read", code=ExitCode.USAGE)
    cli(storage, "notifications", "read", "ntf_none", "--all", code=ExitCode.USAGE)
    cli(storage, "notifications", "read", "ntf_none", code=ExitCode.USAGE)
    cli(storage, "notifications", "list", "--all", "--unread", code=ExitCode.USAGE)
    cli(storage, "notifications", "list", "--project", "none", code=ExitCode.USAGE)

    rules = ("notifications", "rules", "report")
    shown = cli(storage, *rules, "--json")
    usual = {"new": 1, "changed": 1, "gone": 1, "text": None, "failed": True}
    assert shown["rules"] == usual and shown["own"] is False
    changed = cli(storage, *rules, "--new", "0", "--text", "30%", "--no-failed", "--json")
    assert changed["rules"] == {**usual, "new": None, "text": 30, "failed": False}
    stored = folder_of(storage) / "project.yaml"
    section = {"changed": 1, "gone": 1, "text": "30%", "failed": False}
    assert load_project(stored).data["notify"] == section and changed["own"] is True
    said = cli(storage, *rules).output
    assert "changed: any, gone: any" in said and "30%" in said and "no failed runs" in said
    for wrong in (("--text", "many"), ("--text", "120"), ("--default", "--new", "1")):
        cli(storage, *rules, *wrong, code=ExitCode.USAGE)

    source.set("/keeper.html", "<title>Keeper</title><p>Anna keeps the lights</p>")
    cli(storage, "run", "report")
    assert "no notifications yet" in cli(storage, "notifications", "list").output
    assert "1 changed" in cli(storage, "notifications", "list", "--all").output
    assert cli(storage, *rules, "--default", "--json")["rules"] == usual
    source.set("/keeper.html", "<title>Keeper</title><p>Anna keeps the light</p>")
    cli(storage, "run", "report")
    [item] = cli(storage, "notifications", "list", "--project", "report", "--json")["notifications"]
    [_, *more] = cli(storage, "notifications", "list", "--all", "--limit", "1").output.splitlines()
    assert more[-1].startswith("more: add --cursor '")
    cursor = more[-1].removeprefix("more: add --cursor '").removesuffix("'")
    rest = cli(storage, "notifications", "list", "--all", "--cursor", cursor, "--json")
    assert [one["notification_id"] for one in rest["notifications"]] == [None]
    assert cli(storage, "notifications", "read", item["notification_id"], "--json")["read"] == 1
    assert cli(storage, "notifications", "read", "--all", "--json")["read"] == 0
    assert "nothing new" in cli(storage, "notifications", "list", "--unread").output


def test_the_api_of_notifications(storage: Path, source: Source) -> None:
    project_id = read_id((folder_of(storage) / "project.yaml").read_text(encoding="utf-8"))
    with Interface(storage, verify_every=0) as interface:
        stream = interface.hub.open()
        assert stream is not None
        source.set("/keeper.html", "<title>Keeper</title><p>Boris</p>")
        status, _ = ask(interface, "POST", f"/projects/{project_id}/run", {})
        assert status == 202

        def news() -> dict[str, Any] | None:
            page = ask(interface, "GET", "/notifications?unread=true&limit=1")[1]
            return page if page["unread"] else None

        [item] = wait_for(news, "a notification")["notifications"]
        first, second = ids_of(storage)
        assert (item["before"], item["capture_id"], item["read"]) == (first, second, False)
        told = b""
        for chunk in stream.chunks():
            told += chunk
            if b"event: notifications.updated" in told:
                break
        assert json.loads(told.rpartition(b"data: ")[2]) == {"unread": 1}

        status, answer = ask(
            interface, "POST", "/notifications/read", {"ids": [item["notification_id"]]}
        )
        assert status == 200 and answer["unread"] == 0
        assert ask(interface, "POST", "/notifications/read", {"ids": ["ntf_none"]})[0] == 400
        assert ask(interface, "POST", "/notifications/read", {})[1]["unread"] == 0
        page = ask(interface, "GET", "/notifications?every=true")[1]
        assert [one["read"] for one in page["notifications"]] == [True]
        assert ask(interface, "GET", "/notifications?cursor=x")[0] == 400

        path = f"/projects/{project_id}/notify"
        assert ask(interface, "GET", path)[1]["own"] is False
        body = {"changed": 3, "text": 40, "failed": False}
        status, rules = ask(interface, "PUT", path, body)
        assert status == 200 and rules == {"new": None, "gone": None, "own": True, **body}
        assert ask(interface, "PUT", path, {"new": 0})[0] == 422
        assert ask(interface, "GET", path)[1] == rules
        assert ask(interface, "DELETE", path)[1]["new"] == 1
        assert ask(interface, "GET", "/projects/prj_none/notify")[0] == 404
        assert ask(interface, "GET", "/status")[1]["worker_running"]


@pytest.mark.parametrize("asked", ["interface", "command"])
def test_the_number_of_unread_notifications_is_that_of_the_list(storage: Path, asked: str) -> None:
    """A run may end while the list is read. Here another connection tells of one after every
    statement of the reader, so a number that is read after the list counts more than it has."""
    reader, start = threading.get_ident(), utc_now()
    told: list[dt.datetime] = []
    with Interface(storage, verify_every=0) as interface, Catalog.open(storage) as other:
        with other.read() as conn:
            project_id = conn.execute(select(projects.c.id)).scalar_one()

        def tell(conn: Connection, *_: Any) -> None:
            if threading.get_ident() != reader or conn.engine is other.engine:
                return
            told.append(start + dt.timedelta(seconds=len(told)))
            row = {"id": f"ntf_{len(told):03}", "kind": "failed", "project_id": project_id}
            row |= {"times": 1, "since": told[-1], "created_at": told[-1]}
            with other.write() as writing:
                writing.execute(insert(notifications).values(**row))

        event.listen(Engine, "after_cursor_execute", tell)
        try:
            if asked == "interface":
                query = NotificationsQuery(unread=True, limit=100)
                page = interface.server.api.notifications(query).model_dump()
            else:
                page = cli(storage, "notifications", "list", "--unread", "--limit", "100", "--json")
        finally:
            event.remove(Engine, "after_cursor_execute", tell)
    assert told and page["next_cursor"] is None
    assert page["unread"] == len(page["notifications"])


def test_a_schedule_that_fails_day_after_day_is_one_notification(
    tmp_path: Path, source: Source
) -> None:
    storage = tmp_path / "other"
    path = write(tmp_path, f"{source.url}none.bin", schedule="{every: 1d}")
    cli(storage, "project", "import", str(path))
    clocked = Clocked(storage)
    for _ in range(3):
        assert [job["state"] for job in clocked.work()] == ["failed"]
        clocked.now += DAY + dt.timedelta(minutes=5)
    listed = cli(storage, "notifications", "list", "--json")
    [item] = listed["notifications"]
    assert item["times"] == 3 and item["kind"] == "failed" and listed["unread"] == 1
    assert "failed, 3 times since" in cli(storage, "notifications", "list").output
