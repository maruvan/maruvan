"""What the viewers of ``maruvan serve`` say of the other captures, in a real browser: the marks
"changed" and "gone" and the versions of an object (FR-VIEW-24, FR-VER-06), the same page in
another capture (FR-VIEW-13), and what a project did not have any more at the time of a capture."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from browser_fixture import browser_available
from history_fixture import Past, line, listing, page
from maruvan_core.package import delete_tree
from maruvan_core.search import reindex
from maruvan_core.storage import Storage
from test_compare import damage, message, photo
from test_compare_sources import EXPECTED, cms, feed, files, website
from test_ui_browser import AXE, axe, chromium, frame_with  # noqa: F401
from test_ui_diff import CAPTURES, Show, past, show  # noqa: F401

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")

GONE = re.compile(r"^Gone \(found on \d+ \w+ \d{4}\)$")
CHANGED = re.compile(r"^Changed \(found on \d+ \w+ \d{4}\)$")


def capture_all(make: Any, directory: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list]:
    """A source and its three captures; the source is gone afterwards."""
    if make is cms and sys.platform == "win32":
        pytest.skip("the fake wparc is a script")
    source, steps = make(directory)
    with source.serve(monkeypatch), ThreadPoolExecutor(1) as pool:
        for step in steps:
            step()
            # Playwright has the event loop of this thread
            assert pool.submit(source.run).result().exit_code == 0
        # what was open is found in another capture through the search index
        pool.submit(reindex, Storage(source.storage)).result()
    return source, [path.name.split("-")[-1] for path in sorted(source.storage.glob(CAPTURES))]


def opened(screen: Any, name: str = "capture") -> str | None:
    """What the address says is open."""
    return next(iter(parse_qs(urlsplit(screen.url).query).get(name, [])), None)


def choose_capture(screen: Any, capture: str) -> None:
    screen.get_by_label("Capture", exact=True).select_option(capture)


def events(place: Any) -> list[str]:
    """What the history says happened, the newest first."""
    place.locator(".history li").first.wait_for()
    return place.locator(".history li .badge").all_inner_texts()


def test_fr_view_24_the_messages_of_a_channel(
    show: Show, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    source, [first, second, third] = capture_all(feed, tmp_path, monkeypatch)
    screen = show(source.storage, tab="view", capture=first, order="oldest")

    def said(text: str) -> Any:
        return screen.get_by_role("article").filter(has=screen.get_by_text(text, exact=True))

    # 7 is gone, 5 and 9 have another text, 3 was gone and came back
    expect(said("Message 7").locator(".badge")).to_have_text(GONE)
    expect(said("Message 5").locator(".badge")).to_have_text(CHANGED)
    expect(said("Message 9").locator(".badge")).to_have_text(CHANGED)
    expect(said("Message 3").get_by_role("button", name="History")).to_be_visible()
    expect(said("Message 3").locator(".badge")).to_have_count(0)
    expect(said("Message 1").get_by_role("button", name="History")).to_have_count(0)
    said("Message 3").get_by_role("button", name="History").click()
    assert events(said("Message 3")) == ["Back", "Gone", "New"]
    changed = said("Message 5")
    changed.get_by_role("button", name="History").click()
    assert events(changed) == ["Changed", "New"]
    expect(changed.locator("ins").first).to_contain_text("Another text")
    expect(changed.locator("li[aria-current]")).to_contain_text("New")
    changed.get_by_role("link", name=re.compile("^Open this version")).click()
    now = screen.locator("article.target")
    expect(now).to_contain_text("Another text")
    assert opened(screen) == second
    now.get_by_role("button", name="History").click()
    expect(now.locator("li[aria-current]")).to_contain_text("Changed")
    # the same message in the other captures
    item = opened(screen, "item")
    choose_capture(screen, first)
    expect(screen.locator("article.target")).to_contain_text("Message 5")
    assert opened(screen, "item") not in (None, item) and opened(screen) == first
    choose_capture(screen, third)
    expect(screen.locator("article.target")).to_contain_text("Another text")
    # what this capture does not show
    screen.get_by_role("link", name="Gone by this capture: 2").click()
    rows = screen.locator(".results > li")
    expect(rows).to_have_count(2)
    expect(rows.locator(".badge").first).to_have_text(GONE)
    rows.get_by_role("link", name="Message 13").click()
    expect(screen.locator("article.target")).to_contain_text("Message 13")
    assert opened(screen) == second and opened(screen, "state") is None


def test_fr_view_24_the_files_of_a_folder(
    show: Show, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    source, [first, second, third] = capture_all(files, tmp_path, monkeypatch)
    screen = show(source.storage, tab="view", capture=second)
    row = screen.locator(".lines li, .tiles li")
    expect(row.filter(has_text="a.txt").locator(".marks li")).to_have_text([CHANGED])
    screen.get_by_role("link", name="docs", exact=False).first.click()
    expect(row.filter(has_text="new.txt").locator(".marks li")).to_have_text([GONE])
    row.filter(has_text="c.txt").get_by_role("link").first.click()
    expect(screen.get_by_text("three", exact=True)).to_be_visible()
    screen.get_by_role("button", name="History").click()
    about = screen.locator(".one-file")
    assert events(about) == ["Changed", "New"]
    expect(about.locator("li[aria-current]")).to_contain_text("New")
    expect(about.locator(".history")).to_contain_text("The content of the file is different")
    # the same file in the last capture, with its other content
    choose_capture(screen, third)
    expect(screen.get_by_text("four", exact=True)).to_be_visible()
    assert opened(screen) == third
    screen.get_by_role("button", name="History").click()
    screen.get_by_role("link", name=re.compile("^Open this version")).click()
    expect(screen.get_by_text("three", exact=True)).to_be_visible()
    assert opened(screen) == first


def test_fr_view_24_the_posts_of_a_site(
    show: Show, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    source, [_, second, third] = capture_all(cms, tmp_path, monkeypatch)
    screen = show(source.storage, tab="view", capture=second)
    post = screen.locator("article.entry")
    expect(post.filter(has_text="Other").locator(".told .badge")).to_have_text(CHANGED)
    expect(post.filter(has_text="posts/4").locator(".told .badge")).to_have_text(GONE)
    expect(post.filter(has_text="posts/3").locator(".told")).to_have_count(0)
    post.filter(has_text="Other").get_by_role("link").first.click()
    about = screen.locator("article.one-post")
    about.get_by_role("button", name="History").click()
    assert events(about) == ["Changed", "Changed", "New"]
    # a post that never changed says since when it is there
    choose_capture(screen, third)
    expect(about).to_contain_text("Record posts/1")
    screen.get_by_role("link", name="Back to the list").click()
    post.filter(has_text="posts/3").get_by_role("link").first.click()
    expect(about).to_contain_text("Record posts/3")  # the one before stays until then
    about.get_by_role("button", name="History").click()
    assert events(about) == ["New"]
    expect(about.locator(".history")).to_contain_text("Last seen on")


def test_fr_view_13_the_same_page_in_another_capture(
    show: Show, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    source, [first, second, third] = capture_all(website, tmp_path, monkeypatch)
    screen = show(source.storage, tab="view", capture=first)
    start = frame_with(screen, "Page/")
    versions = screen.locator(".versions")
    expect(versions.get_by_role("button", name="History")).to_be_visible()  # the home page
    # the links of this site have no text to click on
    start.locator("a").first.evaluate("(link) => link.click()")
    frame_with(screen, "The text of/a")
    expect(versions.locator(".badge")).to_have_text(CHANGED)
    assert str(opened(screen, "url")).endswith("/a")
    choose_capture(screen, second)
    frame_with(screen, "The museum is open from 10 to 19.")
    assert opened(screen) == second and str(opened(screen, "url")).endswith("/a")
    versions.get_by_role("button", name="History").click()
    assert events(versions) == ["Changed", "New"]
    expect(versions.locator("ins").first).to_contain_text("The museum is open")
    versions.get_by_role("link", name=re.compile("^Open this version")).click()
    frame_with(screen, "The text of/a")
    assert opened(screen) == first
    # a page that is gone in the second capture and back in the third
    page = f"?capture={first}&url={source.origin}/b"
    screen.goto(re.sub(r"\?.*", page, screen.url))
    frame_with(screen, "The text of/b")
    choose_capture(screen, second)
    frame_with(screen, "no such page")  # what the site answered then
    choose_capture(screen, third)
    frame_with(screen, "The text of/b")
    # a page that a capture does not have
    screen.goto(re.sub(r"\?.*", f"?capture={first}&url={source.origin}/new", screen.url))
    expect(screen.get_by_text("This capture does not have what the link names")).to_be_visible()
    frame_with(screen, "Page/")
    screen.get_by_role("tab", name="Changes").click()
    assert opened(screen, "url") is None
    screen.goto(re.sub(r"\?.*", f"?capture={third}", screen.url))
    gone = EXPECTED["website"][2]["gone"] | EXPECTED["website"][1]["gone"]
    screen.get_by_role("link", name=f"Gone by this capture: {len(gone)}").click()
    rows = screen.locator(".results > li")
    expect(rows).to_have_count(len(gone))
    screen.get_by_role("link", name="Page 1").click()
    expect(rows).to_have_count(1)
    rows.get_by_role("link").click()
    frame_with(screen, "The text of/new")
    assert opened(screen) == second


def test_fr_view_13_a_saved_page_cannot_lead_the_interface_astray(
    show: Show, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A saved page has the origin of the player, so it can say what the player says. It gets no
    further than an address that is looked for."""
    source, [first, *_] = capture_all(website, tmp_path, monkeypatch)
    screen = show(source.storage, tab="view", capture=first)
    page = frame_with(screen, "Page/")
    screen.locator(".versions").wait_for()
    told: list[str] = []
    screen.on("request", lambda one: told.append(one.url))

    def say(message: Any, through: str = "window") -> None:
        # to every window above, as a script of the page would
        page.evaluate(
            "([m, through]) => (through === 'player' ? parent : window).eval("
            "`(m) => { for (let w = window.parent; ; w = w.parent) {"
            " w.postMessage(m, '*'); if (w === w.parent) break; } }`)(m)",
            [message, through],
        )
        screen.wait_for_timeout(300)

    for wrong in (
        {"page": "https://evil.example/"},
        {"type": "urlchange", "url": "javascript:alert(1)"},
        {"type": "urlchange", "url": "https://evil.example/" + "a" * 5000},
        {"type": "urlchange", "url": {"toString": 1}},
        {"type": "urlchange", "url": "https://evil.example/"},  # not from the player
        "urlchange",
    ):
        say(wrong)
        assert "evil" not in screen.url and "javascript" not in screen.url
    say({"type": "urlchange", "url": "javascript:alert(1)"}, "player")
    say({"type": "urlchange", "url": "https://evil.example/" + "a" * 5000}, "player")
    assert "evil" not in screen.url and "javascript" not in screen.url
    say({"type": "urlchange", "url": "https://evil.example/&tab=details"}, "player")
    assert opened(screen, "url") == "https://evil.example/&tab=details"
    assert opened(screen, "tab") == "view" and opened(screen) == first
    assert screen.locator(".versions").count() == 0  # no capture knows it
    assert not [url for url in told if urlsplit(url).hostname != "127.0.0.1"]


