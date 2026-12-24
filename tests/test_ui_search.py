"""The search over the whole storage in the pages of ``maruvan serve``, and the quick command, in
a real browser (FR-SRCH-02, FR-SRCH-04, FR-SRCH-05, FR-UI-12, ADR-0045)."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest

from browser_fixture import browser_available
from library_fixture import CHANNEL, write_library
from maruvan_cli.serve import Interface
from maruvan_core.viewer import replay_assets
from search_fixture import capture, entity
from test_serve import save, website  # noqa: F401
from test_ui_browser import AXE, axe, chromium, frame_with, page  # noqa: F401

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")

COMMAND = "Meta" if sys.platform == "darwin" else "Control"


@pytest.fixture
def interface(tmp_path: Path) -> Any:
    write_library(tmp_path / "storage", pages=30)
    with Interface(tmp_path / "storage", verify_every=0) as running:
        yield running


@pytest.fixture
def find(page: Any, interface: Interface) -> Callable[..., Any]:
    """Open the search with these words, when everything is in the index."""

    def search(q: str, **more: str) -> Any:
        from playwright.sync_api import expect

        page.goto(f"{interface.server.origin}/search?{urlencode({'q': q, **more})}")
        expect(page.get_by_text(re.compile("results?$|Nothing was found"))).to_be_visible()
        expect(page.get_by_text(re.compile("not in the search yet"))).to_have_count(0)
        return page

    return search


def facet(page: Any, name: str) -> Any:
    return page.locator(".facets section").filter(has=page.get_by_role("heading", name=name))


def test_fr_srch_02_from_words_to_the_place(page: Any, find: Any) -> None:
    from playwright.sync_api import expect

    page.get_by_role("link", name="Search", exact=True).click()
    expect(page.get_by_role("heading", name="Search")).to_be_focused()
    field = page.get_by_label("Words to find")
    field.fill("schooner -harbour")
    page.keyboard.press("Enter")
    expect(page.get_by_text("1 result")).to_be_visible()
    row = page.locator(".results > li")
    expect(row.locator("mark").first).to_have_text("schooner")
    row.get_by_role("link", name="The storm").click()
    expect(page.locator(".one-post")).to_contain_text("schooner")
    page.go_back()
    expect(field).to_have_value("schooner -harbour")
    expect(page.locator(".results > li")).to_have_count(1)
    assert page.title() == "schooner -harbour · Search · Maruvan"


def test_fr_srch_05_a_message_and_a_file(find: Any) -> None:
    from playwright.sync_api import expect

    page = find("type:comment", project=CHANNEL.replace("cap_", "prj_"))
    page.locator(".results > li h2 a").first.click()
    expect(page.locator(".message.target")).to_be_visible()
    page = find("type:pdf", collection="work")
    name = page.locator(".results > li h2 a").first.inner_text()
    page.locator(".results > li h2 a").first.click()
    expect(page.get_by_role("heading", name=name)).to_be_visible()


def test_fr_srch_05_an_entity_of_the_plain_pages(find: Any) -> None:
    page = find("harbour", sort="oldest")
    link = page.locator(".results > li h2 a").first
    name = link.inner_text()
    link.click()
    frame = frame_with(page, name)
    anchor = frame.evaluate("document.querySelector(':target')?.innerText ?? ''")
    assert name in anchor


@pytest.mark.skipif(replay_assets() is None, reason="needs maruvan-replay")
def test_fr_srch_05_a_page_of_a_web_copy(
    page: Any, interface: Interface, find: Any, website: str
) -> None:
    save(interface, website)
    find("keeper site:127.0.0.1").get_by_role("link", name="Keeper").click()
    assert frame_with(page, "Keeper").url.endswith("/keeper.html")


def test_fr_srch_04_the_facets(find: Any) -> None:
    from playwright.sync_api import expect

    page = find("storm")
    total = int(page.locator("[role=status]", has_text="results").inner_text().split()[0])
    facet(page, "Project").get_by_role("link", name="Pages").click()
    expect(page.get_by_text("30 results")).to_be_visible()
    chosen = facet(page, "Project").locator("[aria-current]")
    expect(chosen).to_contain_text("Pages")
    facet(page, "Year").get_by_role("link", name="2024").click()
    expect(page.get_by_text("6 results")).to_be_visible()
    expect(page.get_by_label("From")).to_have_value("2024-01-01")
    chosen.click()  # the same value again takes the filter out
    expect(chosen).to_have_count(0)
    page.get_by_role("link", name="Remove all filters").click()
    expect(page.get_by_text(f"{total} results")).to_be_visible()
    assert "since" not in page.url
    page.get_by_label("Order").select_option("oldest")
    expect(page.locator(".results time").first).to_contain_text("2020")
    page = find("storm", kind="folder")
    expect(page.get_by_text("Nothing was found with these filters.")).to_be_visible()
    expect(facet(page, "Kind").locator("[aria-current]")).to_contain_text("Folder")


def test_more_results_after_the_index_changed(find: Any, interface: Interface) -> None:
    from playwright.sync_api import expect

    page = find("harbour")
    rows = page.locator(".results > li")
    expect(rows).to_have_count(20)
    capture(interface.root, "new", [entity("1", "harbour", title="Harbour")])
    interface.searches.look()  # as after a capture; the event brings the new result
    expect(page.get_by_text("31 results")).to_be_visible()
    page.get_by_role("button", name="Show more").click()
    expect(rows).to_have_count(31)
    names = page.locator(".results h2").all_inner_texts()
    assert len(set(names)) == 31


def test_words_that_mean_nothing(find: Any, page: Any, interface: Interface) -> None:
    from playwright.sync_api import expect

    page.goto(f"{interface.server.origin}/search?q=type:poem")
    expect(page.get_by_role("alert")).to_contain_text("does not understand")
    page.get_by_label("Words to find").fill("nothing-has-this")
    page.get_by_role("button", name="Find", exact=True).click()
    expect(page.get_by_text("Nothing was found.")).to_be_visible()
    expect(page.get_by_role("alert")).to_have_count(0)


# --- the quick command (FR-UI-12) -------------------------------------------------------------


def test_fr_ui_12_find_from_any_screen(page: Any) -> None:
    from playwright.sync_api import expect

    expect(page.get_by_role("heading", name="Recent projects")).to_be_visible()
    page.keyboard.press(f"{COMMAND}+k")
    field = page.get_by_role("combobox", name="Add or find")
    expect(field).to_be_focused()
    options = page.get_by_role("dialog").get_by_role("option")
    expect(options).to_have_count(4)  # the projects, before anything is typed
    field.fill("storm")
    expect(options).to_have_text(["Find “storm”"])
    page.keyboard.press("Enter")
    expect(page.get_by_text(re.compile("results$"))).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    page.keyboard.press(f"{COMMAND}+k")
    field.fill("blo")
    expect(options).to_have_count(2)
    page.keyboard.press("ArrowDown")
    expect(options.nth(1)).to_have_attribute("aria-selected", "true")
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="Blog")).to_be_visible()
    page.keyboard.press(f"{COMMAND}+k")
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    page.get_by_role("button", name="Add or find").click()
    expect(field).to_be_focused()


def test_fr_ui_12_add_a_link(page: Any, website: str) -> None:
    from playwright.sync_api import expect

    page.get_by_role("link", name="Library").click()
    page.keyboard.press(f"{COMMAND}+k")
    page.keyboard.type(website)
    first = page.get_by_role("dialog").get_by_role("option").first
    expect(first).to_have_text(f"Add {website}")
    page.keyboard.press("Enter")
    expect(page.get_by_role("group", name="How to save it")).to_be_visible(timeout=30_000)
    expect(page.get_by_role("textbox", name="Link", exact=True)).to_have_value(website)


@pytest.mark.skipif(not AXE.is_file(), reason="needs the npm packages of ui/")
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_fr_ui_08_accessibility(find: Any, page: Any, scheme: str) -> None:
    page.emulate_media(color_scheme=scheme)
    find("storm", kind="page")
    assert axe(page) == []
    page.keyboard.press(f"{COMMAND}+k")
    page.keyboard.type("example.org")
    page.get_by_role("dialog").get_by_role("option").first.wait_for()
    assert axe(page) == []
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 360, "height": 740})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
