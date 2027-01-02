"""Files that are dropped on the pages of ``maruvan serve``, in a real browser (FR-UI-14)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from browser_fixture import browser_available
from http_server import serve
from maruvan_cli.serve import Interface
from maruvan_cli.serve import uploads as uploads_module
from maruvan_core.project import load_project
from test_package_import import Computer
from test_serve import ask, finished
from test_serve_uploads import nothing_left
from test_ui_browser import axe, chromium, interface, page
from warc_fixture import write_wacz, write_warc

__all__ = ["chromium", "interface", "page"]
pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def drag(page: Any, *kinds: str, files: list[Path]) -> None:
    """Drag files from outside the browser, as the system tells it."""
    session = page.context.new_cdp_session(page)
    data = {"items": [], "files": [str(one) for one in files], "dragOperationsMask": 1}
    for kind in kinds:
        event = {"type": kind, "x": 300, "y": 300, "data": data}
        session.send("Input.dispatchDragEvent", event)
    session.detach()


def drop(page: Any, *files: Path) -> None:
    drag(page, "dragEnter", "dragOver", "drop", files=list(files))


def test_fr_ui_14_lists_of_links_go_into_the_field(
    page: Any, tmp_path: Path, base_url: str
) -> None:
    from playwright.sync_api import expect

    (tmp_path / "a.txt").write_text(f"# two\n{base_url}/file.bin\n{base_url}/plain/data.csv\n")
    (tmp_path / "b.csv").write_text(f"title,url\nx,{base_url}/file.bin\ny,{base_url}/missing\n")
    page.get_by_role("link", name="Library").click()
    drag(page, "dragEnter", "dragOver", files=[tmp_path / "a.txt"])
    expect(page.get_by_text("Drop the files here")).to_be_visible()
    expect(page.get_by_text("Drop the files here")).to_have_count(0)  # the drag fell silent
    drag(page, "dragEnter", "dragOver", files=[tmp_path / "a.txt"])
    expect(page.get_by_text("Drop the files here")).to_be_visible()
    page.evaluate("() => dispatchEvent(new DragEvent('dragleave'))")  # it left the window
    expect(page.get_by_text("Drop the files here")).to_have_count(0, timeout=1000)
    drop(page, tmp_path / "a.txt", tmp_path / "b.csv")  # on any screen
    field = page.get_by_label("Link", exact=True)
    links = [f"{base_url}/file.bin", f"{base_url}/plain/data.csv", f"{base_url}/missing"]
    expect(field).to_have_value("\n".join(links))
    expect(field).to_be_focused()
    expect(page.get_by_text("3 links from a.txt, b.csv are in the field.")).to_be_visible()
    # the next list goes behind them, and nothing is asked before the button
    (tmp_path / "c.txt").write_text(f"{base_url}/more\n")
    drop(page, tmp_path / "c.txt")
    expect(field).to_have_value("\n".join([*links, f"{base_url}/more"]))
    assert axe(page) == []
    page.get_by_role("button", name="Recognize", exact=True).click()
    table = page.get_by_role("table", name="Links")
    expect(table.locator("tbody").get_by_role("row")).to_have_count(4, timeout=30_000)
    expect(page.get_by_text("links from")).to_have_count(0)
    # these links are used: another list takes their place
    drop(page, tmp_path / "c.txt")
    expect(field).to_have_value(f"{base_url}/more")


def test_fr_ui_14_web_archives_and_packages(
    page: Any, interface: Interface, tmp_path: Path, base_url: str
) -> None:
    from playwright.sync_api import expect

    with ThreadPoolExecutor() as other:  # a capture needs an event loop of its own
        package = other.submit(Computer, tmp_path / "other", f"{base_url}/file.bin").result().zip
    write_wacz(tmp_path / "Lake 2019.wacz")
    write_warc(tmp_path / "old.warc.gz")
    (tmp_path / "film.mp4").write_bytes(b"x")
    drop(page, tmp_path / "Lake 2019.wacz", tmp_path / "film.mp4")
    card = page.get_by_role("region", name="Files to import")
    expect(card.get_by_text("web archive ·")).to_be_visible()
    expect(card.get_by_text("Maruvan does not take this file here")).to_be_visible()
    expect(card.get_by_text("A project for each file")).to_have_count(0)
    drop(page, package, tmp_path / "old.warc.gz")
    expect(card.get_by_text("package of Maruvan ·")).to_be_visible()
    expect(card.get_by_role("listitem")).to_have_count(3)  # the film was seen
    expect(card.get_by_role("radio", name="A project for each file")).to_be_checked()
    assert axe(page) == []
    card.get_by_role("button", name="Leave out old.warc.gz").click()
    expect(card.get_by_role("listitem")).to_have_count(2)
    card.get_by_role("button", name="Import", exact=True).click()

    done = page.get_by_role("region", name="Import finished")
    expect(done).to_be_visible(timeout=30_000)
    expect(done.get_by_text("2 of 2 done")).to_be_visible()
    expect(done.get_by_text("The project is made, and its capture is in the queue")).to_be_visible()
    expect(done.get_by_text("Imported as a new project")).to_be_visible()
    assert axe(page) == []
    (job,) = ask(interface, "GET", "/jobs")[1]["jobs"]
    assert finished(interface, job["job_id"])["state"] == "completed"
    storage = tmp_path / "storage"
    assert nothing_left(storage)

    # a project whose file is used up cannot be saved again, and says why
    done.get_by_role("link", name="Herons of the lake").click()
    expect(page.get_by_text("This project was made from Lake 2019.wacz")).to_be_visible()
    expect(page.get_by_role("button", name="Save again")).to_have_count(0)
    expect(page.get_by_role("button", name="Save by a schedule")).to_have_count(0)
    page.get_by_role("link", name="Save", exact=True).click()
    done.get_by_role("link", name="Annual report").click()
    expect(page.get_by_role("button", name="Save again", exact=True)).to_be_visible()
    page.get_by_role("link", name="Save", exact=True).click()
    done.get_by_role("button", name="Close").click()
    expect(done).to_have_count(0)


def test_fr_ui_08_files_are_chosen_with_the_keyboard(
    page: Any, interface: Interface, tmp_path: Path
) -> None:
    from playwright.sync_api import expect

    for number in range(2):
        write_warc(tmp_path / f"crawl-{number}.warc.gz")
    button = page.get_by_role("button", name="Choose files…")
    button.focus()
    with page.expect_file_chooser() as chooser:
        page.keyboard.press("Enter")
    assert chooser.value.is_multiple()
    chooser.value.set_files(sorted(tmp_path.glob("*.warc.gz")))
    page.get_by_role("radio", name="One project for all files").check()
    page.get_by_role("button", name="Import", exact=True).click()
    expect(page.get_by_text("crawl-0.warc.gz, crawl-1.warc.gz")).to_be_visible(timeout=30_000)
    expect(page.get_by_role("region", name="Import finished")).to_be_visible(timeout=30_000)
    (job,) = ask(interface, "GET", "/jobs")[1]["jobs"]
    assert finished(interface, job["job_id"])["state"] == "completed"
    folder = tmp_path / "storage/collections/default/projects/crawl"
    assert load_project(folder / "project.yaml").data["title"] == "crawl"


def test_fr_ui_10_what_goes_wrong_with_a_drop(
    page: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    (tmp_path / "crawl").mkdir()
    drop(page, tmp_path / "crawl")
    expect(page.get_by_text("A folder cannot be dropped.")).to_be_visible()
    expect(page.get_by_text("maruvan import FOLDER")).to_be_visible()
    (tmp_path / "list.csv").write_text("address\nx\n")
    (tmp_path / "empty.txt").write_text("# nothing\n")
    (tmp_path / "broken.wacz").write_bytes(b"PK")
    (tmp_path / "gone.wacz").write_bytes(b"PK")
    drop(page, *(tmp_path / name for name in ("list.csv", "empty.txt", "broken.wacz", "gone.wacz")))
    expect(page.get_by_text("The list cannot be read")).to_be_visible()
    expect(page.get_by_text("There are no links in the file")).to_be_visible()
    expect(page.get_by_text("A folder cannot be dropped.")).to_have_count(0)
    (tmp_path / "gone.wacz").unlink()
    page.get_by_role("button", name="Import", exact=True).click()
    expect(page.get_by_text("The browser cannot read the file")).to_be_visible(timeout=30_000)
    expect(page.get_by_text("The file cannot be imported")).to_be_visible(timeout=30_000)
    assert axe(page) == []
    page.get_by_role("button", name="Cancel").click()
    monkeypatch.setattr(uploads_module, "MAX_FILES", 1)
    drop(page, tmp_path / "broken.wacz", tmp_path / "empty.txt")
    expect(page.get_by_text("Too many files")).to_be_visible()
    assert nothing_left(tmp_path / "storage")


def test_fr_ui_14_copying_is_stopped(
    page: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    (tmp_path / "large.wacz").write_bytes(b"x" * 30_000_000)
    real = uploads_module.Drops.receive

    def slow(self: Any, upload_id: str, content: Any) -> Any:
        read = content.read

        def part() -> bytes:
            time.sleep(0.2)
            return read()

        content.read = part
        return real(self, upload_id, content)

    monkeypatch.setattr(uploads_module.Drops, "receive", slow)
    drop(page, tmp_path / "large.wacz")
    page.get_by_role("button", name="Import", exact=True).click()
    expect(page.get_by_text("Keep this page open until the files are copied.")).to_be_visible()
    expect(page.get_by_role("progressbar", name="Copying to the storage")).to_be_visible()
    page.get_by_role("link", name="Jobs").click()  # it goes on while another screen is open
    page.get_by_role("link", name="Save", exact=True).click()
    page.get_by_role("button", name="Cancel").click()
    # the file is still in the list
    expect(page.get_by_role("button", name="Import", exact=True)).to_be_enabled()
    expect(page.get_by_text("large.wacz")).to_be_visible()
    for _ in range(100):
        if nothing_left(tmp_path / "storage"):
            break
        time.sleep(0.1)
    assert nothing_left(tmp_path / "storage")


def test_fr_ui_14_a_question_of_the_page_comes_first(page: Any, tmp_path: Path) -> None:
    from playwright.sync_api import expect

    (tmp_path / "a.txt").write_text("https://example.org/\n")
    page.get_by_role("button", name="Add or find").click()
    drop(page, tmp_path / "a.txt")
    expect(page.get_by_role("dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_label("Link", exact=True)).to_have_value("")
