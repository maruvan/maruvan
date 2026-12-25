"""The search over the whole storage in the pages of ``maruvan serve``, and the quick command, in
a real browser (FR-SRCH-02, FR-SRCH-04, FR-SRCH-05, FR-UI-12, ADR-0045)."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from browser_fixture import browser_available
from channel_fixture import write_capture
from documents_fixture import document, pdf
from library_fixture import CHANNEL, write_library
from maruvan_cli.serve import Interface
from maruvan_core.viewer import replay_assets
from papers_site import save_papers
from search_fixture import capture, entity
from test_serve import ask, save, website  # noqa: F401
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
        expect(page.get_by_text(re.compile("is still reading"))).to_have_count(0)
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


def test_fr_srch_05_a_pdf_opens_at_the_page(page: Any, interface: Interface, find: Any) -> None:
    from playwright.sync_api import expect

    documents = {
        "charter.pdf": pdf("The charter", "Of the keepers", "The dues of a keeper"),
        "rules.txt": b"Rules of the harbour",
    }
    write_capture(
        interface.root,
        {f"data/files/{name}": data for name, data in documents.items()},
        [document(name, data, id=f"ent_{name[:5]}") for name, data in documents.items()],
        url="https://cloud.example.org/s/papers",
        resource_type="cloud.nextcloud",
        strategy="cloud.nextcloud.public",
        name="papers",
        number=15,
    )
    interface.searches.look()
    find("charter")
    row = page.locator(".results > li")
    expect(row).to_have_count(1)
    find("dues")
    expect(row).to_contain_text("page 3")
    expect(row.locator("mark")).to_have_text("dues")
    row.get_by_role("link", name="charter.pdf").click()
    expect(page.get_by_role("heading", name="charter.pdf")).to_be_visible()
    assert parse_qs(urlsplit(page.url).query)["page"] == ["3"]
    frame = page.locator(".one-file iframe")
    if page.evaluate("navigator.pdfViewerEnabled"):
        assert "#page=3&" in str(frame.get_attribute("src"))
    # the next file of the folder has no such page
    page.get_by_role("link", name="Next").click()
    expect(page.get_by_role("heading", name="rules.txt")).to_be_visible()
    assert "page=" not in page.url


def test_fr_srch_05_a_pdf_of_a_website_opens_at_the_page(
    page: Any, interface: Interface, find: Any, tmp_path: Path
) -> None:
    """Its content is only in a WARC record (ADR-0047)."""
    from playwright.sync_api import expect

    with ThreadPoolExecutor(1) as pool:  # Playwright has the event loop of this thread
        pool.submit(save_papers, tmp_path).result()
    interface.searches.look()
    row = find("dues").locator(".results > li")
    expect(row).to_have_count(2)
    expect(row.first).to_contain_text("page 3")
    page.get_by_role("link", name="charter-2.pdf").click()
    expect(page.get_by_role("heading", name="charter-2.pdf")).to_be_visible()
    if page.evaluate("navigator.pdfViewerEnabled"):
        frame = page.locator(".one-file iframe")
        assert "#page=3&" in str(frame.get_attribute("src"))
    expect(page.get_by_role("link", name="Download")).to_be_visible()
    # the site has its documents in folders, and still opens as a site
    mode = page.get_by_label("Show as")
    expect(mode).to_have_value("files")
    expect(page.locator(".path li")).to_have_text(
        [re.compile(r"127\.0\.0\.1"), "old", "charter-2.pdf"]
    )
    expect(page.locator(".tree").get_by_role("link", name="old")).to_be_visible()
    page.locator(".path a").first.click()
    expect(page.get_by_role("link", name="README")).to_be_visible()
    page.get_by_role("link", name="README").click()
    expect(page.locator(".one-file")).to_contain_text("Where the foghorn is kept")
    page.get_by_role("link", name="Open the WARC record").click()
    expect(page.get_by_text("Where the foghorn is kept")).to_be_visible()


def test_the_search_says_that_documents_are_not_read_yet(
    page: Any, interface: Interface, find: Any
) -> None:
    from playwright.sync_api import expect

    find("storm")
    note = page.get_by_text("Maruvan is still reading 2 documents")
    expect(note).to_have_count(0)
    interface.hub.emit("search.updated", {"pending": 0, "unread_documents": 2, "ready": False})
    expect(note).to_be_visible()
    interface.hub.emit("search.updated", {"pending": 0, "unread_documents": 0, "ready": True})
    expect(note).to_have_count(0)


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


def test_fr_ui_05_a_change_during_the_first_answer(
    page: Any, find: Any, interface: Interface
) -> None:
    """The index gets a capture while the first answer, made before it, is on its way."""
    from playwright.sync_api import expect

    find("harbour")
    held: list[Any] = []
    page.route("**/api/v1/search?*", lambda route: held.append(route), times=1)
    page.goto(f"{interface.server.origin}/search?q=harbour")
    while not held:
        page.wait_for_timeout(50)
    old = held[0].fetch()
    capture(interface.root, "new", [entity("1", "harbour", title="Harbour")])
    interface.searches.look()
    while ask(interface, "GET", "/search?q=harbour")[1]["total"] == old.json()["total"]:
        page.wait_for_timeout(50)
    page.wait_for_timeout(500)  # the event is in the page before the answer
    held[0].fulfill(response=old)
    expect(page.get_by_text("31 results")).to_be_visible()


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
