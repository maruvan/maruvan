"""The posts of a site in the pages of ``maruvan serve``, in a real browser (FR-VIEW-05,
FR-VIEW-06, FR-VIEW-40, FR-VIEW-41, FR-VIEW-43, ADR-0043)."""

# ruff: noqa: F811 -- the fixtures of the other file are parameters here

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from browser_fixture import browser_available
from channel_fixture import PROJECT
from maruvan_cli.serve import Interface
from maruvan_core.viewer import replay_assets
from site_fixture import TALK, Site
from test_cms_wordpress_hybrid import Town, town  # noqa: F401
from test_serve import ask
from test_ui_browser import AXE, axe, chromium, frame_with, interface, page  # noqa: F401

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")

SITE = Site(120)
LAMP, STORM = SITE.id("post", 10), SITE.id("post", 11)


@pytest.fixture
def blog(page: Any, interface: Interface) -> Any:
    """The page of a project with a blog."""
    SITE.write(interface.root)
    page.get_by_role("link", name="Library").click()
    page.get_by_role("link", name="Lighthouse").click()
    page.get_by_role("feed", name="Posts").wait_for()
    return page


@pytest.fixture
def go(blog: Any, interface: Interface) -> Callable[[str], None]:
    return lambda query: blog.goto(f"{interface.server.origin}/projects/{PROJECT}?{query}")


def titles(page: Any) -> list[str]:
    return list(page.locator(".entry h3").all_inner_texts())


def test_fr_view_40_the_filters_of_the_list(blog: Any) -> None:
    from playwright.sync_api import expect

    first = blog.locator(".entry h3").first
    expect(first).to_have_text("Record 119")
    blog.get_by_label("Order").select_option("oldest")
    expect(first).to_have_text("No date")
    category = blog.get_by_label("Category")
    news, city = category.locator("option").all_inner_texts()[1:3]
    assert news == "News (3)" and city.strip() == "City (1)" and city != city.strip()
    category.select_option(news)
    expect(blog.get_by_text("Found: 3")).to_be_visible()
    assert titles(blog) == ["The lamp — first night", "The storm", "Behind a password"]
    blog.get_by_label("Author").select_option("Boris Light (61)")
    expect(blog.locator(".entry")).to_have_count(1)
    blog.get_by_role("button", name="Clear the filter").click()
    blog.get_by_label("From").fill("2024-05-02")
    blog.get_by_label("To", exact=True).fill("2024-05-04")
    expect(blog.locator(".entry")).to_have_count(2)
    # a name in the list is a filter too
    blog.get_by_role("link", name="lamp (lamp-2)").click()
    expect(blog.locator(".entry h3")).to_have_text(["The storm"])
    blog.go_back()
    expect(blog.locator(".entry")).to_have_count(2)


def test_fr_view_40_a_search_marks_the_words(blog: Any) -> None:
    from playwright.sync_api import expect

    blog.get_by_label("Search in the posts").fill("schooner")
    expect(blog.locator(".entry mark")).to_have_text("schooner")
    blog.get_by_role("link", name="The storm").click()
    expect(blog.locator(".document mark")).to_have_text("schooner")
    blog.get_by_role("link", name="Back to the list").click()
    expect(blog.get_by_label("Search in the posts")).to_have_value("schooner")
    blog.get_by_label("Search in the posts").fill("nothing-like-it")
    expect(blog.get_by_text("Nothing matches.")).to_be_visible()


def test_fr_view_40_many_tags_are_typed(page: Any, interface: Interface) -> None:
    from playwright.sync_api import expect

    many = Site()
    for n in range(250):
        many.term("post_tag", 1000 + n, f"word {n}", f"word-{n}")
    many.post(90, "All words", "<p>x</p>", day=9, tags=[1000 + n for n in range(250)])
    many.post(91, "One word", "<p>y</p>", day=10, tags=[1249])
    many.write(interface.root)
    page.get_by_role("link", name="Library").click()
    page.get_by_role("link", name="Lighthouse").click()
    tag = page.get_by_label("Tag")
    expect(tag).to_have_attribute("placeholder", "All tags")
    tag.press_sequentially("word 24", delay=20)
    expect(page.locator(".entry h3")).to_have_text(["All words"])
    tag.press_sequentially("9")  # the field keeps the focus and the words
    expect(page.locator(".entry h3")).to_have_text(["One word", "All words"])
    expect(page.get_by_label("Tag")).to_have_value("word 249")
    page.get_by_label("Tag").fill("")
    expect(page.locator(".entry")).to_have_count(7)
    page.get_by_label("Tag").fill("no such word")
    page.get_by_label("Tag").blur()
    expect(page.get_by_label("Tag")).to_have_value("")  # words that name nothing are no filter
    expect(page.locator(".entry")).to_have_count(7)


