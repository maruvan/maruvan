"""The schedules in the pages of ``maruvan serve``, in a real browser (FR-SCH-01, FR-UI-08): the
form of a project and the list of what runs by itself, with the keyboard and for axe-core."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from browser_fixture import browser_available
from maruvan_cli.serve import Interface
from maruvan_core.project import load_project
from maruvan_core.storage import read_id
from test_schedule_run import base_url, cli, folder_of, write  # noqa: F401
from test_serve import wait_for
from test_ui_browser import axe, chromium  # noqa: F401

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")


def command(storage: Path, *args: str) -> Any:
    """In a thread of its own: Playwright has the event loop of this one."""
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(cli, storage, *args).result()


@pytest.fixture
def storage(tmp_path: Path, base_url: str) -> Path:
    storage = tmp_path / "storage"
    command(storage, "run", str(write(tmp_path, f"{base_url}/file.bin")))
    return storage


@pytest.fixture
def page(chromium: Any, storage: Path) -> Iterator[Any]:
    broken: list[str] = []
    with Interface(storage, verify_every=0) as interface:
        context = chromium.new_context(locale="en-GB", viewport={"width": 1200, "height": 900})
        page = context.new_page()
        page.on("pageerror", lambda error: broken.append(str(error)))
        page.goto(interface.server.browser_url())
        page.get_by_role("heading", name="Save").wait_for()
        yield page
        context.close()
    assert broken == []


def section(storage: Path) -> Any:
    return load_project(folder_of(storage) / "project.yaml").data.get("schedule")


def test_fr_sch_01_a_schedule_is_set_changed_paused_and_removed(page: Any, storage: Path) -> None:
    page.get_by_role("link", name="Monitoring").click()
    page.get_by_role("heading", name="Monitoring").wait_for()
    page.get_by_text("No project is saved by a schedule yet").wait_for()
    assert axe(page) == []

    page.get_by_role("main").get_by_role("link", name="Library").click()
    page.get_by_role("link", name="Annual report").click()
    page.get_by_role("button", name="Save by a schedule").press("Enter")
    often = page.get_by_label("How often")
    assert often.evaluate("(one) => one === document.activeElement")
    assert often.input_value() == "1d"
    # this strategy saves everything each time, so the form does not ask
    assert page.get_by_role("checkbox", name="Save only what changed").count() == 0
    often.select_option(label="every 6 hours")
    page.get_by_label("Start only in these hours").check()
    page.get_by_label("From").fill("21:30")
    assert axe(page) == []
    page.get_by_role("button", name="Save the schedule").click()

    schedule = page.get_by_role("region", name="Schedule")
    schedule.get_by_text("every 6 hours · 21:30–06:00").wait_for()
    schedule.get_by_text("Next run").wait_for()
    change = page.get_by_role("button", name="Change the schedule")
    wait_for(lambda: change.evaluate("(one) => one === document.activeElement"), "the focus")
    assert section(storage) == {"every": "6h", "window": {"start": "21:30", "end": "06:00"}}

    change.click()  # a wrong field is named, and what was typed stays
    page.get_by_label("How often").select_option("cron")
    page.get_by_label("Minute, hour").fill("0 25 * * *")
    page.get_by_role("button", name="Save the schedule").click()
    page.get_by_role("alert").get_by_text("the hour cannot be '25'").wait_for()
    assert page.get_by_label("Minute, hour").input_value() == "0 25 * * *"
    page.get_by_label("Minute, hour").fill("0 23 * * *")
    page.get_by_role("button", name="Save the schedule").click()
    schedule.get_by_text("0 23 * * *").wait_for()

    page.get_by_role("link", name="Monitoring").click()
    row = page.get_by_role("row", name="Annual report")
    row.get_by_text("0 23 * * *").wait_for()
    assert row.locator("td[data-label='Next run'] time").count() == 1
    assert axe(page) == []
    row.get_by_role("button", name="Pause: Annual report").click()
    row.get_by_text("paused").wait_for()
    row.get_by_role("button", name="Continue: Annual report").click()
    row.locator("td[data-label='Next run'] time").wait_for()

    row.get_by_role("link", name="Annual report").click()
    page.get_by_role("button", name="Change the schedule").click()
    page.get_by_role("button", name="Save only on request").click()
    page.get_by_role("button", name="Save by a schedule").wait_for()
    assert section(storage) is None


def test_a_schedule_that_changes_elsewhere_is_seen(page: Any, storage: Path) -> None:
    """The list asks again when a run is queued; a file edited by hand is read on a visit."""
    path = folder_of(storage) / "project.yaml"
    path.write_text(
        path.read_text(encoding="utf-8") + "schedule:\n  cron: '0 25 * * *'\n", encoding="utf-8"
    )
    page.get_by_role("link", name="Monitoring").click()
    row = page.get_by_role("row", name="Annual report")
    row.get_by_text("does not run", exact=True).wait_for()
    row.get_by_text("Why it does not run").click()
    row.get_by_text("the hour cannot be '25'").wait_for()
    assert row.get_by_role("button").count() == 0
    project_id = read_id(path.read_text(encoding="utf-8"))
    assert row.get_by_role("link").get_attribute("href") == f"/projects/{project_id}"


def test_fr_ui_15_a_narrow_page_in_every_language_fits(page: Any, storage: Path) -> None:
    command(storage, "schedule", "set", "report", "--every", "5d", "--window", "22:00-06:00")
    page.set_viewport_size({"width": 360, "height": 740})
    for language in ("en", "ru", "hy", "fr", "de"):
        page.locator("header select").first.select_option(language)
        for path in (
            "/monitoring",
            f"/projects/{read_id((folder_of(storage) / 'project.yaml').read_text())}",
        ):
            page.goto(page.evaluate("location.origin") + path)
            page.locator("main time").first.wait_for()
            if path != "/monitoring":
                page.locator("header.project section button").first.click()
                page.locator("form.card").wait_for()
            wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            assert wide <= 0, (language, path, wide)
            assert "schedule." not in page.locator("main").inner_text()  # a text without words
