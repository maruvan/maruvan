"""A channel in the pages of ``maruvan serve``, in a real browser (FR-VIEW-05, FR-VIEW-06,
FR-VIEW-20 to FR-VIEW-26, ADR-0041)."""

# ruff: noqa: F811 -- the fixtures of the other file are parameters here

from __future__ import annotations

import re
from itertools import pairwise
from typing import Any

import pytest

from browser_fixture import browser_available
from channel_fixture import CAPTURE, PROJECT, Channel
from maruvan_cli.serve import Interface
from test_serve import ask
from test_ui_browser import AXE, axe, chromium, interface, page  # noqa: F401

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")
FIRST_ROW = """() => {
  const view = document.querySelector(".stream");
  const top = view.getBoundingClientRect().top;
  for (const row of view.querySelectorAll("[data-row]")) {
    const place = row.getBoundingClientRect();
    if (place.bottom > top + 1) return [Number(row.dataset.index), place.top - top];
  }
}"""


@pytest.fixture
def channel(page: Any, interface: Interface) -> Any:
    """The page of a project with a channel of 1000 messages."""
    Channel(1000).write(interface.root)
    page.get_by_role("link", name="Library").click()
    page.get_by_role("link", name="Lighthouse").click()
    page.get_by_role("feed", name="Messages").wait_for()
    return page


def go(page: Any, interface: Interface, query: str) -> None:
    page.goto(f"{interface.server.origin}/projects/{PROJECT}?{query}")


def place(page: Any) -> str:
    return str(page.locator(".bar").inner_text())


def target(page: Any) -> Any:
    from playwright.sync_api import expect

    found = page.locator("article.target")
    expect(found).to_be_in_viewport()
    return found


def test_fr_view_20_the_channel_and_its_first_messages(channel: Any) -> None:
    from playwright.sync_api import expect

    about = channel.get_by_role("complementary", name="About the channel")
    expect(about.get_by_role("heading", name="Lighthouse")).to_be_visible()
    expect(about).to_contain_text("12,345 subscribers on")
    expect(about).to_contain_text("998 messages")
    expect(about.locator("img")).to_have_js_property("naturalWidth", 96)
    first = channel.get_by_role("article").first
    expect(first).to_contain_text("Watch 1000")
    assert "1 of 998" in place(channel)
    channel.get_by_label("Order").select_option("oldest")
    expect(channel.get_by_role("article").first).to_contain_text("The channel was created")


def test_fr_view_21_a_long_list_scrolls_without_jumps(
    channel: Any,
    interface: Interface,
) -> None:
    go(channel, interface, "item=ent_500")
    target(channel)
    assert channel.evaluate(FIRST_ROW)[0] == 500  # 1000 is the first one, 14 and 15 are none
    box = channel.locator(".stream").bounding_box()
    channel.mouse.move(box["x"] + 200, box["y"] + 200)
    for step, before in ((-600, lambda a, b: a >= b), (600, lambda a, b: a <= b)):
        seen = [channel.evaluate(FIRST_ROW)[0]]
        for _ in range(60):
            channel.mouse.wheel(0, step)
            channel.wait_for_timeout(30)
            seen.append(channel.evaluate(FIRST_ROW)[0])
        assert all(before(a, b) for a, b in pairwise(seen)), seen
        assert abs(seen[-1] - seen[0]) > 100
        assert max(abs(a - b) for a, b in pairwise(seen)) < 40
    # only a part of the messages is in the page
    assert channel.get_by_role("article").count() <= 240
    places = channel.get_by_role("article").evaluate_all(
        "rows => rows.map(row => [row.ariaPosInSet, row.ariaSetSize])"
    )
    assert {size for _, size in places} == {"998"}
    numbers = [int(number) for number, _ in places]
    assert numbers == list(range(numbers[0], numbers[0] + len(numbers)))


def test_fr_view_21_go_to_a_date(channel: Any) -> None:
    from playwright.sync_api import expect

    channel.get_by_role("button", name="Go to a date").click()
    dialog = channel.get_by_role("dialog", name="Go to a date")
    dialog.get_by_label("Month").select_option(label="January")
    expect(dialog.get_by_role("table", name="January 2025")).to_be_visible()
    expect(dialog.get_by_role("button", name="Previous month")).to_be_disabled()
    dialog.get_by_role("button", name=re.compile(r"^10 Jan 2025: \d messages$")).click()
    expect(dialog).to_be_hidden()
    expect(target(channel)).to_contain_text("10 Jan 2025")
    assert "10 Jan 2025" in place(channel)
    channel.get_by_role("button", name="To the beginning of the list").click()
    expect(channel.get_by_role("article").first).to_contain_text("Watch 1000")


