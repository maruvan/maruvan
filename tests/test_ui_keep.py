"""Which captures of a project stay, in the pages of ``maruvan serve`` and in a real browser
(FR-SCH-06, FR-UI-08, ADR-0052). The rules are in ``test_keep.py``."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from browser_fixture import browser_available
from maruvan_cli.serve import Interface
from maruvan_core.project import load_project
from test_notifications_run import HOME, Source, ids_of, source  # noqa: F401
from test_schedule_run import folder_of, write
from test_serve import wait_for
from test_ui_browser import axe, chromium  # noqa: F401
from test_ui_notifications import project_of
from test_ui_schedules import command

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")


@pytest.fixture
def storage(tmp_path: Path, source: Source) -> Path:
    """A site that was saved three times; one page was there only in the first two."""
    storage = tmp_path / "storage"
    path = write(tmp_path, source.url, type="website", strategy="web.site.http")
    source.set("/", f"{HOME}<a href='/boat.html'>boat</a>")
    source.set("/boat.html", "<title>Boat</title>")
    command(storage, "run", str(path))
    command(storage, "run", "report")
    source.set("/", HOME)
    del source.pages["/boat.html"]
    command(storage, "run", "report")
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
        page.goto(f"{interface.server.origin}/projects/{project_of(storage)}?tab=captures")
        yield page
        context.close()
    assert broken == []


def test_fr_sch_06_the_rules_and_the_list(page: Any, storage: Path) -> None:
    def rules() -> Any:
        return load_project(folder_of(storage) / "project.yaml").data.get("keep")

    kept = page.get_by_role("region", name="Captures that stay")
    kept.get_by_text("Captures that stay all").wait_for()
    kept.get_by_role("button", name="Keep only some").press("Enter")
    last = kept.get_by_role("checkbox", name="The last ones")
    assert last.evaluate("(one) => one === document.activeElement") and last.is_checked()
    assert kept.get_by_label("The last ones: how many").input_value() == "10"
    assert kept.get_by_label("One a day: how many").input_value() == "30"
    assert kept.get_by_label("One a week: how many").input_value() == ""  # of every week
    assert axe(page) == []
    kept.get_by_label("The last ones: how many").fill("1")
    kept.get_by_label("One a day: how many").fill("")
    kept.get_by_role("checkbox", name="One a week").uncheck()
    kept.get_by_role("button", name="Save the choice").click()
    kept.get_by_text("The last ones: 1 · One a day").wait_for()
    assert rules() == {"last": 1, "daily": "all"}
    change = kept.get_by_role("button", name="Change which ones stay")
    wait_for(lambda: change.evaluate("(one) => one === document.activeElement"), "the focus")

    change.click()
    assert kept.get_by_label("One a day: how many").input_value() == ""
    kept.get_by_role("checkbox", name="One a day").uncheck()
    last.uncheck()
    assert kept.get_by_role("button", name="Save the choice").is_disabled()  # nothing would stay
    last.check()
    assert kept.get_by_label("The last ones: how many").input_value() == "1"
    kept.get_by_role("button", name="Save the choice").click()
    wait_for(lambda: kept.get_by_text("One a day").count() == 0, "the other rules")
    kept.get_by_text("1 capture (").wait_for()
    assert rules() == {"last": 1} and len(ids_of(storage)) == 3
    rows = page.get_by_role("table", name="Captures").locator("tbody tr")
    assert rows.count() == 3
    assert "goes to the trash next" in rows.nth(2).inner_text()
    assert "has the last copy of 1 object" in rows.nth(1).inner_text()
    assert axe(page) == []

    # a run of another process sends them to the trash, and the page follows
    first, second, _ = ids_of(storage)
    command(storage, "run", "report")
    wait_for(lambda: rows.count() == 2, "the captures that went")
    wait_for(lambda: kept.get_by_text("to the trash after").count() == 0, "nothing more goes")
    assert ids_of(storage)[0] == second
    command(storage, "trash", "restore", first)
    wait_for(lambda: rows.count() == 3, "the capture that came back")
    kept.get_by_text("1 capture (").wait_for()
    command(storage, "annotations", "add", first, "the first one")
    change.click()
    kept.get_by_role("button", name="Keep all captures").click()
    kept.get_by_text("Captures that stay all").wait_for()
    assert rules() is None and rows.count() == 3


def test_fr_ui_15_a_narrow_page_in_every_language_fits(page: Any, storage: Path) -> None:
    command(storage, "captures", "keep", "report", "--last", "1", "--daily", "all")
    command(storage, "captures", "keep", "report", "--daily", "0")
    page.set_viewport_size({"width": 360, "height": 740})
    for language in ("en", "ru", "hy", "fr", "de"):
        page.locator("header select").first.select_option(language)
        page.reload()
        kept = page.locator("[role=tabpanel] section").first
        kept.locator("button").click()
        for box in kept.locator("input[type=checkbox]").all():
            box.check()
        page.locator("[role=tabpanel] tbody tr").nth(2).wait_for()
        wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert wide <= 0, (language, wide)
        assert "keep." not in page.locator("main").inner_text()  # a text without words
        assert axe(page) == [], language