def test_fr_view_24_an_album_is_one_message(show: Show, past: Past) -> None:
    from playwright.sync_api import expect

    channel = page("channel", kind="channel")

    def album(*photos: str, text: str = "Two photos") -> list[dict[str, Any]]:
        return [
            entity
            for number, name in enumerate(photos)
            for entity in (
                message(
                    f"channel/{name}",
                    text if number == 0 else "",
                    f"{name}.jpg",
                    created_at="2026-01-01T00:00:00Z",
                    extra={"grouped_id": 7},
                ),
                photo(f"{name}.jpg", name),
            )
        ]

    everything = listing("message", "media")
    alone = message("channel/9", "Alone", created_at="2026-01-01T01:00:00Z")
    past.capture([channel, *album("1", "2"), alone], areas=[everything])
    past.capture([channel, *album("1"), alone], areas=[everything])
    third = past.capture([channel, alone], areas=[everything])
    screen = show(past.storage, tab="view", order="oldest")
    # the last capture has none of it
    expect(screen.get_by_role("article")).to_have_count(1)
    captures = screen.get_by_label("Capture", exact=True).locator("option")
    first, second = captures.nth(2).get_attribute("value"), captures.nth(1).get_attribute("value")
    choose_capture(screen, str(second))
    whole = screen.get_by_role("article").first
    expect(whole.locator(".told .badge")).to_have_text([GONE])
    choose_capture(screen, str(first))
    expect(whole.locator(".told .badge")).to_have_text([GONE])
    whole.get_by_role("button", name="History").click()
    expect(whole.locator(".history h4")).to_have_text(
        ["Message 1 of the album", "Message 2 of the album"]
    )
    # without its last capture the album has only lost a photo
    delete_tree(past.folder(third))
    screen.reload()
    expect(whole.locator(".told .badge")).to_have_text([CHANGED])


