"""Two captures side by side in the pages of ``maruvan serve``, in a real browser (FR-DIFF-01…05,
AC-27): the lists of a website, a folder, a blog and a channel are those of the command, and every
object opens with its earlier version."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from browser_fixture import browser_available
from history_fixture import Past, file, line, listing, page
from maruvan_cli.serve import Interface
from maruvan_core.package import delete_tree
from screenshot_fixture import shot_capture
from test_compare import damage, message, photo
from test_compare_sources import EXPECTED, cms, diff, feed, files, lists, website
from test_serve import ask, wait_for
from test_trash import cli
from test_ui_browser import AXE, axe, chromium, frame_with  # noqa: F401

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")

LABELS = {
    "new": "New",
    "changed": "Changed",
    "gone": "Gone",
    "returned": "Back",
    "missing": "Missing",
}
CAPTURES = "collections/default/projects/folders/captures/*"
Show = Callable[..., Any]


@pytest.fixture
def show(chromium: Any) -> Iterator[Show]:
    """Open the changes of the only project of a storage in a browser."""
    opened: list[Any] = []
    broken: list[str] = []

    def start(storage: Path, **query: str) -> Any:
        interface = Interface(storage, verify_every=0)
        interface.__enter__()
        opened.append(interface)
        listed = wait_for(lambda: ask(interface, "GET", "/projects")[1]["projects"], "the project")
        context = chromium.new_context(locale="en-GB", viewport={"width": 1200, "height": 900})
        opened.insert(0, context)
        page = context.new_page()
        page.on("pageerror", lambda error: broken.append(str(error)))
        page.goto(interface.server.browser_url())
        page.get_by_role("heading", name="Save").wait_for()
        where = urlencode({"tab": "changes", **query})
        page.goto(f"{interface.server.origin}/projects/{listed[0]['project_id']}?{where}")
        page.get_by_role("tab", name="Changes").wait_for()
        return page

    yield start
    for one in opened:
        one.close()
    assert broken == []


@pytest.fixture
def past(tmp_path: Path) -> Past:
    return Past(tmp_path / "storage")


def rows(page: Any) -> list[tuple[str, str]]:
    """What the list says: how each object differs and what it is called."""
    page.locator(".results > li").first.wait_for()
    return [
        (row.locator(".badge").inner_text(), row.locator("h2 a").inner_text())
        for row in page.locator(".results > li").all()
    ]


def version(page: Any, title: str, name: str) -> None:
    """Open a version of what is called so."""
    row = page.locator(".results > li").filter(has=page.get_by_role("link", name=title, exact=True))
    row.get_by_role("link", name=re.compile(f"^{name}")).click()


# what was changed first, its title, and words that only one of its versions has
CHANGED = {
    "website": ("/a", "The text of", "The museum is open from 10 to 19."),
    "files": ("a.txt", "one", "other"),
    "cms": ("posts/1", "Record posts/1", "Other"),
    "feed": ("5", "Message 5", "Another text"),
}


@pytest.mark.parametrize("make", [website, files, cms, feed], ids=lambda make: make.__name__)
def test_ac_27_the_lists_of_the_command_and_both_versions(
    make: Any, show: Show, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    if make is cms and sys.platform == "win32":
        pytest.skip("the fake wparc is a script")
    source, steps = make(tmp_path)
    name = make.__name__
    with source.serve(monkeypatch), ThreadPoolExecutor(1) as pool:
        for step in steps:
            step()
            # Playwright has the event loop of this thread
            assert pool.submit(source.run).result().exit_code == 0
    # the source is gone now
    captures = [path.name.split("-")[-1] for path in sorted(source.storage.glob(CAPTURES))]
    first, second, third = captures
    once, twice, both = EXPECTED[name]
    page = show(source.storage)
    for sides, expected in (
        ((first, second), once),
        ((second, third), twice),
        ((first, third), both),
    ):
        said = diff(source, *sides, "--text")
        assert lists(source, said) == expected
        page.goto(re.sub(r"\?.*", "", page.url) + f"?tab=changes&from={sides[0]}&to={sides[1]}")
        assert rows(page) == [
            (LABELS[one["change"]], one["title"] or one["snippet"]) for one in said["items"]
        ]
    # without a choice the last two are compared, and the lists of the captures lead here
    page.get_by_role("tab", name="Captures", exact=True).click()
    page.locator("tbody tr").nth(1).get_by_role("link", name=re.compile("Changed: 1")).click()
    said = diff(source, first, second, "--text")
    changed = next(one for one in said["items"] if one["change"] == "changed")
    place, old, new = CHANGED[name]
    assert source.names[changed["kind"], changed["native_id"]] == place
    assert len(rows(page)) == said["total"]
    if name in ("website", "feed"):
        assert old in page.locator("del").first.inner_text()
        assert new in page.locator("ins").first.inner_text()
    title = changed["title"] or changed["snippet"]
    address = page.url
    for which, there, other in (("Earlier version", old, new), ("Later version", new, old)):
        version(page, title, which)
        if name == "website":
            shown = frame_with(page, there).locator("body")
        else:
            shown = page.locator("#content")
            expect(shown.get_by_text(there, exact=True).first).to_be_visible()
        assert not re.search(rf"\b{re.escape(other)}\b", shown.inner_text())
        assert parse_qs(urlsplit(page.url).query)["capture"] == [
            changed["before" if other == new else "after"]["capture_id"]
        ]
        page.go_back()
        page.locator(".results > li").first.wait_for()
        assert page.url == address


def test_fr_diff_03_what_is_shown(show: Show, past: Past) -> None:
    from playwright.sync_api import expect

    past.capture(
        [
            page("https://example.org/a", "one", title="A"),
            page("https://example.org/b", "one", title="Old name"),
            message("m", "Hello", "p.jpg"),
            photo("p.jpg"),
        ],
        areas=[],
    )
    past.capture(
        [
            page("https://example.org/a", "two", title="A"),
            page("https://example.org/b", "one", title="B"),
            message("m", "Hello", "q.jpg"),
            photo("q.jpg"),
            message("n", "New one"),
        ],
        areas=[],
    )
    screen = show(past.storage)
    expect(screen.get_by_text("5 differences")).to_be_visible()
    row = screen.locator(".results > li")
    expect(row.filter(has_text="Title before: Old name")).to_have_count(1)
    expect(row.filter(has_text="Attachments added: q.jpg")).to_contain_text("removed: p.jpg")
    chips = screen.get_by_role("navigation", name="Which changes to show")
    expect(chips.get_by_role("link")).to_have_text(["All 5", "New 2", "Changed 3"])
    chips.get_by_role("link", name="Changed 3").click()
    expect(screen.get_by_text("3 differences")).to_be_visible()
    expect(chips.locator("[aria-current]")).to_have_text("Changed 3")
    kinds = screen.get_by_label("Kind")
    expect(kinds.locator("option")).to_have_text(
        ["All kinds", "Page: 2", "Message: 1", "Media file: 0"]
    )
    kinds.select_option("message")
    expect(screen.get_by_text("1 difference", exact=True)).to_be_visible()
    expect(chips.get_by_role("link")).to_have_text(["All 2", "New 1", "Changed 1"])
    screen.go_back()
    expect(screen.get_by_text("3 differences")).to_be_visible()
    # the other tabs do not get what was chosen here
    screen.get_by_role("tab", name="View").click()
    assert "change=" not in screen.url and "from=" not in screen.url


def test_fr_diff_01_a_long_list_and_a_long_text(show: Show, past: Past) -> None:
    from playwright.sync_api import expect

    words = [f"word{n}" for n in range(2000)]
    past.capture([page(f"p{n:02}", " ".join(words)) for n in range(40)], areas=[])
    changed = [f"new{n}" if n % 50 == 0 else word for n, word in enumerate(words)]
    second = past.capture([page(f"p{n:02}", " ".join(changed)) for n in range(40)], areas=[])
    third = past.capture([page(f"p{n:02}", " ".join(changed)) for n in range(40)], areas=[])
    screen = show(past.storage, to=second)
    expect(screen.locator(".results > li")).to_have_count(30)
    screen.get_by_role("button", name=re.compile("Show more 30 ")).click()
    expect(screen.locator(".results > li")).to_have_count(40)
    row = screen.locator(".results > li").first
    some = row.locator("ins").count()
    assert 1 <= some < 40
    row.get_by_role("button", name="Show all changes of the text").click()
    expect(row.locator("ins")).to_have_count(40)
    expect(row.locator("del").first).to_have_text("word0")
    expect(row.get_by_role("button")).to_have_count(0)
    # the last two captures are the same
    screen.get_by_label("with").select_option(third)
    screen.get_by_label("Compare").select_option(second)
    expect(screen.get_by_text("Nothing differs between these captures.")).to_be_visible()
    # what stands on the left is always the earlier one
    earlier = screen.get_by_label("Compare").locator("option")
    expect(earlier).to_have_count(2)
    screen.get_by_label("with").select_option(second)
    expect(earlier).to_have_count(1)
    expect(screen.get_by_text("40 differences")).to_be_visible()


def test_adr_0049_how_much_the_captures_know(show: Show, past: Past) -> None:
    from playwright.sync_api import expect

    many = [page(f"p{n}") for n in range(30)]
    first = past.capture(many, areas=[listing("page")])
    second = past.capture([page("a")], areas=[listing("page")])
    third = past.capture([page("a", "two")])
    fourth = past.capture([page("a", "three")], [line("page", "p0", "gone")], [])
    damage(past, fourth)
    # the last capture is damaged: the two before it are compared
    screen = show(past.storage, **{"from": first, "to": second})
    expect(screen.get_by_text("Too much is missing at once")).to_be_visible()
    expect(screen.get_by_role("link", name="Missing 30")).to_be_visible()
    base = screen.url.split("?")[0]
    screen.goto(f"{base}?tab=changes&from={second}&to={third}")
    expect(screen.get_by_text("does not say everything that it checked")).to_be_visible()
    screen.goto(f"{base}?tab=changes&from={second}&to={fourth}")
    alert = screen.get_by_role("alert")
    expect(alert).to_contain_text("A capture is damaged")
    expect(alert).to_contain_text("Choose another capture")


def test_a_project_with_one_capture(show: Show, past: Past) -> None:
    from playwright.sync_api import expect

    past.capture([page("a")], areas=[])
    screen = show(past.storage)
    expect(screen.get_by_text("There is only one capture so far.")).to_be_visible()
    screen.get_by_role("tab", name="Captures", exact=True).click()
    expect(screen.get_by_text("first capture")).to_be_visible()


def three_captures(past: Past) -> list[str]:
    """The first and the last differ in 40 pages, more than the list shows at once."""
    return [
        past.capture([page(f"p{n:02}", "one") for n in range(40)], areas=[]),
        past.capture([page("p00", "two")], areas=[]),
        past.capture([page(f"p{n:02}", "three") for n in range(40)], areas=[]),
    ]


def all_40(screen: Any) -> None:
    """Every page is in the list once, and nothing is wrong."""
    from playwright.sync_api import expect

    expect(screen.locator(".results > li")).to_have_count(40)
    assert sorted(title for _, title in rows(screen)) == [f"p{n:02}" for n in range(40)]
    expect(screen.get_by_role("button", name=re.compile("Show more"))).to_have_count(0)
    expect(screen.get_by_role("alert")).to_have_count(0)


def test_a_capture_that_was_deleted_between_two_pages(show: Show, past: Past) -> None:
    from playwright.sync_api import expect

    first, second, third = three_captures(past)
    screen = show(past.storage, **{"from": first, "to": third})
    # without events nothing but the refusal says that the list is old
    screen.route("**/api/v1/events", lambda route: None)
    screen.reload()
    expect(screen.locator(".results > li")).to_have_count(30)
    delete_tree(past.folder(second))
    asked: list[int] = []
    screen.on("response", lambda one: asked.append(one.status) if "/diff/" in one.url else None)
    screen.get_by_role("button", name=re.compile("Show more")).click()
    # refused once; then the list is read again and goes on
    all_40(screen)
    assert asked == [409, 200, 200]


def test_fr_ui_05_a_change_while_the_next_page_is_on_its_way(show: Show, past: Past) -> None:
    """The event has the list read again, and the page that was asked for comes after it."""
    from playwright.sync_api import expect

    first, second, third = three_captures(past)
    screen = show(past.storage, **{"from": first, "to": third})
    expect(screen.locator(".results > li")).to_have_count(30)
    held: list[Any] = []
    screen.route("**/diff/*cursor=*", lambda route: held.append(route), times=1)
    with screen.expect_request(lambda one: "/diff/" in one.url and "cursor=" in one.url):
        screen.get_by_role("button", name=re.compile("Show more")).click()
    with screen.expect_response(lambda one: "/diff/" in one.url and "cursor=" not in one.url):
        assert cli("captures", "delete", second, storage=past.storage).exit_code == 0
    held[0].continue_()
    all_40(screen)


@pytest.mark.skipif(not AXE.is_file(), reason="needs the npm packages of ui/")
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_fr_ui_08_accessibility(show: Show, past: Past, scheme: str) -> None:
    many = [page(f"p{n}") for n in range(30)]
    past.capture([page("a", "one two"), page("b"), *many], areas=[listing("page")])
    past.capture([page("a", "one three"), message("m")], [], [listing("page")])
    screen = show(past.storage)
    screen.emulate_media(color_scheme=scheme)
    screen.locator("ins").wait_for()
    assert axe(screen) == []
    screen.set_viewport_size({"width": 360, "height": 740})
    assert screen.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screen.get_by_role("tab", name="Captures", exact=True).click()
    screen.locator("table").wait_for()
    assert axe(screen) == []
    assert screen.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_fr_diff_04_the_number_of_items_over_time(show: Show, past: Past) -> None:
    from playwright.sync_api import expect

    made = [
        past.capture([page(f"p{n}", str(at // 2)) for n in range(count)], areas=[])
        for at, count in enumerate((4, 6, 6, 9))
    ]
    past.capture([page("p0", "1"), file("f")], [line("page", "p1", "gone")], [])
    screen = show(past.storage)
    chart = screen.get_by_role("region", name="Number of items")
    picture = chart.get_by_role("img")
    expect(picture).to_have_accessible_name(re.compile("4 at first, 9 in the end"))
    expect(chart.locator(".zone")).to_have_count(5)
    expect(chart.locator(".tip")).to_have_count(0)
    # the pointer finds a capture anywhere above or below its mark
    box = picture.bounding_box()
    screen.mouse.move(box["x"] + box["width"] * 0.55, box["y"] + 5)
    expect(chart.locator(".tip")).to_have_text(re.compile("^6.*Changed: 6$"))
    screen.mouse.click(box["x"] + box["width"] * 0.55, box["y"] + 5)
    expect(screen.get_by_text("6 differences")).to_be_visible()
    asked = parse_qs(urlsplit(screen.url).query)
    assert (asked["to"], "from" in asked) == ([made[2]], False)
    expect(chart.locator(".zone.chosen")).to_have_count(1)
    # the same in the table, for the keyboard and a screen reader
    chart.get_by_text("All numbers").click()
    lines = chart.locator("tbody tr")
    assert [row.split("\t")[1:] for row in lines.all_inner_texts()] == [
        ["9", "1", "0", "1"],
        ["9", "3", "0", "0"],
        ["6", "0", "6", "0"],
        ["6", "2", "0", "0"],
        ["4", "4", "0", "0"],
    ]
    expect(chart.locator("thead th")).to_have_text(
        ["Capture", "Number of items", "New", "Changed", "Gone"]
    )
    expect(lines.get_by_role("link")).to_have_count(4)  # the first capture has none before it
    assert axe(screen) == []
    lines.nth(1).get_by_role("link").click()
    assert parse_qs(urlsplit(screen.url).query)["to"] == [made[3]]
    # one kind of them, and its changes in the list
    chart.get_by_label("Count").select_option("file")
    expect(picture).to_have_accessible_name(re.compile("0 at first, 1 in the end"))
    lines.first.get_by_role("link").click()
    expect(screen.get_by_text("1 difference", exact=True)).to_be_visible()
    # a capture that the command deletes leaves the line at once
    assert cli("captures", "delete", made[0], storage=past.storage).exit_code == 0
    expect(chart.locator(".zone")).to_have_count(4, timeout=30_000)


def test_fr_diff_05_screenshots_side_by_side(show: Show, past: Past) -> None:
    from playwright.sync_api import expect

    red, blue = (200, 40, 40), (40, 40, 200)
    shot_capture(past, {"a": red, "b": red, "old": red})
    shot_capture(past, {"a": red, "b": blue, "new": red}, new={"notes": ["screenshot_cut"]})
    screen = show(past.storage)
    part = screen.get_by_role("region", name="Screenshots")
    # the first page that looks different is open
    pages = part.get_by_label("Page", exact=True)
    expect(pages.locator("option:checked")).to_have_text("Page b")
    groups = [(one.get_attribute("label"), one.locator("option").all_inner_texts())
              for one in pages.locator("optgroup").all()]  # fmt: skip
    assert groups == [
        ("The pictures differ", ["Page b", "Page new", "Page old"]),
        ("The pictures are the same", ["Page a"]),
    ]
    pictures = part.get_by_role("img")
    expect(pictures).to_have_count(2)
    expect(pictures.first).to_have_accessible_name(re.compile("^Earlier version, .*: Page b$"))
    expect(pictures.last).to_have_accessible_name(re.compile("^Later version, .*: Page b$"))
    loaded = "all => all.map(one => one.complete && one.naturalWidth)"
    wait_for(lambda: pictures.evaluate_all(loaded) == [64, 64], "the pictures")
    first, last = (one.bounding_box() for one in pictures.all())
    assert first["y"] == last["y"] and first["x"] + first["width"] < last["x"]
    expect(part.get_by_text("Both pictures are the same.")).to_have_count(0)
    assert axe(screen) == []
    screen.emulate_media(color_scheme="dark")
    screen.set_viewport_size({"width": 360, "height": 740})
    assert axe(screen) == []
    assert screen.evaluate("document.documentElement.scrollWidth <= innerWidth")
    pages.select_option(label="Page a")
    expect(part.get_by_text("Both pictures are the same.")).to_be_visible()
    pages.select_option(label="Page old")
    expect(pictures).to_have_count(1)
    expect(part.get_by_text("This capture has no screenshot of the page.")).to_be_visible()
    pages.select_option(label="Page new")
    expect(part.get_by_text("does not show the page down to its end")).to_be_visible()
    # a picture opens as it is, and the filters of the list do not change what is shown
    with screen.context.expect_page() as opened:
        pictures.first.click()
    opened.value.wait_for_load_state()
    assert opened.value.evaluate("document.contentType") == "image/png"
    opened.value.close()
    screen.get_by_role("link", name="Gone").or_(
        screen.get_by_role("link", name="New")
    ).first.click()
    expect(pages.locator("option:checked")).to_have_text("Page new")


def test_fr_diff_05_one_page_needs_no_choice(show: Show, past: Past) -> None:
    from playwright.sync_api import expect

    shot_capture(past, {"a": (200, 40, 40)})
    shot_capture(past, {"a": (200, 40, 40)})
    past.capture([page("https://example.org/a", "text of a", title="Page a")], areas=[])
    screen = show(past.storage)
    part = screen.get_by_role("region", name="Screenshots")
    expect(part.get_by_text("Page a", exact=True)).to_be_visible()
    expect(part.get_by_role("combobox")).to_have_count(0)
    expect(part.get_by_text("This capture has no screenshot of the page.")).to_be_visible()
