"""A list of links on the pages of ``maruvan serve``, in a real browser (FR-UI-01): from the
pasted lines to a project for each, one way for all and another for one, and what goes wrong."""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import trustme

import maruvan_core.detect as detect_module
import telegram_fixture as tg
from browser_fixture import browser_available
from http_server import serve
from maruvan_cli.serve import Interface
from maruvan_cli.serve import detections as detections_module
from maruvan_core.detect import ProbeContext, detect_each
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.project import load_project
from test_serve import ask, save
from test_ui_browser import SlowSite, _LocalTelegram, axe, chromium, interface, page, site
from tls_server import https_site

__all__ = ["chromium", "interface", "page", "site"]
pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def recognize(page: Any, *lines: str) -> Any:
    """Paste a list, and wait until all of it is recognized."""
    from playwright.sync_api import expect

    page.get_by_label("Link", exact=True).fill("\n".join(lines))
    page.get_by_role("button", name="Recognize", exact=True).click()
    table = page.get_by_role("table", name="Links")
    expect(table).to_be_visible(timeout=30_000)
    expect(table.get_by_text("Being recognized…")).to_have_count(0, timeout=30_000)
    return table


def project_of(tmp_path: Path, collection: str, name: str) -> dict[str, Any]:
    folder = tmp_path / "storage/collections" / collection / "projects" / name
    return load_project(folder / "project.yaml").data


def test_fr_ui_01_a_list_becomes_projects(
    page: Any, interface: Interface, site: SlowSite, base_url: str, tmp_path: Path
) -> None:
    from playwright.sync_api import expect

    site.go.set()
    table = recognize(
        page,
        "# the coast",
        site.url,
        f"{base_url}/file.bin",
        f"{base_url}/plain/data.csv",
        f"{base_url}/missing",
        "not a link",
    )
    expect(page.get_by_text("5 of 5 recognized")).to_be_visible()
    rows = table.locator("tbody").get_by_role("row")
    expect(rows).to_have_count(5)
    expect(rows.nth(0)).to_contain_text("Lighthouse")
    expect(rows.nth(0)).to_contain_text("The whole site")
    expect(rows.nth(3)).to_contain_text("The site answers that there is no such page")
    expect(rows.nth(4)).to_contain_text("This is not a link")
    expect(rows.nth(4).get_by_role("checkbox")).to_be_disabled()
    assert axe(page) == []

    # one way for all of them, and another one for a link
    page.get_by_role("group", name="For all links").get_by_label("How to save it").select_option(
        "As web pages and files only (WARC)"
    )
    page.get_by_label("Collection").fill("coast")
    ways = page.get_by_label("How to save: Lighthouse")
    ways.select_option("Website copy (browser crawl)")
    ways.select_option("Website copy (HTTP crawl)")
    page.get_by_role("checkbox", name="Save: data.csv").uncheck()
    page.get_by_role("button", name="Save selected: 2").click()

    expect(rows.nth(0)).to_contain_text("Project: Lighthouse", timeout=20_000)
    expect(rows.nth(1).get_by_role("link", name="file.bin")).to_be_visible()
    expect(page.get_by_role("button", name="Save selected: 0")).to_be_disabled()
    assert project_of(tmp_path, "coast", "lighthouse")["strategy"]["id"] == "web.site.http"
    options = project_of(tmp_path, "coast", "file-bin")["strategy"]["options"]
    assert options == {"payload_policy": "warc-only"}
    assert len(ask(interface, "GET", "/projects")[1]["projects"]) == 2

    # the list is still there after another screen, with what was chosen
    page.get_by_role("link", name=re.compile("^Jobs")).first.click()
    page.get_by_role("heading", name="Jobs", level=1).wait_for()
    page.go_back()
    expect(page.get_by_role("checkbox", name="Save: data.csv")).not_to_be_checked()
    page.reload()
    expect(rows.nth(1)).to_contain_text("Project: file.bin")


def test_fr_ui_01_one_link_on_its_card(page: Any, base_url: str, tmp_path: Path) -> None:
    from playwright.sync_api import expect

    table = recognize(page, f"{base_url}/file.bin", f"{base_url}/plain/data.csv")
    page.get_by_label("Collection").fill("papers")
    page.get_by_role("link", name="Settings: data.csv").click()
    expect(page.get_by_role("radio", name="File by URL")).to_be_checked()
    expect(page.get_by_label("Collection")).to_have_value("papers")
    page.get_by_role("link", name="Back to the list").click()
    expect(page.get_by_label("Collection")).to_have_value("papers")

    page.get_by_role("link", name="Settings: data.csv").click()
    page.get_by_label("Title").fill("The numbers")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(table.get_by_role("link", name="The numbers")).to_be_visible(timeout=20_000)
    expect(page.get_by_role("button", name="Save selected: 1")).to_be_enabled()
    assert project_of(tmp_path, "papers", "data-csv")["title"] == "The numbers"