def test_fr_ver_06_what_is_missing_or_damaged(show: Show, past: Past) -> None:
    from playwright.sync_api import expect

    many = [page(f"p{n:02}", f"text {n}") for n in range(40)]
    past.capture([*many, message("m", "Hi")], areas=[listing("page", "message")])
    past.capture(many, areas=[listing("page", "message")])
    second = past.capture([page("a")], areas=[listing("page", "message")])
    screen = show(past.storage, tab="view", capture=second)
    expect(screen.get_by_role("link", name="Gone by this capture: 1")).to_be_visible()
    screen.get_by_role("link", name="Missing in this capture: 40").click()
    expect(screen.get_by_text("Too much is missing at once")).to_be_visible()
    rows = screen.locator(".results > li")
    expect(rows).to_have_count(30)
    expect(rows.first.locator(".badge")).to_have_text("Missing")
    screen.get_by_role("button", name=re.compile("^Show more")).click()
    expect(rows).to_have_count(40)
    screen.get_by_role("link", name="Back to the capture").click()
    expect(screen.get_by_role("link", name="Missing in this capture: 40")).to_be_visible()
    third = past.capture([page("a", "two")], areas=[listing("page", "message")])
    damage(past, third)
    screen = show(past.storage, tab="view", capture=second)
    rows = screen.locator(".results > li")
    screen.get_by_role("link", name="Missing in this capture: 40").click()
    expect(rows).to_have_count(30)
    # the capture itself is damaged: nothing can be said of it
    screen.goto(re.sub(r"\?.*", f"?capture={third}&state=gone", screen.url))
    expect(screen.get_by_role("alert")).to_contain_text("A capture is damaged")


