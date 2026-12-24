"""Folders and files in the pages of ``maruvan serve``, in a real browser (FR-VIEW-05,
FR-VIEW-06, FR-VIEW-30 to FR-VIEW-33, ADR-0042)."""

# ruff: noqa: F811 -- the fixtures of the other file are parameters here

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest

from browser_fixture import browser_available
from channel_fixture import PROJECT
from folder_fixture import Folder
from maruvan_cli.serve import Interface
from test_serve import ask
from test_ui_browser import AXE, axe, chromium, interface, page  # noqa: F401

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")


@pytest.fixture
def folder(page: Any, interface: Interface) -> Any:
    """The page of a project with a shared folder."""
    Folder(300).write(interface.root)
    page.get_by_role("link", name="Library").click()
    page.get_by_role("link", name="Lighthouse").click()
    page.get_by_role("group", name="Archive").wait_for()
    return page


@pytest.fixture
def go(folder: Any, interface: Interface) -> Callable[[str], None]:
    return lambda query: folder.goto(f"{interface.server.origin}/projects/{PROJECT}?{query}")


def names(page: Any) -> list[str]:
    """What the list shows, without the folders of a search."""
    found = page.locator(".stream .name").all_inner_texts()
    return [name.split("\n")[0] for name in found]


def test_fr_view_30_folders_list_and_path(folder: Any) -> None:
    from playwright.sync_api import expect

    assert names(folder) == ["deep", "docs", "Many", "photos", "README.md"]
    tree = folder.get_by_role("navigation", name="Folders")
    path = folder.get_by_role("navigation", name="Where you are")
    tree.get_by_role("button", name="Folders in deep").click()
    tree.get_by_role("link", name="deeper").click()
    expect(path).to_have_text(re.compile(r"Archive\s*deep\s*deeper"))
    expect(tree.get_by_role("link", name="deeper")).to_have_attribute("aria-current", "true")
    expect(tree.get_by_role("link", name="deepest")).to_be_visible()  # the way opens itself
    folder.get_by_role("group", name="deeper").get_by_role("link").first.click()
    folder.get_by_role("group", name="deepest").get_by_role("link").first.click()
    expect(folder.get_by_role("heading", name="treasure.txt")).to_be_visible()
    path.get_by_role("link", name="Archive").click()
    expect(folder.get_by_role("group", name="Archive")).to_be_visible()


def test_fr_view_30_order_and_tiles(folder: Any, go: Callable[[str], None]) -> None:
    from playwright.sync_api import expect

    go("item=ent_photos")
    expect(folder.locator(".stream .name").first).to_have_text("drawing.svg")
    assert names(folder)[2:5] == ["photo 1.png", "photo 2.png", "photo 10.png"]
    folder.get_by_label("Sort by").select_option("date")
    expect(folder.locator(".stream .name").first).to_have_text("photo 1.png")
    folder.get_by_role("button", name="Reverse order").click()
    expect(folder.locator(".stream .name").first).to_have_text("horn.wav")
    tiles = folder.get_by_role("button", name="Tiles")
    tiles.click()
    expect(tiles).to_have_attribute("aria-pressed", "true")
    pictures = folder.locator(".tiles img")
    expect(pictures).to_have_count(4)
    expect(pictures.first).to_have_js_property("complete", True)
    # the order stays with the folder that is opened next, and with a new page
    folder.reload()
    expect(folder.locator(".stream .name").first).to_have_text("horn.wav")


def test_fr_view_05_back_returns_to_the_place_in_the_list(
    folder: Any, go: Callable[[str], None]
) -> None:
    from playwright.sync_api import expect

    go("item=ent_many&at=150")
    here = folder.get_by_role("link", name=re.compile(r"record 150\.txt"))
    expect(here).to_be_in_viewport()
    later = folder.get_by_role("link", name=re.compile(r"record 155\.txt"))
    later.click()
    expect(folder.get_by_role("heading", name="record 155.txt")).to_be_visible()
    folder.get_by_role("link", name="Next", exact=True).click()
    expect(folder.get_by_role("heading", name="record 156.txt")).to_be_visible()
    # the path opens the folder where the file is
    folder.get_by_role("navigation", name="Where you are").get_by_role("link", name="Many").click()
    expect(folder.get_by_role("link", name=re.compile(r"record 156\.txt"))).to_be_in_viewport()
    for _ in range(3):
        folder.go_back()
    expect(later).to_be_in_viewport()