def test_fr_ui_01_what_is_saved_already_waits(
    page: Any, interface: Interface, base_url: str
) -> None:
    from playwright.sync_api import expect

    save(interface, f"{base_url}/file.bin")
    table = recognize(page, f"{base_url}/file.bin", f"{base_url}/plain/data.csv")
    row = table.locator("tbody").get_by_role("row").first
    expect(row).to_contain_text("Saved already: file.bin")
    expect(row.get_by_role("checkbox")).not_to_be_checked()
    expect(page.get_by_role("button", name="Save selected: 1")).to_be_enabled()
    page.get_by_role("checkbox", name="Select all links").check()
    page.get_by_role("button", name="Save selected: 2").click()
    expect(row).to_contain_text("Project: file.bin", timeout=20_000)
    expect(page.get_by_role("button", name="Save selected: 0")).to_be_visible(timeout=20_000)
    names = {one["name"] for one in ask(interface, "GET", "/projects")[1]["projects"]}
    assert names == {"file-bin", "file-bin-2", "data-csv"}


def test_fr_ui_02_a_list_is_cancelled_and_recognized_again(
    page: Any, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    from playwright.sync_api import expect

    real, held = detect_module._detect, threading.Event()
    held.set()

    async def slow(value: str, **more: Any) -> dict[str, dict[str, Any]]:
        while held.is_set() and value.endswith(".csv"):
            await asyncio.sleep(0.02)
        return await real(value, **more)

    monkeypatch.setattr(detect_module, "_detect", slow)
    page.get_by_label("Link", exact=True).fill(f"{base_url}/file.bin\n{base_url}/plain/data.csv")
    # Enter makes a new line of a list; with Ctrl it sends the list
    page.keyboard.press("Enter")
    expect(page.get_by_label("Link", exact=True)).to_have_value(re.compile(r"\.csv\n$"))
    page.keyboard.press("Control+Enter")
    expect(page.get_by_text("1 of 2 recognized")).to_be_visible(timeout=20_000)
    page.get_by_role("button", name="Cancel", exact=True).click()
    expect(page.get_by_text("Recognition was cancelled.")).to_be_visible(timeout=20_000)
    held.clear()
    page.get_by_role("button", name="Recognize again: 1").click()
    expect(page.get_by_role("checkbox", name="Save: data.csv")).to_be_checked(timeout=20_000)


def test_fr_ui_10_a_list_that_is_too_long(page: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from playwright.sync_api import expect

    monkeypatch.setattr(detections_module, "MAX_LINKS", 1)
    page.get_by_label("Link", exact=True).fill("a.example\nb.example")
    page.get_by_role("button", name="Recognize", exact=True).click()
    expect(page.get_by_role("alert")).to_contain_text("Too many links")
    page.get_by_role("alert").get_by_text("Details", exact=True).click()
    expect(page.get_by_role("alert")).to_contain_text("2 links: a list has at most 1")


def test_fr_ui_12_a_list_in_the_quick_window(page: Any, base_url: str) -> None:
    from playwright.sync_api import expect

    page.keyboard.press("ControlOrMeta+k")
    field = page.get_by_role("combobox", name="Add or find")
    field.evaluate(
        """(field, text) => {
            const data = new DataTransfer();
            data.setData("text/plain", text);
            field.dispatchEvent(new ClipboardEvent("paste",
                {clipboardData: data, bubbles: true, cancelable: true}));
        }""",
        f"{base_url}/file.bin\n{base_url}/plain/data.csv\n",
    )
    actions = page.get_by_role("listbox", name="What to do").get_by_role("option")
    expect(actions).to_have_text(["Recognize the links: 2"])
    page.keyboard.press("Enter")
    expect(page.get_by_text("2 of 2 recognized")).to_be_visible(timeout=20_000)


def test_fr_ui_10_a_certificate_in_a_list(page: Any, base_url: str) -> None:
    from playwright.sync_api import expect

    authority = trustme.CA()
    with https_site(authority.issue_cert("127.0.0.1")) as url:
        table = recognize(page, f"{url}/", f"{base_url}/file.bin")
        row = table.locator("tbody").get_by_role("row").first
        expect(row).to_contain_text("The certificate of the site is not valid")
        row.get_by_role("link", name="What to do").click()
        page.get_by_role("button", name="Recognize without the check").click()
        expect(page.get_by_role("radio", name="Website copy (HTTP crawl)")).to_be_checked(
            timeout=20_000
        )
        page.get_by_role("link", name="Back to the list").click()
        expect(row).to_contain_text("Will be saved without checking the certificate")
        expect(row.get_by_role("checkbox")).to_be_checked()


class _WithoutPreview(_LocalTelegram):
    """A channel that only an account can read."""

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        (found,) = await super().probe(url, ctx)
        return [found.model_copy(update={"attributes": {"username": tg.CHANNEL, "preview": False}})]


def test_fr_ui_03_a_way_in_a_list_that_needs_a_login(
    page: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    monkeypatch.setattr(_LocalTelegram, "address", f"https://t.me/{tg.CHANNEL}")
    monkeypatch.setattr(
        detections_module, "detect_each", partial(detect_each, detectors=[_WithoutPreview])
    )
    with serve() as url:
        table = recognize(page, f"{url}/{tg.CHANNEL}", f"{url}/file.bin")
    first, second = table.locator("tbody").get_by_role("row").all()
    expect(first).to_contain_text("needs a login, which is set up in the terminal")
    expect(first).to_contain_text("Cannot be saved this way")
    expect(first.get_by_role("checkbox")).to_be_disabled()
    expect(second).to_contain_text("Nothing to save was found here")
