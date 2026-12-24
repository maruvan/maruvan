"""The files of a capture in the pages of ``maruvan serve``, in a real browser (FR-VIEW-04,
FR-VIEW-05, FR-VIEW-60, FR-VIEW-61, ADR-0044)."""

# ruff: noqa: F811 -- the fixtures of the other file are parameters here

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import pytest

from browser_fixture import browser_available
from channel_fixture import CAPTURE, PROJECT
from folder_fixture import Folder
from maruvan_cli.serve import Interface
from package_fixture import FILM, LOG, NOTES, SITE, WARC, Package
from test_serve import ask
from test_ui_browser import AXE, axe, chromium, interface, page  # noqa: F401

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")


@pytest.fixture(scope="module")
def made() -> Package:
    return Package(300)


@pytest.fixture
def go(page: Any, interface: Interface, made: Package) -> Callable[..., None]:
    """Opens the files of a capture at an address."""
    made.write(interface.root)

    def open_at(**query: str) -> None:
        where = urlencode({"tab": "package", **query})
        page.goto(f"{interface.server.origin}/projects/{PROJECT}?{where}")

    return open_at


def test_fr_view_60_the_files_of_a_capture(page: Any, interface: Interface, made: Package) -> None:
    from playwright.sync_api import expect

    made.write(interface.root)
    page.get_by_role("link", name="Library").click()
    page.get_by_role("link", name="Lighthouse").click()
    page.get_by_role("tab", name="Capture files").click()
    files = page.get_by_role("group", name="All files")
    expect(files.get_by_role("listitem")).to_have_count(6)
    expect(files.get_by_role("listitem").filter(has_text="bagit.txt")).to_contain_text("BagIt file")
    expect(page.get_by_text(re.compile(r"^10 files, "))).to_be_visible()
    page.get_by_role("link", name="About the capture").first.click()
    content = page.get_by_role("region", name="The content of maruvan.json")
    expect(content).to_contain_text(f'"capture_id": "{CAPTURE}"')
    expect(page.get_by_text("the same as in the manifest")).to_be_visible()
    # each tab has its own things in the address
    page.get_by_role("tab", name="Details").click()
    assert "item=" not in page.url
    page.go_back()
    expect(content).to_be_visible()


def test_fr_view_60_a_changed_file_is_marked(
    page: Any, go: Callable[..., None], interface: Interface
) -> None:
    from playwright.sync_api import expect

    capture = next(interface.root.glob("collections/*/projects/*/captures/*"))
    (capture / NOTES).write_bytes(b"other words")
    (capture / "data/raw/late.txt").write_text("came later")
    go(item="data/raw")
    rows = page.get_by_role("group", name="raw").get_by_role("listitem")
    expect(rows.filter(has_text="late.txt")).to_contain_text("not in the manifest")
    expect(rows.filter(has_text="notes.md")).to_contain_text("checksum differs")
    page.get_by_role("link", name=re.compile("notes.md")).click()
    expect(page.get_by_text("This is not the file that was saved")).to_be_visible()


def test_fr_view_60_the_job_log(page: Any, go: Callable[..., None]) -> None:
    from playwright.sync_api import expect

    go()
    page.get_by_role("link", name="Job log").click()
    lines = page.get_by_role("group", name="Job log").get_by_role("listitem")
    expect(lines).to_have_count(5)
    expect(lines.first).to_contain_text("crawling the lighthouse")
    show = page.get_by_label("Show")
    show.select_option("problems")
    expect(lines).to_have_count(2)
    expect(lines.last).to_contain_text("status: 403")
    show.select_option("all")
    expect(page.get_by_text("done: 3 · total: 300")).to_be_visible()
    page.go_back()
    expect(show).to_have_value("problems")


def test_fr_view_61_records_and_one_of_them(
    page: Any, go: Callable[..., None], made: Package
) -> None:
    from playwright.sync_api import expect

    go(item=WARC)
    records = page.get_by_role("group", name="WARC records")
    expect(page.get_by_text(f"{made.count} records")).to_be_visible()
    records.get_by_role("listitem").filter(has_text="Response").first.get_by_role("link").click()
    expect(page.get_by_role("heading", name=f"{SITE}/", exact=True)).to_be_visible()
    # the source of the page, which runs nothing
    expect(page.locator(".content pre")).to_contain_text("<script>alert(1)</script>")
    expect(page.locator(".content script")).to_have_count(0)
    expect(page.get_by_text("Set-Cookie")).to_have_count(2)
    page.get_by_role("link", name="Request GET").click()
    expect(page.get_by_text("GET / HTTP/1.1")).to_be_visible()
    page.get_by_role("link", name="Next").click()
    expect(page.locator(".content pre")).to_have_text('{\n  "b": [\n    "о"\n  ]\n}')
    page.get_by_role("link", name="All records").click()
    expect(records.locator(":focus")).to_contain_text("/api?q=")