def test_fr_view_22_media_and_formatted_text(
    channel: Any,
    interface: Interface,
) -> None:
    from playwright.sync_api import expect

    go(channel, interface, "order=oldest")
    feed = channel.get_by_role("feed")
    text = feed.get_by_role("article").filter(has_text="Bold")
    expect(text.locator("strong")).to_have_text("Bold")
    expect(text.locator("blockquote")).to_have_text("a quote")
    link = text.get_by_role("link", name="a link")
    expect(link).to_have_attribute("rel", "noreferrer noopener")

    album = feed.get_by_role("article").filter(has_text="The stairs").first
    album.scroll_into_view_if_needed()
    expect(album.get_by_role("img")).to_have_count(3)
    album.get_by_role("button", name="Photo 2 of 3").click()
    viewer = channel.get_by_role("dialog", name="Viewer")
    expect(viewer.get_by_role("img")).to_have_js_property("naturalHeight", 500)
    expect(viewer.get_by_role("status")).to_have_text("2 of 3")
    channel.keyboard.press("ArrowRight")
    expect(viewer.get_by_role("status")).to_have_text("3 of 3")
    expect(viewer.get_by_role("button", name="Next")).to_be_disabled()
    channel.keyboard.press("Escape")
    expect(viewer).to_be_hidden()
    expect(album.get_by_role("button", name="Photo 2 of 3")).to_be_focused()

    voice = feed.get_by_role("article").filter(has_text="Voice message")
    voice.scroll_into_view_if_needed()
    player = voice.locator("audio")
    player.evaluate("sound => { sound.muted = true; return sound.play(); }")
    assert player.evaluate("sound => sound.duration") == 1
    film = feed.get_by_role("article").filter(has_text="A long film")
    expect(film).to_contain_text("Video. Not saved (larger than the limit)")
    with channel.expect_download() as download:
        feed.get_by_role("link", name="plan.html").click()
    assert download.value.suggested_filename == "plan.html"
    app = feed.get_by_role("article").filter(has_text="Lamp.APK")
    expect(app).to_contain_text("This file can run on your computer.")
    poll = feed.get_by_role("article").filter(has_text="Which color?")
    expect(poll.get_by_role("listitem").first).to_contain_text("75%")


def test_nfr_sec_02_text_of_a_message_does_not_run(
    channel: Any,
    interface: Interface,
) -> None:
    from playwright.sync_api import expect

    channel.on("dialog", lambda _: pytest.fail("a script ran"))
    go(channel, interface, "item=ent_20")
    found = target(channel)
    expect(found).to_contain_text("and this")
    assert found.locator("script, [onclick], [href^=javascript]").count() == 0


def test_fr_view_23_replies_links_and_comments(
    channel: Any,
    interface: Interface,
) -> None:
    from playwright.sync_api import expect

    go(channel, interface, "item=ent_20&kind=link")
    target(channel).locator(".reply").get_by_role("link", name="Photo").click()
    expect(target(channel)).to_contain_text("The stairs")
    channel.go_back()  # to where the reader was, with the filter
    expect(target(channel)).to_contain_text("Answer to the stairs")
    expect(channel.get_by_label("Show", exact=True)).to_have_value("link")
    target(channel).get_by_role("link", name="the lamp room").click()
    expect(target(channel)).to_contain_text("The lamp room")
    expect(channel.get_by_label("Show", exact=True)).to_have_value("")

    go(channel, interface, "item=ent_30")
    target(channel).get_by_role("link", name="3 comments").click()
    comments = channel.get_by_role("feed", name="Comments")
    expect(comments.get_by_role("article")).to_have_count(3)
    expect(channel.locator(".post")).to_contain_text("What do you think?")
    comments.get_by_role("link", name="Good").click()
    expect(target(channel)).to_contain_text("Anna")
    channel.get_by_role("link", name="Back to all messages").click()
    expect(target(channel)).to_contain_text("What do you think?")