def test_one_capture_asks_for_no_marks(show: Show, past: Past) -> None:
    past.capture([page("channel", kind="channel"), message("m", "Hello")], areas=[])
    screen = show(past.storage, tab="captures")
    asked: list[str] = []
    screen.on("request", lambda one: asked.append(one.url))
    screen.get_by_role("tab", name="View").click()
    screen.get_by_role("article").wait_for()
    screen.wait_for_timeout(300)
    assert asked and not [url for url in asked if "/marks" in url]


@pytest.mark.skipif(not AXE.is_file(), reason="needs the npm packages of ui/")
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_fr_ui_08_accessibility(show: Show, past: Past, scheme: str) -> None:
    channel = page("channel", kind="channel")
    first = past.capture(
        [
            channel,
            message("m", "one two"),
            message("n"),
            message("o", "one", "p.jpg"),
            photo("p.jpg"),
        ],
        areas=[],
    )
    second = past.capture(
        [channel, message("m", "one three"), message("o", "two", "q.jpg"), photo("q.jpg")],
        [line("message", "n", "gone")],
        [],
    )
    screen = show(past.storage, tab="view", capture=first)
    screen.emulate_media(color_scheme=scheme)

    def check() -> None:
        assert axe(screen) == []
        assert screen.evaluate("document.documentElement.scrollWidth <= innerWidth")

    screen.locator(".badge.bad").first.wait_for()
    for button in screen.get_by_role("button", name="History").all():
        button.click()
    screen.locator(".history ins").first.wait_for()
    check()
    screen.set_viewport_size({"width": 360, "height": 740})
    check()
    screen.goto(re.sub(r"\?.*", f"?capture={second}&state=gone", screen.url))
    screen.locator(".results > li").first.wait_for()
    check()