def test_fr_view_05_back_returns_to_the_place_among_the_records(
    page: Any, go: Callable[..., None]
) -> None:
    from playwright.sync_api import expect

    go(item=WARC)
    records = page.get_by_role("group", name="WARC records")
    records.wait_for()
    for _ in range(12):
        records.evaluate("(list) => list.scrollBy(0, 3000)")
        page.wait_for_timeout(60)
    row = records.get_by_role("listitem").filter(has_text="/plain/27").first.get_by_role("link")
    name = row.locator(".name").inner_text()
    row.click()
    expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()
    page.go_back()
    expect(records.get_by_text(name, exact=True)).to_be_in_viewport()


def test_fr_view_61_records_are_found(page: Any, go: Callable[..., None]) -> None:
    from playwright.sync_api import expect

    go(item=WARC)
    page.get_by_label("Search by address").fill("маяк")
    rows = page.get_by_role("group", name="WARC records").get_by_role("listitem")
    expect(rows).to_have_count(1)
    page.get_by_label("Search by address").fill("")
    page.get_by_label("Record type").select_option("revisit")
    expect(rows).to_have_count(1)
    rows.first.get_by_role("link").click()
    page.locator(".note").get_by_role("link", name=f"{SITE}/").click()
    expect(page.locator(".content pre")).to_contain_text("Огонь горит")
    go(item=WARC, kind="metadata")
    rows.first.get_by_role("link").click()
    page.get_by_role("link", name=FILM).click()  # the content that is a file of its own
    expect(page.get_by_role("heading", name="film.bin")).to_be_visible()
    assert "record=" not in page.url and "kind=" not in page.url
    go(item=WARC, record="urn:uuid:nothing")
    expect(page.get_by_text("The file does not have this record.")).to_be_visible()


def test_fr_view_61_contents_are_shown_and_downloaded(
    page: Any, go: Callable[..., None], made: Package
) -> None:
    from playwright.sync_api import expect

    go(item=WARC, record=made.ids["picture"])
    picture = page.locator(".shown img")
    expect(picture).to_have_js_property("naturalWidth", 32)
    with page.expect_download() as started:
        page.get_by_role("link", name="Download the content").click()
    assert started.value.suggested_filename == "_lamp.png"
    go(item=WARC, record=made.ids["program"])
    expect(page.get_by_text("This file can run on your computer.")).to_be_visible()
    go(item=WARC, record=made.ids["hostile"])
    expect(page.get_by_role("heading", name="javascript:alert(1)")).to_be_visible()
    assert page.locator("a[href^='javascript']").count() == 0


def test_a_damaged_warc_file_says_so(
    page: Any, go: Callable[..., None], interface: Interface
) -> None:
    from playwright.sync_api import expect

    capture = next(interface.root.glob("collections/*/projects/*/captures/*"))
    source = capture / WARC
    source.write_bytes(source.read_bytes()[:-3000])
    go(item=WARC)
    expect(page.get_by_text("The WARC file is damaged or ends too early.")).to_be_visible()
    expect(page.get_by_role("group", name="WARC records").get_by_role("link").first).to_be_visible()


def test_fr_view_32_a_file_leads_to_its_place_in_the_package(
    page: Any, interface: Interface
) -> None:
    from playwright.sync_api import expect

    Folder().write(interface.root)
    address = f"{interface.server.origin}/projects/{PROJECT}"
    page.goto(f"{address}?item=ent_docs_same.txt&sort=size")
    page.get_by_role("link", name="data/files/docs/same.txt").click()
    expect(page.get_by_role("tab", name="Capture files")).to_have_attribute("aria-selected", "true")
    expect(page.get_by_role("region", name="The content of same.txt")).to_be_visible()
    assert "sort=" not in page.url
    page.get_by_role("tab", name="View").click()
    expect(page.get_by_role("group", name="Archive")).to_be_visible()


@pytest.mark.skipif(not AXE.is_file(), reason="axe-core is not installed: npm ci in ui/")
@pytest.mark.parametrize(("language", "theme"), [("en", "light"), ("ru", "dark")])
def test_nfr_a11y_01_the_files_of_a_capture(
    page: Any,
    go: Callable[..., None],
    interface: Interface,
    made: Package,
    language: str,
    theme: str,
) -> None:
    ask(interface, "POST", "/preferences", {"language": language, "theme": theme})
    for query, ready in (
        ({}, ".lines .name"),
        ({"item": "maruvan.json"}, ".content pre"),
        ({"item": LOG}, ".events .badge"),
        ({"item": WARC}, ".records .name"),
        ({"item": WARC, "record": made.ids["page"]}, ".content pre"),
        ({"item": WARC, "record": made.ids["revisit"]}, ".one-file .note"),
    ):
        go(**query)
        page.locator(ready).first.wait_for()
        assert axe(page) == [], query


def test_nfr_a11y_01_the_files_of_a_capture_fit_a_phone(
    page: Any, go: Callable[..., None], made: Package
) -> None:
    page.set_viewport_size({"width": 360, "height": 740})
    for query, ready in (
        ({}, ".lines .name"),
        ({"item": LOG}, ".events"),
        ({"item": WARC}, ".records"),
        ({"item": WARC, "record": made.ids["page"]}, ".one-file dl"),
    ):
        go(**query)
        page.locator(ready).first.wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), query
