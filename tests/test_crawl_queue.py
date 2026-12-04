"""Queue of an unfinished crawl (FR-CLI-11), error classes (FR-CRW-09), cookie jar (FR-NET-11)."""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core.http import HttpSession, error_class
from maruvan_strategies.web_site_http import Frontier

runner = CliRunner()


def unfinished_capture(tmp_path: Path) -> Path:
    capture = tmp_path / "20261202T000000Z-cap_test.partial"
    (capture / ".tmp").mkdir(parents=True)
    frontier = Frontier(capture / ".tmp" / "frontier.sqlite")
    for i in range(5):
        frontier.add(f"http://a.org/calendar/?day={i}", "page", 1, "http://a.org/")
    frontier.add("http://a.org/news/1", "page", 1, "http://a.org/")
    frontier.add("http://cdn.org/x.css", "requisite", 0, "http://a.org/", hops=1)
    frontier.done("http://a.org/news/1")
    frontier.skip("http://a.org/?C=N;O=D", "page", 1, "http://a.org/", "ignore:nosortedindex")
    frontier.close()
    return capture


def test_fr_cli_11_queue_items_and_groups(tmp_path: Path) -> None:
    capture = unfinished_capture(tmp_path)
    result = runner.invoke(app, ["captures", "queue", str(capture), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["counts"] == {"queued": 6, "active": 0, "done": 1, "failed": 0, "skipped": 1}
    assert len(data["items"]) == 8

    result = runner.invoke(
        app,
        ["captures", "queue", str(capture), "--status", "queued", "--group-by", "prefix", "--json"],
    )
    groups = json.loads(result.output)["groups"]
    assert groups[0] == {"key": "a.org/calendar/", "count": 5, "states": {"queued": 5}}

    result = runner.invoke(app, ["captures", "queue", str(capture), "--host", "cdn.org"])
    assert result.exit_code == 0 and "http://cdn.org/x.css" in result.output
    assert "calendar" not in result.output


def test_fr_cli_11_queue_errors(tmp_path: Path) -> None:
    storage = str(tmp_path / "storage")
    result = runner.invoke(app, ["captures", "queue", str(tmp_path), "--storage", storage])
    assert result.exit_code == 2 and "no crawl queue" in result.output
    finished = tmp_path / "20261202T000000Z-cap_done"
    finished.mkdir()
    (finished / "maruvan.json").write_text("{}", encoding="utf-8")
    result = runner.invoke(app, ["captures", "queue", str(finished), "--storage", storage])
    assert result.exit_code == 2 and "exists until a capture finishes" in result.output
    capture = unfinished_capture(tmp_path)
    result = runner.invoke(app, ["captures", "queue", str(capture), "--status", "lost"])
    assert result.exit_code == 2


def test_fr_cli_11_queue_by_project_name_beside_a_project_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``work/site/project.yaml`` in the current folder does not hide project ``site``."""
    storage = tmp_path / "storage"
    project = storage / "collections" / "default" / "projects" / "site"
    unfinished_capture(project / "captures")
    (project / "project.yaml").write_text("name: site\n", encoding="utf-8")
    work = tmp_path / "work"
    (work / "site").mkdir(parents=True)
    (work / "site" / "project.yaml").write_text("name: site\n", encoding="utf-8")
    monkeypatch.chdir(work)
    result = runner.invoke(app, ["captures", "queue", "site", "--storage", str(storage), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["capture"] == str(project / "captures" / "20261202T000000Z-cap_test.partial")
    assert data["counts"]["queued"] == 6

    result = runner.invoke(app, ["captures", "queue", "other", "--storage", str(storage)])
    assert result.exit_code == 2 and "not found" in result.output
    (work / "other").mkdir()
    result = runner.invoke(app, ["captures", "queue", "other", "--storage", str(storage)])
    assert result.exit_code == 2
    assert "no crawl queue" in result.output and "not found" in result.output


def test_fr_rec_02_queue_masks_secret_parameters(tmp_path: Path) -> None:
    capture = tmp_path / "20261202T000000Z-cap_secret.partial"
    (capture / ".tmp").mkdir(parents=True)
    frontier = Frontier(capture / ".tmp" / "frontier.sqlite")
    frontier.add(
        "http://a.org/feed?api_key=SECRET4242", "page", 1, "http://a.org/?token=SECRET4242"
    )
    frontier.close()
    result = runner.invoke(app, ["captures", "queue", str(capture), "--json"])
    assert result.exit_code == 0, result.output
    assert "SECRET4242" not in result.output
    item = json.loads(result.output)["items"][0]
    assert item["url"] == "http://a.org/feed?api_key=<masked>"
    assert item["via"] == "http://a.org/?token=<masked>"


def test_fr_crw_09_error_classes() -> None:
    def wrapped(cause: BaseException) -> BaseException:
        try:
            try:
                raise cause
            except BaseException as inner:
                raise httpx.ConnectError("All connection attempts failed") from inner
        except BaseException as outer:
            return outer

    assert error_class(wrapped(socket.gaierror(8, "nodename nor servname provided"))) == "dns"
    assert error_class(wrapped(ConnectionRefusedError(61, "refused"))) == "refused"
    assert error_class(wrapped(ExceptionGroup("all", [ConnectionRefusedError()]))) == "refused"
    assert error_class(httpx.ReadTimeout("slow")) == "timeout"
    assert error_class(httpx.RemoteProtocolError("broken")) == "network"


def test_fr_net_11_cookies_survive_a_resume(tmp_path: Path) -> None:
    path = tmp_path / "cookies.lwp"

    async def check() -> None:
        async with HttpSession(user_agent="test") as first:
            first.cookies.set("lang", "ru", domain="a.org", path="/")
            first.save_cookies(path)
        async with HttpSession(user_agent="test") as second:
            assert second.load_cookies(path) == 1
            assert second.cookies.get("lang", domain="a.org") == "ru"
            assert second.load_cookies(tmp_path / "missing.lwp") == 0

    asyncio.run(check())


def test_fr_crw_09_frontier_waits_and_gives_up_by_host(tmp_path: Path) -> None:
    """A host that does not answer: its URLs wait, then are skipped, then come back on resume."""
    frontier = Frontier(tmp_path / "frontier.sqlite")
    for url in ("http://a.org/1", "https://a.org/2", "http://a.org:8080/3", "http://b.org/4"):
        frontier.add(url, "page", 1, None)
    now, until = 1_000.0, 2_000.0
    frontier.pause_host("a.org", until)
    taken = [item.url for _ in range(3) if (item := frontier.take(now)) is not None]
    assert taken == ["http://a.org:8080/3", "http://b.org/4"]  # another port is another host
    assert frontier.next_retry() == until
    frontier.unpause_host("a.org", until)
    item = frontier.take(now)
    assert item is not None and item.url == "http://a.org/1"
    frontier.postpone(item.url, until)  # back in the queue, no attempt counted
    frontier.give_up_host("a.org")
    assert frontier.skipped() == {"host_unreachable": 2}
    assert not frontier.answered("a.org")
    frontier.add_result(
        "http://a.org/", "page", 200, 10, "response", "20261204", "text/html", None, None
    )
    assert frontier.answered("a.org") and not frontier.answered("a.org:8080")
    frontier.close()

    resumed = Frontier(tmp_path / "frontier.sqlite")
    assert resumed.skipped() == {}
    item = resumed.take(now)
    assert item is not None and item.url in ("http://a.org/1", "https://a.org/2")
    assert item.attempts == 0
    resumed.close()
