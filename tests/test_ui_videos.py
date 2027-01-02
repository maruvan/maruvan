"""The videos of a channel in the pages of ``maruvan serve``, in a real browser (FR-VIEW-05,
FR-VIEW-06, FR-VIEW-50, ADR-0072)."""

# ruff: noqa: F811 -- the fixtures of the other file are parameters here

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest

from browser_fixture import browser_available
from channel_fixture import PROJECT
from clips_fixture import CLIP, Clips
from maruvan_cli.serve import Interface
from test_serve import ask, wait_for
from test_ui_browser import AXE, axe, chromium, interface, page  # noqa: F401

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")

CLIPS = Clips(80)
LAMP, STORM, LOST, TALKED = (CLIPS.id("video", key) for key in ("lamp", "storm", "lost", "talk"))
STORMS = CLIPS.id("playlist", "PL2")


@pytest.fixture
def channel(page: Any, interface: Interface) -> Any:
    """The page of a project with a channel."""
    CLIPS.write(interface.root)
    page.get_by_role("link", name="Library").click()
    page.get_by_role("link", name="Lighthouse").click()
    page.get_by_role("group", name="Videos").wait_for()
    return page


@pytest.fixture
def go(channel: Any, interface: Interface) -> Callable[[str], None]:
    return lambda query: channel.goto(f"{interface.server.origin}/projects/{PROJECT}?{query}")


def at(page: Any) -> float:
    """The second where the player is."""
    page.wait_for_timeout(50)
    return float(page.locator("video").evaluate("(video) => video.currentTime"))


def test_fr_view_50_the_channel_and_its_videos(channel: Any) -> None:
    from playwright.sync_api import expect

    about = channel.get_by_role("region", name="About the channel or playlist")
    expect(about).to_contain_text("Night talks")
    expect(about).to_contain_text("1,200 subscribers on")
    expect(about).to_contain_text("Talks at <night>.")
    titles = channel.locator(".videos .name")
    expect(titles.first).to_have_text("Record 79")
    channel.get_by_label("Order").select_option("views")
    expect(titles.first).to_have_text("The lamp — first night")
    first = channel.locator(".videos > li").first
    expect(first).to_contain_text("0:12")
    expect(first).to_contain_text("1.5k views")
    expect(first.locator("img")).to_have_js_property("naturalWidth", 96)
    # a playlist is a filter, and has an order of its own
    channel.get_by_label("List", exact=True).select_option("Storms (2)")
    expect(titles).to_have_text(["The storm", "The lost reel"])
    expect(channel.get_by_label("Order")).to_have_value("listed")
    expect(about).to_contain_text("Storms")
    expect(channel.locator(".videos > li").nth(1)).to_contain_text("video not saved")
    channel.get_by_role("button", name="Clear the filter").click()
    channel.get_by_label("Search in the videos").fill("schooner")
    expect(channel.locator(".videos mark")).to_have_text("schooner")
    channel.get_by_label("Search in the videos").fill("nothing-like-it")
    expect(channel.get_by_text("Nothing matches.")).to_be_visible()


def test_fr_view_50_a_video_plays_with_its_chapters_and_subtitles(
    channel: Any, go: Callable[[str], None]
) -> None:
    from playwright.sync_api import expect

    go(f"item={LAMP}")
    expect(channel.get_by_role("heading", name="The lamp — first night")).to_be_visible()
    film = channel.locator("video")
    expect(film).to_have_js_property("videoWidth", 160)
    channel.get_by_role("button", name=re.compile("Night$")).click()
    wait_for(lambda: at(channel) > 5.1, "the chapter")
    expect(channel.locator(".moments > [aria-current]")).to_contain_text("Night")
    film.evaluate("(video) => video.pause()")
    # the words are over the picture and beside it
    channel.get_by_label("Language", exact=True).last.select_option("English")
    words = channel.get_by_role("region", name="The text of the subtitles")
    expect(words.get_by_role("listitem")).to_have_count(3)
    expect(words.locator("[aria-current]")).to_have_text(re.compile("Two lines\\s+of the keeper"))
    shown = "(video) => [...video.textTracks].map((t) => [t.mode, t.cues && t.cues[0]?.text])"
    assert film.evaluate(shown) == [["showing", "Anna: The lamp &amp; the sea"]]
    words.get_by_role("button", name=re.compile("Good night")).click()
    wait_for(lambda: at(channel) >= 8, "the words")
    languages = channel.get_by_label("Language", exact=True).last
    languages.select_option("Russian, automatic")
    expect(words.get_by_role("listitem")).to_have_text(
        [re.compile("лампа горит"), re.compile("всю ночь")]
    )
    languages.select_option("Off")
    expect(words).to_have_count(0)
    assert film.evaluate(shown)[0][0] == "disabled"