def test_fr_view_40_pages_and_the_pages_inside_them(blog: Any) -> None:
    from playwright.sync_api import expect

    blog.get_by_role("navigation", name="Parts of the site").get_by_role(
        "link", name=re.compile("Pages")
    ).click()
    pages = blog.get_by_role("feed", name="Pages")
    expect(pages.locator("h3")).to_have_text(["Contacts", "About", "Team", "History"])
    expect(pages.locator("article").nth(3)).to_have_attribute("data-depth", "2")
    pages.get_by_role("link", name="Team").click()
    expect(blog.get_by_role("heading", name="Team")).to_be_visible()
    expect(blog.get_by_role("navigation", name="Where you are")).to_have_text("About")
    blog.get_by_role("link", name="History").click()
    expect(blog.get_by_role("heading", name="History")).to_be_focused()
    blog.get_by_role("link", name="Back to the list").click()
    expect(pages.get_by_role("link", name="History")).to_be_in_viewport()


def test_fr_view_41_a_post_with_its_media(blog: Any, go: Callable[[str], None]) -> None:
    from playwright.sync_api import expect

    go(f"item={LAMP}")
    expect(blog.get_by_role("heading", name="The lamp — first night")).to_be_visible()
    text = blog.locator(".document").first
    expect(text.get_by_role("img", name="The tower")).to_have_js_property("naturalWidth", 96)
    expect(text.locator("audio")).to_have_js_property("duration", 1)
    expect(text.locator("th").first).to_have_attribute("colspan", "2")
    expect(text.get_by_role("link", name="a tower")).to_have_attribute(
        "href", "https://example.com/tower"
    )
    assert text.locator("script, iframe, [onclick]").count() == 0
    # links lead through the capture, and "back" returns
    text.get_by_role("link", name="who we are").click()
    expect(blog.get_by_role("heading", name="About")).to_be_focused()
    blog.go_back()
    text.get_by_role("link", name="Keepers").click()  # a picture that is a link
    expect(blog.get_by_role("heading", name="Team")).to_be_visible()
    blog.go_back()
    text.get_by_role("link", name="The report").click()
    expect(blog.get_by_role("heading", name="The report")).to_be_visible()
    blog.get_by_role("link", name="About", exact=True).click()  # the page it belongs to
    expect(blog.get_by_role("heading", name="About", exact=True)).to_be_visible()
    go(f"item={SITE.id('post', 12)}")
    expect(blog.get_by_text("This post is behind a password.")).to_be_visible()


def test_fr_view_41_comments(blog: Any, go: Callable[[str], None]) -> None:
    from playwright.sync_api import expect

    go(f"item={LAMP}")
    comments = blog.get_by_role("region", name="Comments")
    expect(comments.get_by_role("listitem")).to_have_count(3)
    expect(comments.get_by_role("listitem").nth(1)).to_contain_text("in reply to Ivan")
    expect(comments.get_by_role("listitem").nth(1)).to_have_attribute("data-depth", "1")
    blog.get_by_role("link", name="the answer").click()  # a link to a comment
    expect(comments.get_by_role("listitem").nth(1)).to_be_focused()


def test_fr_view_41_a_long_talk_opens_at_a_comment(page: Any, interface: Interface) -> None:
    from playwright.sync_api import expect

    made = Site()
    for n in range(TALK, 130):
        made.comment(200 + n, 14, f"Guest {n}", f"<p>Opinion {n}</p>")
    made.write(interface.root)
    page.goto(f"{interface.server.origin}/projects/{PROJECT}?item={made.id('comment', 270)}")
    comments = page.get_by_role("region", name="Comments")
    target = comments.get_by_role("listitem").filter(has_text="Opinion 70")
    expect(target).to_be_focused()
    expect(target).to_be_in_viewport()
    expect(comments.get_by_role("listitem")).to_have_count(50)
    comments.get_by_role("button", name="Show the comments before these: 50").click()
    expect(comments.get_by_role("listitem").first).to_contain_text("Guest 0")
    comments.get_by_role("button", name="Show the rest of the comments: 30").click()
    expect(comments.get_by_role("listitem")).to_have_count(130)
    expect(comments.get_by_role("button")).to_have_count(0)


def test_fr_view_05_back_returns_to_the_place(blog: Any, go: Callable[[str], None]) -> None:
    from playwright.sync_api import expect

    go("at=70")
    later = blog.get_by_role("link", name="Record 46", exact=True)
    expect(later).to_be_in_viewport()
    later.click()
    expect(blog.get_by_role("heading", name="Record 46")).to_be_focused()
    blog.get_by_role("link", name="Next", exact=True).click()
    expect(blog.get_by_role("heading", name="Record 45")).to_be_focused()
    for _ in range(2):
        blog.go_back()
    expect(later).to_be_in_viewport()
    go("item=ent_nothing")
    expect(blog.get_by_text("The capture does not have this post.")).to_be_visible()
    blog.get_by_role("link", name="Back to the list").click()
    expect(blog.locator(".entry h3").first).to_have_text("Record 119")


