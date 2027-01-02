"""The screen "Disk space" in a real browser (FR-STO-10, ADR-0070)."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any

import pytest

from browser_fixture import browser_available
from library_fixture import write_library
from maruvan_cli.serve import Interface, events, usages
from maruvan_core.diskspace import DiskSpace
from maruvan_core.errors import StorageUnavailable
from test_ui_browser import axe, chromium, page  # noqa: F401

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")
HALF = "collections/default/projects/channel/captures/20270102T000000Z-cap_2.partial"


@pytest.fixture
def interface(tmp_path: Path) -> Any:
    root = tmp_path / "storage"
    write_library(root)
    for path, size in ((f"{HALF}/data/media/film.mp4", 5_000_000), ("trash/a/a.bin", 2_000_000)):
        (root / path).parent.mkdir(parents=True)
        (root / path).write_bytes(os.urandom(size))
    with Interface(root, verify_every=0) as running:
        yield running


def table(page: Any, name: str) -> Any:
    return page.get_by_role("table", name=name)


def test_fr_sto_10_from_the_library_to_what_takes_the_space(
    page: Any, interface: Interface
) -> None:
    from playwright.sync_api import expect

    page.get_by_role("link", name="Library").click()
    expect(page.get_by_role("link", name="Blog")).to_be_visible()
    page.get_by_role("link", name="Disk space").click()
    expect(page.get_by_role("heading", name="Disk space")).to_be_focused()
    assert page.title() == "Disk space · Maruvan"
    expect(page.get_by_role("status").filter(has_text=re.compile("files, counted"))).to_be_visible()
    parts = table(page, "What takes the space").get_by_role("row")
    expect(parts.nth(1)).to_contain_text(re.compile(r"Captures.*MB"))
    expect(parts.nth(2)).to_contain_text(re.compile(r"Trash.*2 MB"))
    kinds = table(page, "Kinds of data in the captures").get_by_role("row")
    expect(kinds.nth(1)).to_contain_text(re.compile(r"Video.*5 MB"))
    first = table(page, "Projects").get_by_role("row").nth(1)
    expect(first).to_contain_text("5 MB of it in interrupted captures")
    page.get_by_text("How to empty the trash").click()
    expect(page.get_by_text("maruvan trash empty")).to_be_visible()
    assert axe(page) == []

    table(page, "Collections").get_by_role("link", name="work").click()
    work = table(page, "Projects of the collection “work”")
    expect(work.get_by_role("link")).to_have_text(["Folder", "Pages"])
    page.get_by_role("link", name="All projects").click()
    table(page, "Projects").get_by_role("link", name="Channel").click()
    expect(page.get_by_role("heading", name="Channel")).to_be_focused()
    page.go_back()
    expect(table(page, "Projects").get_by_role("link")).to_have_count(4)


def test_fr_sto_10_the_old_numbers_stay_while_it_counts(
    page: Any, interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{interface.server.origin}/storage")
    again = page.get_by_role("button", name="Count again")
    expect(page.get_by_text(re.compile("files, counted"))).to_be_visible()
    go = threading.Event()
    real = usages.measure

    def slow(storage: Any, *, progress: Any, stop: Any) -> Any:
        progress(1234)
        go.wait(20)
        return real(storage, progress=progress, stop=stop)

    monkeypatch.setattr(usages, "measure", slow)
    monkeypatch.setattr(usages, "TELL_EVERY", 0)
    (interface.root / "trash/a/b.bin").write_bytes(os.urandom(7_000_000))
    again.click()
    expect(page.get_by_text("Counting: 1,234 files so far")).to_be_visible()
    expect(again).to_be_disabled()
    trash = table(page, "What takes the space").get_by_role("row").filter(has_text="Trash")
    expect(trash).to_contain_text("2 MB")
    go.set()
    expect(trash).to_contain_text("9 MB")
    expect(again).to_be_enabled()

    def broken(*_: Any, **__: Any) -> Any:
        raise StorageUnavailable("the disk is gone")

    monkeypatch.setattr(usages, "measure", broken)
    again.click()
    expect(page.get_by_role("alert")).to_be_visible()
    expect(trash).to_contain_text("9 MB")


def test_fr_sto_10_a_full_disk_leads_there(
    page: Any, interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    import maruvan_cli.serve.api as api

    full = DiskSpace(interface.root, 1_000_000_000, 500_000_000_000)
    monkeypatch.delenv("MARUVAN_MIN_FREE_SPACE", raising=False)
    monkeypatch.setattr(api, "disk_space", lambda path: full)
    monkeypatch.setattr(events, "disk_space", lambda path: full)
    note = page.locator(".notices").get_by_text("The disk is nearly full: 1 GB are left.")
    expect(note).to_be_visible(timeout=20_000)
    page.locator(".notices").get_by_role("link", name="Disk space").click()
    expect(page.get_by_role("heading", name="Disk space")).to_be_focused()