def test_fr_view_50_what_a_page_says_about_a_video(channel: Any, go: Callable[[str], None]) -> None:
    from playwright.sync_api import expect

    go(f"item={LAMP}")
    video = channel.get_by_role("article", name="The lamp — first night")
    for words in ("1.5k views", "30 likes", "Lighthouse", "Anna, Boris", "lamp, sea"):
        expect(video).to_contain_text(words)
    text = video.locator(".document").first
    # the author broke the line here
    assert text.inner_text().startswith("How the lamp was lit.\nSee https://")
    assert video.locator("script").count() == 0
    comments = channel.get_by_role("region", name="Comments")
    expect(comments.get_by_role("listitem")).to_have_count(4)
    expect(comments.get_by_role("listitem").first).to_contain_text("pinned")
    expect(comments.get_by_role("listitem").last).to_contain_text("author")
    expect(comments.get_by_role("listitem").last).to_contain_text("in reply to @bo")
    expect(video).to_contain_text("The site had 400 comments on this video.")
    video.get_by_text("Files of the video").click()
    with channel.expect_download() as download:
        video.get_by_role("link", name="Video", exact=True).click()
    assert download.value.path().read_bytes() == CLIP
    # a link to another video that the capture has
    text.get_by_role("link", name="https://youtube.com/watch?v=storm").click()
    expect(channel.get_by_role("heading", name="The storm")).to_be_focused()


def test_fr_view_50_a_video_that_cannot_be_played(channel: Any, go: Callable[[str], None]) -> None:
    from playwright.sync_api import expect

    go(f"item={STORM}")  # no browser knows what is in the file
    note = channel.get_by_text("The browser cannot play this file.")
    expect(note).to_be_visible()
    expect(note.get_by_role("link", name="Download")).to_be_visible()
    go(f"item={LOST}")
    expect(channel.get_by_text("The capture does not have the file of this video.")).to_be_visible()
    assert channel.locator("video").count() == 0


def test_fr_view_05_back_returns_to_the_place(channel: Any, go: Callable[[str], None]) -> None:
    from playwright.sync_api import expect

    go("at=60")
    later = channel.get_by_role("link", name=re.compile("Record 18 "))
    expect(later).to_be_in_viewport()
    later.click()
    expect(channel.get_by_role("heading", name="Record 18")).to_be_focused()
    channel.get_by_role("link", name="Next", exact=True).click()
    expect(channel.get_by_role("heading", name="Record 17")).to_be_focused()
    for _ in range(2):
        channel.go_back()
    expect(later).to_be_in_viewport()
    go(f"item={STORMS}")  # a list opens as the filter
    expect(channel.locator(".videos .name")).to_have_text(["The storm", "The lost reel"])
    go(f"item={CLIPS.id('comment', 'talk/comment/t55')}")
    target = channel.get_by_role("listitem").filter(has_text="Opinion 55")
    expect(target).to_be_focused()
    go("item=ent_nothing")
    expect(channel.get_by_text("The capture does not have this video.")).to_be_visible()


def test_fr_view_50_one_video_opens_at_once(page: Any, interface: Interface) -> None:
    from playwright.sync_api import expect

    made = Clips(channel=False)
    made.listing("channel", "UC1", "Night talks", channel_follower_count=7, items=3)
    made.video(
        "solo", "Alone", listed_in="UC1", files=[("video", "webm", "video/webm", CLIP, None)]
    )
    made.write(interface.root)
    page.goto(f"{interface.server.origin}/projects/{PROJECT}")
    expect(page.get_by_role("heading", name="Alone")).to_be_visible()
    expect(page.locator("video")).to_have_js_property("videoWidth", 160)
    expect(page.get_by_text("7 subscribers on")).to_be_visible()
    assert page.get_by_role("link", name="Back to the list").count() == 0


def test_fr_view_06_how_a_capture_is_shown_is_in_the_address(
    channel: Any, go: Callable[[str], None]
) -> None:
    from playwright.sync_api import expect

    shown = channel.get_by_label("Show as")
    expect(shown).to_have_value("videos")
    shown.focus()
    shown.select_option("static")
    expect(channel.locator("iframe")).to_be_visible()
    assert "as=static" in channel.url
    expect(shown).to_be_focused()
    channel.reload()
    expect(channel.locator("iframe")).to_be_visible()
    channel.go_back()
    expect(channel.locator(".videos > li").first).to_be_visible()
    # a way that does not fit the capture, or does not exist
    for asked in ("feed", "smell"):
        go(f"as={asked}")
        expect(channel.locator(".videos > li").first).to_be_visible()


@pytest.mark.skipif(not AXE.is_file(), reason="axe-core is not installed: npm ci in ui/")
@pytest.mark.parametrize(("language", "theme"), [("en", "light"), ("hy", "dark")])
def test_nfr_a11y_01_the_videos(
    channel: Any, go: Callable[[str], None], interface: Interface, language: str, theme: str
) -> None:
    ask(interface, "POST", "/preferences", {"language": language, "theme": theme})
    for query, ready in (
        ("sort=views", ".videos img"),
        ("q=schooner", ".videos mark"),
        (f"item={LAMP}", ".comment"),
        (f"item={STORM}", ".note"),
        (f"item={TALKED}", ".comment"),
    ):
        go(query)
        channel.locator(ready).first.wait_for()
        if query.endswith(LAMP):
            channel.locator(".player select").select_option(index=2)
            channel.locator(".transcript li").first.wait_for()
        assert axe(channel) == [], query


def test_nfr_a11y_01_videos_fit_a_phone(channel: Any, go: Callable[[str], None]) -> None:
    channel.set_viewport_size({"width": 360, "height": 740})
    for query, ready in (("sort=views", ".videos img"), (f"item={LAMP}", ".comment")):
        go(query)
        channel.locator(ready).first.wait_for()
        assert channel.evaluate("document.documentElement.scrollWidth <= innerWidth"), query