def test_fr_view_30_search_by_name(folder: Any) -> None:
    from playwright.sync_api import expect

    folder.get_by_label("Search by name in all folders").fill("txt treas")
    found = folder.get_by_role("group", name="What was found")
    expect(found.get_by_role("link")).to_have_count(1)
    expect(found).to_contain_text("Archive / deep / deeper / deepest")
    expect(folder.get_by_text("Found: 1")).to_be_visible()
    found.get_by_role("link").click()
    expect(folder.get_by_role("heading", name="treasure.txt")).to_be_visible()
    folder.go_back()
    expect(found).to_be_visible()
    folder.get_by_label("Search by name in all folders").fill("nothing like it")
    expect(folder.get_by_text("No name matches.")).to_be_visible()


def test_fr_view_31_previews(folder: Any, go: Callable[[str], None]) -> None:
    from playwright.sync_api import expect

    go("item=ent_photos_photo_2.png")
    expect(folder.get_by_role("img", name="photo 2.png")).to_have_js_property("naturalWidth", 64)
    go("item=ent_photos_horn.wav")
    sound = folder.locator("audio")
    expect(sound).to_have_js_property("duration", 1)
    expect(sound).to_have_attribute("aria-label", "horn.wav")
    go("item=ent_docs_log.txt")
    expect(folder.get_by_role("region", name="The content of log.txt")).to_contain_text("маяка")
    go("item=ent_docs_long.log")
    expect(folder.get_by_text("Only the first 52")).to_be_visible()
    go("item=ent_docs_parts.csv")
    expect(folder.get_by_role("columnheader", name="about; more")).to_be_visible()
    expect(folder.get_by_role("cell", name='brass, "heavy"')).to_be_visible()
    go("item=ent_docs_blob.xyz")
    expect(folder.get_by_text("There is no preview for this type of file.")).to_be_visible()


def test_fr_view_31_pdf_in_the_viewer_of_the_browser(
    folder: Any, go: Callable[[str], None], interface: Interface
) -> None:
    from playwright.sync_api import expect

    go("item=ent_docs_report.pdf")
    expect(folder.get_by_role("heading", name="report.pdf")).to_be_visible()
    if folder.evaluate("navigator.pdfViewerEnabled"):
        frame = folder.locator("iframe[title='report.pdf']")
        expect(frame).to_be_visible()
        address = str(frame.get_attribute("src"))
        assert address.startswith(interface.files.base_url)
    else:  # a browser without one offers the file
        expect(folder.get_by_text("There is no preview for this type of file.")).to_be_visible()


def test_nfr_sec_02_a_markdown_document_runs_nothing(
    folder: Any, go: Callable[[str], None]
) -> None:
    from playwright.sync_api import expect

    asked: list[str] = []
    folder.on("request", lambda request: asked.append(request.url))
    folder.on("dialog", lambda dialog: pytest.fail(dialog.message))
    go("item=ent_root_README.md")
    document = folder.locator(".document")
    expect(document.get_by_role("heading", name="Lighthouse archive")).to_be_visible()
    expect(document.locator("img")).to_have_count(1)
    expect(document.locator("img")).to_have_js_property("naturalWidth", 64)
    expect(document.get_by_role("link", name="tracker")).to_have_attribute(
        "href", "https://evil.example/track.png"
    )
    assert not [url for url in asked if "evil.example" in url]
    # a link between the files stays in the capture
    document.get_by_role("link", name="the log").click()
    expect(folder.get_by_role("heading", name="log.txt")).to_be_visible()