def test_fr_view_05_every_message_has_an_address(
    channel: Any,
    interface: Interface,
) -> None:
    from playwright.sync_api import expect

    channel.context.grant_permissions(["clipboard-read", "clipboard-write"])
    go(channel, interface, "item=ent_c102&order=oldest")
    expect(target(channel)).to_contain_text("Better")
    go(channel, interface, "item=ent_media_14_two")  # a picture opens its message
    message = target(channel)
    expect(message).to_contain_text("The stairs")
    message.get_by_role("button", name="Copy the link").click()
    copied = channel.evaluate("navigator.clipboard.readText()")
    assert copied.startswith(interface.server.origin)
    assert f"capture={CAPTURE}" in copied and "item=ent_13" in copied
    channel.goto(copied)
    expect(target(channel)).to_contain_text("The stairs")
    go(channel, interface, "item=ent_of_another_capture")
    expect(channel.get_by_text("The capture does not have this message.")).to_be_visible()
    expect(channel.get_by_role("article").first).to_contain_text("Watch 1000")


def test_fr_view_25_search_and_filters(channel: Any) -> None:
    from playwright.sync_api import expect

    field = channel.get_by_label("Search in the messages")
    field.press_sequentially("stairs", delay=20)
    expect(channel.locator("mark")).to_have_count(2)
    expect(field).to_be_focused()
    assert "1 of 2" in place(channel)
    channel.get_by_label("Show", exact=True).select_option("photo")
    expect(channel.get_by_role("article")).to_have_count(1)
    channel.reload()  # the filter is in the address
    expect(channel.get_by_role("article")).to_have_count(1)
    expect(field).to_have_value("stairs")
    channel.get_by_role("button", name="Clear the filter").click()
    expect(field).to_have_value("")
    expect(channel.get_by_role("article").first).to_contain_text("Watch 1000")
    channel.get_by_label("From").fill("2025-01-05")
    channel.get_by_label("To", exact=True).fill("2025-01-05")
    expect(channel.locator(".bar")).to_contain_text("5 Jan 2025")
    for time in channel.get_by_role("feed").locator("time").all_inner_texts():
        assert time.startswith("5 Jan 2025")
    field.fill("nothing like this")
    expect(channel.get_by_text("No messages match.")).to_be_visible()


def test_fr_view_26_the_gallery(channel: Any) -> None:
    from playwright.sync_api import expect

    parts = channel.get_by_role("navigation", name="Messages and media")
    parts.get_by_role("link", name="Photos").click()
    gallery = channel.get_by_role("group", name="Photos")
    expect(gallery.get_by_role("listitem")).to_have_count(4)
    gallery.get_by_role("button").nth(3).click()
    viewer = channel.get_by_role("dialog", name="Viewer")
    expect(viewer.get_by_role("status")).to_have_text("4 of 4")
    viewer.get_by_role("button", name="Previous").click()
    viewer.get_by_role("link", name="Message of 5 Jan 2025").click()
    expect(target(channel)).to_contain_text("The stairs")
    parts.get_by_role("link", name="Files").click()
    expect(channel.get_by_role("link", name="plan.html")).to_be_visible()


@pytest.mark.skipif(not AXE.is_file(), reason="axe-core is not installed: npm ci in ui/")
@pytest.mark.parametrize(("language", "theme"), [("en", "light"), ("ru", "dark")])
def test_nfr_a11y_01_a_channel_is_accessible(
    channel: Any,
    interface: Interface,
    language: str,
    theme: str,
) -> None:
    ask(interface, "POST", "/preferences", {"language": language, "theme": theme})
    dates = {"en": "Go to a date", "ru": "Перейти к дате"}[language]
    for query, ready in (
        ("order=oldest&kind=photo&q=stairs", "mark"),
        ("item=ent_18", "article.target"),
        ("thread=ent_30", ".post article"),
        ("show=photo", ".gallery img"),
        ("show=audio", "audio"),
        ("day=2025-01-08", "calendar"),
    ):
        go(channel, interface, query)
        if ready == "calendar":
            channel.get_by_role("button", name=dates).click()
            ready = ".calendar td button"
        channel.locator(ready).first.wait_for()
        assert axe(channel) == [], query


def test_nfr_a11y_01_a_channel_fits_a_phone(
    channel: Any,
    interface: Interface,
) -> None:
    channel.set_viewport_size({"width": 360, "height": 740})
    for query in ("item=ent_13", "thread=ent_30", "show=photo"):
        go(channel, interface, query)
        channel.locator(".stream").wait_for()
        assert channel.evaluate("document.documentElement.scrollWidth <= innerWidth"), query
