"""Incremental captures in ``maruvan serve`` (FR-VER-02, FR-VER-08): what the API says of them, and
in a real browser the button that saves only changes, and files that an earlier capture has."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from blog_fixture import Blog
from browser_fixture import browser_available
from folders_fixture import Ftp, Source
from http_server import PNG_PIXEL
from maruvan_cli.app import app
from maruvan_cli.serve import Interface
from maruvan_core.package import delete_tree
from maruvan_core.runner import RunResult
from test_serve import ask, finished, wait_for
from test_ui_browser import AXE, axe, chromium  # noqa: F401
from test_ui_diff import Show, show  # noqa: F401


def run(source: Source) -> RunResult:
    """In a thread of its own, because Playwright has the event loop of this one."""
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(source.run).result()


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Ftp]:
    """A folder with one capture, which has changed since."""
    source = Ftp(tmp_path)
    with source.serve(monkeypatch):
        source.set({"kept.txt": b"the same", "changed.txt": b"before", "docs": {"c.txt": b"c"}})
        source.mode = "incremental"
        assert run(source).exit_code == 0
        source.set({"kept.txt": b"the same", "changed.txt": b"after", "docs": {"c.txt": b"c"}})
        yield source


def test_fr_ver_02_the_api_saves_only_changes(folder: Ftp) -> None:
    first = folder.capture_id
    with Interface(folder.storage, verify_every=0) as interface:
        [project] = wait_for(lambda: ask(interface, "GET", "/projects")[1]["projects"], "it")
        path = f"/projects/{project['project_id']}"
        status, started = ask(interface, "POST", f"{path}/run", {"incremental": True})
        assert status == 202 and started["job"]["incremental"], started
        job = finished(interface, started["job"]["job_id"])
        assert job["state"] == "completed", job
        last, before = ask(interface, "GET", path)[1]["captures"]
        assert (last["mode"], last["parent_capture_id"]) == ("incremental", first)
        assert last["stats"]["unchanged"] == {"file": 2}
        assert (before["mode"], before["parent_capture_id"]) == ("full", None)

        about = ask(interface, "GET", f"/captures/{last['capture_id']}/files")[1]
        assert (about["files"], about["unchanged"], about["away"]) == (3, 2, [])
        listed = files_of(interface, last["capture_id"], about["start"])
        assert {one["name"]: one["held_by"] for one in listed} == {
            "docs": None,
            "kept.txt": first,
            "changed.txt": None,
        }
        assert all(one["file_url"] for one in listed if one["type"] != "folder")

        # the capture that has the content goes away while the viewer has this one open
        delete_tree(folder.capture_dir)
        about = ask(interface, "GET", f"/captures/{last['capture_id']}/files")[1]
        assert about["away"] == [{"capture_id": first, "files": 2}]
        listed = files_of(interface, last["capture_id"], about["start"])
        states = {one["name"]: (one["state"], bool(one["file_url"])) for one in listed}
        assert states["kept.txt"] == ("away", False) and states["changed.txt"] == ("saved", True)


def files_of(interface: Interface, capture: str, folder: str) -> list[Any]:
    status, page = ask(interface, "GET", f"/captures/{capture}/files/list?folder={folder}")
    assert status == 200, page
    entries: list[Any] = page["entries"]
    return entries


@pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")
def test_fr_ver_02_saving_only_changes_in_the_browser(folder: Ftp, show: Show) -> None:
    from playwright.sync_api import expect

    screen = show(folder.storage, tab="captures")
    expect(screen.get_by_text("Keep them", exact=False)).to_have_count(0)
    changes = screen.get_by_role("button", name="Save only what changed").bounding_box()
    whole = screen.get_by_role("button", name="Save again").bounding_box()  # it moves for the other
    assert whole and changes  # both ways to save stand side by side, at the end of the line
    assert 0 < changes["x"] - (whole["x"] + whole["width"]) < 30, (whole, changes)
    screen.get_by_role("button", name="Save only what changed").click()
    rows = screen.get_by_role("table").locator("tbody tr")
    expect(rows).to_have_count(2, timeout=30_000)
    expect(rows.first).to_contain_text("only what changed")
    expect(rows.first).to_contain_text("2 unchanged")
    expect(rows.last).not_to_contain_text("unchanged")
    assert axe(screen) == []

    rows.first.get_by_role("link", name=re.compile("^Details")).click()
    details = screen.locator(".details")
    expect(details).to_contain_text("only what is new or changed since the capture before")

    # an unchanged file opens, and says since when it is the same
    screen.get_by_role("tab", name="View").click()
    row = screen.locator(".lines li, .tiles li")
    row.filter(has_text="kept.txt").get_by_role("link").first.click()
    expect(screen.get_by_text("the same", exact=True)).to_be_visible()
    screen.locator(".one-file dt", has_text="Unchanged since").locator("..").get_by_role(
        "link"
    ).click()
    expect(screen.get_by_text("the same", exact=True)).to_be_visible()
    assert folder.capture_id in screen.url


@pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")
def test_fr_ver_08_a_missing_capture_is_named_in_the_browser(folder: Ftp, show: Show) -> None:
    from playwright.sync_api import expect

    first, path = folder.capture_id, folder.capture_dir
    assert run(folder).exit_code == 0
    delete_tree(path)
    result = CliRunner().invoke(app, ["reindex", "--storage", str(folder.storage)])
    assert result.exit_code == 0, result.output
    screen = show(folder.storage, tab="view")
    expect(screen.locator(".note", has_text=first)).to_contain_text("2 files cannot be opened")
    row = screen.locator(".lines li, .tiles li").filter(has_text="kept.txt")
    expect(row.locator(".marks li")).to_have_text(["in another capture"])
    row.get_by_role("link").first.click()
    about = screen.locator(".one-file")
    expect(about.locator(".note")).to_contain_text(first)
    assert axe(screen) == []
    screen.get_by_role("tab", name="Details").click()
    expect(screen.locator(".details .note", has_text=first)).to_be_visible()


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Blog]:
    """A WordPress site with a full capture and one that has only another post 2."""
    source = Blog(tmp_path)
    with source.serve(monkeypatch):
        source.mode, source.options["download_media"] = "incremental", True
        source.put("users/1", "media/21", "posts/1", "posts/2", "comments/31")
        source.upload("media/21", PNG_PIXEL)
        source.change("posts/1", featured_media=21)
        assert run(source).exit_code == 0
        source.put(*source.records, posts_2="Another title")
        yield source


@pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")
@pytest.mark.skipif(sys.platform == "win32", reason="the fake wparc is a script")
def test_fr_ver_08_posts_of_a_chain_in_the_browser(site: Blog, show: Show) -> None:
    from playwright.sync_api import expect

    first, path = site.capture_id, site.capture_dir
    assert run(site).exit_code == 0
    screen = show(site.storage, tab="view")
    screen.get_by_role("link", name="Record posts/1").first.click()
    expect(screen.locator(".document").first).to_contain_text("Record posts/1")
    picture = screen.get_by_role("img", name="The picture of the post")
    expect(picture).to_be_visible()
    assert picture.evaluate("one => one.decode().then(() => one.naturalWidth)") > 0
    expect(screen.locator(".note", has_text=first)).to_have_count(0)

    delete_tree(path)
    screen.reload()
    expect(screen.locator(".note", has_text=first).first).to_contain_text("which has it")
    expect(screen.get_by_text("The post has no text.")).to_have_count(0)
    assert axe(screen) == []


def test_the_manifest_says_the_same(folder: Ftp) -> None:
    run(folder)
    manifest = json.loads((folder.capture_dir / "maruvan.json").read_text(encoding="utf-8"))
    assert manifest["mode"] == "incremental" and manifest["maruvan_manifest_version"] == "1.2"