def test_fr_view_32_what_is_known_of_a_file(folder: Any, go: Callable[[str], None]) -> None:
    from playwright.sync_api import expect

    go("item=ent_docs_changed.txt")
    expect(folder.get_by_text("The checksum of the saved file is not the one")).to_be_visible()
    about = folder.locator(".one-file dl")
    expect(about).to_contain_text("10 B (10 bytes)")
    expect(about).to_contain_text("12 B (12 bytes)")
    expect(about).to_contain_text("MD5 from the source")
    expect(about).to_contain_text("Keeper")
    expect(about).to_contain_text("data/files/docs/changed.txt")
    go("item=ent_docs_huge.zip")
    expect(folder.get_by_text("but it was not saved (")).to_be_visible()
    expect(folder.get_by_role("link", name="Download")).to_have_count(0)
    go("item=ent_docs_Plan")
    folder.get_by_role("link", name="Plan.txt").click()
    expect(folder.get_by_role("region", name="The content of Plan.txt")).to_have_text("The plan\n")
    go("item=ent_nothing")
    expect(folder.get_by_text("The capture does not have this file.")).to_be_visible()


def test_fr_view_33_a_program_is_downloaded_after_a_warning(
    folder: Any, go: Callable[[str], None]
) -> None:
    from playwright.sync_api import expect

    go("item=ent_docs_setup.exe")
    expect(folder.get_by_text("This file can run on your computer.")).to_be_visible()
    with folder.expect_download() as started:
        folder.get_by_role("link", name="Download").click()
    assert started.value.suggested_filename == "setup.exe"
    expect(folder.get_by_role("heading", name="setup.exe")).to_be_visible()
    # a picture, which a browser would show, is downloaded too
    go("item=ent_photos_photo_2.png")
    with folder.expect_download() as started:
        folder.get_by_role("link", name="Download").click()
    assert started.value.suggested_filename == "photo 2.png"


def test_a_capture_of_one_file_opens_it(page: Any, interface: Interface) -> None:
    from playwright.sync_api import expect

    one = Folder()
    one.entities, one.files = [], {}
    one.file(None, "only.txt", b"alone\n", "text/plain")
    one.write(interface.root)
    page.get_by_role("link", name="Library").click()
    page.get_by_role("link", name="Lighthouse").click()
    expect(page.get_by_role("region", name="The content of only.txt")).to_have_text("alone\n")
    expect(page.get_by_role("navigation", name="Folders")).to_have_count(0)
    expect(page.get_by_label("Search by name in all folders")).to_have_count(0)


@pytest.mark.skipif(not AXE.is_file(), reason="axe-core is not installed: npm ci in ui/")
@pytest.mark.parametrize(("language", "theme"), [("en", "light"), ("ru", "dark")])
def test_nfr_a11y_01_the_file_manager(
    folder: Any, go: Callable[[str], None], interface: Interface, language: str, theme: str
) -> None:
    ask(interface, "POST", "/preferences", {"language": language, "theme": theme})
    for query, ready in (
        ("item=ent_docs", ".lines .marks"),
        ("item=ent_photos&show=tiles", ".tiles img"),
        ("q=plan", ".lines .name"),
        ("item=ent_root_README.md", ".document img"),
        ("item=ent_docs_parts.csv", ".cells"),
        ("item=ent_docs_changed.txt", ".content pre"),
    ):
        go(query)
        folder.locator(ready).first.wait_for()
        assert axe(folder) == [], query


def test_nfr_a11y_01_files_fit_a_phone(folder: Any, go: Callable[[str], None]) -> None:
    folder.set_viewport_size({"width": 360, "height": 740})
    for query, ready in (
        ("item=ent_docs", ".lines"),
        ("item=ent_photos&show=tiles", ".tiles"),
        ("item=ent_docs_changed.txt", ".one-file dl"),
        ("item=ent_root_README.md", ".document"),
    ):
        go(query)
        folder.locator(ready).first.wait_for()
        assert folder.evaluate("document.documentElement.scrollWidth <= innerWidth"), query
