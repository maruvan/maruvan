"""Notifications in the pages of ``maruvan serve``, in a real browser (FR-SCH-04, FR-UI-08): the
list of the page "Monitoring" with its mark in the menu, and the rules of a project, with the
keyboard and for axe-core."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert

from browser_fixture import browser_available
from maruvan_cli.serve import Interface
from maruvan_core.catalog import Catalog
from maruvan_core.catalog.db import utc_now
from maruvan_core.catalog.schema import notifications
from maruvan_core.ids import new_id
from maruvan_core.project import load_project
from maruvan_core.storage import read_id
from test_notifications_run import Source, ids_of, source  # noqa: F401
from test_schedule_run import folder_of, write
from test_serve import wait_for
from test_ui_browser import axe, chromium  # noqa: F401
from test_ui_schedules import command

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")


@pytest.fixture
def storage(tmp_path: Path, source: Source) -> Path:
    """A site that was saved twice and has something to tell."""
    storage = tmp_path / "storage"
    path = write(
        tmp_path, source.url, type="website", strategy="web.site.http", schedule="{every: 1d}"
    )
    command(storage, "run", str(path))
    source.set("/keeper.html", "<title>Keeper</title><p>Boris keeps the light</p>")
    command(storage, "run", "report")
    return storage


def project_of(storage: Path) -> str:
    project_id = read_id((folder_of(storage) / "project.yaml").read_text(encoding="utf-8"))
    assert project_id is not None
    return project_id


def tell(storage: Path, kind: str, **values: Any) -> None:
    """A notification as a run that failed, or a check that found damage, leaves it."""
    now = utc_now()
    with Catalog.open(storage) as catalog, catalog.write() as conn:
        about = {"id": new_id("ntf"), "kind": kind, "project_id": project_of(storage)}
        about |= {"times": 1, "since": now - dt.timedelta(days=2), "created_at": now}
        conn.execute(insert(notifications).values(**about | values))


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


def test_fr_sch_04_the_list_and_its_mark(page: Any, storage: Path, source: Source) -> None:
    menu = page.get_by_role("link", name="Monitoring")
    wait_for(lambda: menu.inner_text() == "Monitoring 1", "the mark in the menu")
    menu.click()
    news = page.get_by_role("region", name="What happened")
    [item] = [news.get_by_role("listitem")]
    item.get_by_text("Changed: 1", exact=True).wait_for()
    item.get_by_text("not read").wait_for()
    assert axe(page) == []

    # a capture that somebody makes meanwhile comes by itself, one of another process too
    source.set("/", "<title>Lighthouse</title>")
    command(storage, "run", "report")
    wait_for(lambda: news.get_by_role("listitem").count() == 2, "the next capture")
    wait_for(lambda: menu.inner_text() == "Monitoring 2", "the mark in the menu")

    # the link shows the changes and is as good as a word that it was read
    _, second, third = ids_of(storage)
    news.get_by_role("link", name="Annual report").first.press("Enter")
    page.get_by_role("tab", name="Changes", selected=True).wait_for()
    assert page.evaluate("location.search") == f"?tab=changes&from={second}&to={third}"
    wait_for(lambda: menu.inner_text() == "Monitoring 1", "one is read")
    page.go_back()
    left = news.get_by_role("button", name="Mark as read: Annual report")
    wait_for(lambda: left.count() == 1, "the list knows it too")
    left.click()
    wait_for(lambda: menu.inner_text() == "Monitoring", "all are read")
    # the page asks for the number in the menu and for the list separately
    wait_for(lambda: news.get_by_role("button").count() == 0, "the list knows it too")
    assert news.get_by_role("listitem").count() == 2


def test_failed_runs_and_damage_in_the_list(page: Any, storage: Path) -> None:
    tell(storage, "failed", state="failed", message="nobody answers", times=3, job_id="job_1")
    tell(storage, "failed", state="awaiting_input", message="the limit", job_id="job_2")
    tell(storage, "damaged", message="changed: data/a", capture_id=ids_of(storage)[0])
    page.get_by_role("link", name="Monitoring").click()
    news = page.get_by_role("region", name="What happened")
    news.get_by_text("3 runs by the schedule failed in a row").wait_for()
    news.get_by_text("A run by the schedule waits for you").wait_for()
    news.get_by_text("A capture is damaged").wait_for()
    failed = news.get_by_role("listitem").filter(has_text="3 runs")
    assert not failed.get_by_text("nobody answers").is_visible()
    failed.get_by_text("What went wrong").click()
    failed.get_by_text("nobody answers").wait_for()
    assert axe(page) == []
    news.get_by_role("button", name="Mark all as read").click()
    wait_for(lambda: news.get_by_text("not read").count() == 0, "all are read")
    news.get_by_role("listitem").filter(has_text="damaged").get_by_role("link").click()
    page.get_by_role("tab", name="Captures", selected=True).wait_for()


def test_fr_sch_04_the_rules_of_a_project(page: Any, storage: Path) -> None:
    def rules() -> Any:
        return load_project(folder_of(storage) / "project.yaml").data.get("notify")

    page.goto(f"{page.evaluate('location.origin')}/projects/{project_of(storage)}")
    told = page.get_by_role("region", name="Notifications")
    told.get_by_text("New · Changed · Gone").wait_for()
    told.get_by_role("button", name="Change the notifications").press("Enter")
    new = told.get_by_role("checkbox", name="New")
    assert new.evaluate("(one) => one === document.activeElement") and new.is_checked()
    new.press("Space")
    told.get_by_label("Gone: at least").fill("5")
    told.get_by_role("checkbox", name="Leave out small changes").check()
    assert told.get_by_label("Changed words").input_value() == "20"
    told.get_by_label("Changed words").fill("35")
    told.get_by_role("checkbox", name="Runs by the schedule that failed").uncheck()
    assert axe(page) == []
    told.get_by_role("button", name="Save the choice").click()
    told.get_by_text("Changed · Gone (at least 5)").wait_for()
    assert rules() == {"changed": 1, "gone": 5, "text": "35%", "failed": False}
    change = told.get_by_role("button", name="Change the notifications")
    wait_for(lambda: change.evaluate("(one) => one === document.activeElement"), "the focus")

    change.click()
    assert told.get_by_label("Changed words").input_value() == "35"
    told.get_by_role("checkbox", name="Changed", exact=True).uncheck()
    told.get_by_role("checkbox", name="Gone").uncheck()
    assert told.get_by_role("checkbox", name="Leave out small changes").count() == 0
    told.get_by_role("button", name="Save the choice").click()
    told.get_by_role("button", name="Tell me about changes").click()
    assert rules() == {"failed": False}
    assert not told.get_by_role("checkbox", name="New").is_checked()  # that was a choice
    told.get_by_role("button", name="Back to the default").click()
    told.get_by_text("New · Changed · Gone").wait_for()
    assert rules() is None


def test_fr_ui_15_a_narrow_page_in_every_language_fits(page: Any, storage: Path) -> None:
    tell(storage, "failed", state="failed", message="nobody answers", times=12)
    tell(storage, "failed", state="awaiting_input", message="the limit")
    tell(storage, "damaged", message=f"changed: data/{'a' * 90}", capture_id=ids_of(storage)[0])
    page.set_viewport_size({"width": 360, "height": 740})
    for language in ("en", "ru", "hy", "fr", "de"):
        page.locator("header select").first.select_option(language)
        for path in ("/monitoring", f"/projects/{project_of(storage)}"):
            page.goto(page.evaluate("location.origin") + path)
            if path == "/monitoring":
                page.locator("ol.results > li").nth(3).wait_for()
                for summary in page.locator("ol.results summary").all():
                    summary.click()
            else:
                page.locator("header.project section").nth(1).locator("button").click()
                page.locator("form.card input[type=checkbox]").nth(3).check()
            wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            assert wide <= 0, (language, path, wide)
            assert "notices." not in page.locator("main").inner_text()  # a text without words