def test_fr_view_43_the_media_library(blog: Any, go: Callable[[str], None]) -> None:
    from playwright.sync_api import expect

    blog.get_by_role("navigation", name="Parts of the site").get_by_role(
        "link", name=re.compile("Media")
    ).click()
    names = blog.locator(".tiles .name")
    expect(names).to_have_text(["Keepers", "A lost picture", "The horn", "The report", "The tower"])
    expect(blog.locator(".tiles img").first).to_have_js_property("complete", True)
    blog.get_by_label("Type").select_option("image")
    expect(names).to_have_count(3)
    blog.get_by_role("button", name="Reverse order").click()
    expect(names.first).to_have_text("The tower")
    names.first.click()
    expect(blog.get_by_role("heading", name="The tower")).to_be_visible()
    blog.get_by_role("link", name="Next", exact=True).click()  # of the pictures only
    expect(blog.get_by_role("heading", name="A lost picture")).to_be_visible()
    blog.go_back()
    blog.get_by_role("link", name="The lamp — first night").click()
    expect(blog.get_by_role("heading", name="The lamp — first night")).to_be_visible()
    # the address of a medium opens the library
    go(f"item={SITE.id('media', 22)}")
    expect(blog.get_by_role("heading", name="The horn")).to_be_visible()
    blog.get_by_role("link", name="All files").click()
    expect(names).to_have_count(5)
    blog.get_by_role("button", name="Tiles").click()
    expect(blog.locator(".lines .name")).to_have_count(5)
    blog.get_by_label("Search by name").fill("report.pdf")
    expect(blog.locator(".lines .name")).to_have_text(["The report"])


@pytest.mark.skipif(sys.platform == "win32", reason="the fake wparc is a script")
@pytest.mark.skipif(replay_assets() is None, reason="needs maruvan-replay")
def test_fr_view_42_a_post_opens_as_it_looked(page: Any, interface: Interface, town: Town) -> None:
    from playwright.sync_api import expect

    with ThreadPoolExecutor(1) as other:  # Playwright has an event loop in this one
        assert other.submit(town.run).result().exit_code == 0
    assert town.storage == interface.root
    page.get_by_role("link", name="Library").click()
    page.get_by_role("link", name="Folders").click()
    page.get_by_role("link", name="Record posts/2").click()
    expect(page.get_by_role("heading", name="Record posts/2")).to_be_visible()
    page.get_by_role("link", name="Open the web version").click()
    expect(page.get_by_label("Show as")).to_have_value("replay")
    copy = frame_with(page, "Record posts/2")
    assert copy.get_by_role("link", name="May").count() == 1  # a link of the page, not of the API
    page.go_back()
    expect(page.get_by_role("heading", name="Record posts/2")).to_be_visible()
    expect(page.get_by_label("Show as")).to_have_value("posts")


@pytest.mark.skipif(not AXE.is_file(), reason="axe-core is not installed: npm ci in ui/")
@pytest.mark.parametrize(("language", "theme"), [("en", "light"), ("ru", "dark")])
def test_nfr_a11y_01_the_posts(
    blog: Any, go: Callable[[str], None], interface: Interface, language: str, theme: str
) -> None:
    ask(interface, "POST", "/preferences", {"language": language, "theme": theme})
    for query, ready in (
        ("order=oldest", ".entry img"),
        ("q=schooner", ".entry mark"),
        ("part=pages", ".entry"),
        (f"item={LAMP}", ".comment"),
        (f"item={STORM}", ".featured"),
        (f"item={SITE.id('page', 31)}", ".path"),
        ("part=media", ".tiles img"),
        (f"item={SITE.id('media', 20)}", ".one-file dl"),
    ):
        go(query)
        blog.locator(ready).first.wait_for()
        assert axe(blog) == [], query


def test_nfr_a11y_01_posts_fit_a_phone(blog: Any, go: Callable[[str], None]) -> None:
    blog.set_viewport_size({"width": 360, "height": 740})
    for query, ready in (
        ("order=oldest", ".entry img"),
        ("part=pages", ".entry"),
        (f"item={LAMP}", ".comment"),
        ("part=media", ".tiles"),
    ):
        go(query)
        blog.locator(ready).first.wait_for()
        assert blog.evaluate("document.documentElement.scrollWidth <= innerWidth"), query
