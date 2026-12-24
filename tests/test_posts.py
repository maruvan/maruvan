"""The posts and pages of a site in the core (FR-VIEW-40, FR-VIEW-41, ADR-0043)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from channel_fixture import Channel, write_capture
from folder_fixture import Folder
from maruvan_core.errors import UsageError
from maruvan_core.files import Files
from maruvan_core.posts import PostFilters, Posts, is_posts, page_key
from maruvan_core.storage import Storage
from site_fixture import HOME, PLAIN, TALK, Site

SITE = Site(60)
LAMP, STORM, LOCKED, UNDATED, TALKED = (SITE.id("post", n) for n in range(10, 15))
ABOUT, TEAM, HISTORY, CONTACTS = (SITE.id("page", n) for n in range(30, 34))
PHOTO, REPORT, HORN, LOST, SECOND = (SITE.id("media", n) for n in range(20, 25))
NEWS, CITY, STORMS = (SITE.id("taxonomy", f"category:{n}") for n in (3, 4, 5))


@pytest.fixture(scope="module")
def blog(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Storage]:
    storage = tmp_path_factory.mktemp("posts") / "storage"
    return SITE.write(storage), Storage(storage)


@pytest.fixture(scope="module")
def posts(blog: tuple[Path, Storage]) -> Iterator[Posts]:
    opened = Posts(*blog)
    yield opened
    opened.close()


@pytest.fixture
def opened(tmp_path: Path) -> Iterator[Callable[..., Posts]]:
    """Opens a capture made by the test."""
    kept: list[Posts] = []

    def make(made: Site, entities: list[dict[str, Any]] | None = None) -> Posts:
        capture = made.write(tmp_path / "storage", entities=entities)
        kept.append(Posts(capture, Storage(tmp_path / "storage")))
        return kept[-1]

    yield make
    for one in kept:
        one.close()


def titles(page: dict[str, Any]) -> list[str]:
    return [post["title"] for post in page["posts"]]


def found(posts: Posts, **filters: Any) -> list[str]:
    page = posts.page(filters=PostFilters(**filters), limit=100)
    assert page["total"] == len(page["posts"])
    return titles(page)


def details(posts: Posts, entity_id: str, **more: Any) -> dict[str, Any]:
    item = posts.item(entity_id, **more)
    assert item is not None
    return item


def words(runs: list[dict[str, Any]]) -> str:
    return "".join(run["text"] for run in runs)


def everything(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The nodes of a text at any depth."""
    return [one for node in nodes for one in (node, *everything(node["children"]))]


# --- which captures -------------------------------------------------------------------------


def test_fr_view_06_captures_of_a_cms_are_told_by_what_they_have(
    blog: tuple[Path, Storage], tmp_path: Path
) -> None:
    assert is_posts(blog[0])
    assert not is_posts(Channel().write(tmp_path / "channel"))
    assert not is_posts(Folder().write(tmp_path / "folder"))
    pages = [{"id": "ent_p", "kind": "page", "native_id": "1", "title": "Home"}]
    for strategy, expected in (("cms.wordpress.api", True), ("wiki.mediawiki.api", False)):
        capture = write_capture(
            tmp_path / strategy,
            {},
            pages,
            url=HOME,
            resource_type="website",
            strategy=strategy,
        )
        assert is_posts(capture) is expected


# --- the list -------------------------------------------------------------------------------


def test_fr_view_40_what_the_capture_has(posts: Posts) -> None:
    assert posts.about() == {
        "posts": 65,
        "pages": 4,
        "media": 5,
        "comments": 3 + TALK,
        "first_day": "2024-05-01",
        "last_day": "2024-07-29",
        "terms": {"category": 3, "tag": 22, "author": 3},
    }


def test_fr_view_40_the_newest_first_and_the_oldest_first(posts: Posts) -> None:
    newest = titles(posts.page(limit=100))
    assert newest[:2] == ["Record 59", "Record 58"]
    assert newest[-6:] == [
        "Record 0",
        "A long talk",
        "Behind a password",
        "The storm",
        "The lamp — first night",
        "No date",
    ]
    assert titles(posts.page(oldest=True, limit=100)) == newest[::-1]
    part = posts.page(offset=58, limit=4)
    assert (part["total"], part["offset"], titles(part)) == (65, 58, newest[58:62])


def test_fr_view_40_a_line_of_the_list(posts: Posts) -> None:
    lines = {post["id"]: post for post in posts.page(limit=100)["posts"]}
    lamp = lines[LAMP]
    assert lamp["url"] == f"{HOME}/2024/05/lamp/"
    assert lamp["created_at"] == "2024-05-01T09:00:00+00:00"
    assert lamp["author"] == {"id": SITE.id("account", 1), "name": "Anna Keeper"}
    assert lamp["categories"] == [{"id": CITY, "name": "City"}]
    assert (lamp["picture"], lamp["comments"], lamp["protected"]) == (PHOTO, 3, False)
    assert words(lamp["summary"]) == "How the lamp was lit […]"
    # two tags with one name, and an author whose name the site keeps to itself
    assert [tag["name"] for tag in lines[STORM]["tags"]] == ["lamp (lamp)", "lamp (lamp-2)"]
    assert lines[UNDATED]["author"]["name"] == "#9"
    assert lines[UNDATED]["created_at"] is None
    assert lines[LOCKED]["protected"] and lines[LOCKED]["summary"] == []
    beginning = words(lines[STORM]["summary"])
    assert beginning.startswith("Rain and wind") and beginning.endswith("…")
    assert len(beginning) <= 301


def test_fr_view_40_categories_tags_and_authors(posts: Posts) -> None:
    # a category has what is in the categories inside it
    assert found(posts, category=NEWS) == [
        "Behind a password",
        "The storm",
        "The lamp — first night",
    ]
    assert found(posts, category=CITY) == ["The lamp — first night"]
    assert found(posts, tag=SITE.id("taxonomy", "post_tag:8")) == ["The storm"]
    assert found(posts, author="author:9") == ["No date"]
    boris = SITE.id("account", 2)
    assert found(posts, category=STORMS, author=boris)[-1] == "The storm"
    assert len(found(posts, author=boris)) == 31
    assert found(posts, category="ent_nothing") == []


def test_fr_view_40_days_and_words(posts: Posts) -> None:
    assert found(posts, since="2024-05-02", until="2024-05-04") == [
        "Behind a password",
        "The storm",
    ]
    assert found(posts, since="2024-07-29") == ["Record 59"]
    assert found(posts, query="record", until="2024-05-31") == ["Record 0"]
    assert found(posts, query="nothing-like-it") == []
    with pytest.raises(UsageError):
        PostFilters(since="yesterday")


def test_a_search_shows_the_words_that_it_found(posts: Posts) -> None:
    (storm,) = posts.page(filters=PostFilters(query="schooner"))["posts"]
    marked = [run["text"] for run in storm["summary"] if "found" in run["marks"]]
    assert marked == ["schooner"]
    assert words(storm["summary"]).startswith("…")  # the place is far from the beginning
    item = details(posts, STORM, filters=PostFilters(query="schooner"))
    runs = [run for node in item["nodes"] for run in node["runs"]]
    assert [run["text"] for run in runs if "found" in run["marks"]] == ["schooner"]
    (lamp,) = posts.page(filters=PostFilters(query='"first night"'))["posts"]
    assert "found" in lamp["title_runs"][-1]["marks"]


def test_fr_view_40_what_posts_are_filed_under(posts: Posts) -> None:
    categories = posts.terms("category")
    assert [(one["name"], one["depth"], one["posts"]) for one in categories["terms"]] == [
        ("News", 0, 3),
        ("City", 1, 1),
        ("Storms", 0, 21),
    ]  # and no category without posts
    tags = posts.terms("tag", limit=5, chosen=SITE.id("taxonomy", "post_tag:8"))
    assert (tags["total"], len(tags["terms"])) == (22, 5)
    assert tags["terms"][0]["posts"] == 2  # not all: those with most posts
    assert tags["chosen"]["name"] == "lamp (lamp-2)"
    assert [one["name"] for one in posts.terms("tag", query="TAG 39")["terms"]] == ["tag 39"]
    # the name itself comes before the longer ones with more posts
    assert posts.terms("tag", query="Tag 3", limit=1)["terms"][0]["name"] == "tag 3"
    assert posts.terms("tag", query="lamp (lamp-2)")["total"] == 1
    assert posts.terms("author", query="light")["terms"][0]["name"] == "Boris Light"
    assert posts.terms("author", chosen="ent_nothing")["chosen"] is None


def test_fr_view_40_pages_stand_in_the_order_of_the_site(posts: Posts) -> None:
    pages = posts.page("page")
    assert [(one["title"], one["depth"]) for one in pages["posts"]] == [
        ("Contacts", 0),
        ("About", 0),
        ("Team", 1),
        ("History", 2),
    ]
    assert all(one["path"] == [] for one in pages["posts"])
    (history,) = posts.page("page", filters=PostFilters(query="1901"))["posts"]
    assert [one["title"] for one in history["path"]] == ["About", "Team"]


# --- one post -------------------------------------------------------------------------------


def test_fr_view_41_a_post_comes_as_data(posts: Posts) -> None:
    item = details(posts, LAMP)
    nodes = item["nodes"]
    links = {run["text"]: run for run in nodes[1]["runs"] if run["href"]}
    # links to the same site open in the capture, whatever their scheme and marks are
    assert links["the storm"]["item"] == STORM
    assert links["who we are"]["item"] == ABOUT
    assert links["the answer"]["item"] == SITE.id("comment", 41)
    assert links["a tower"]["item"] is None
    # the smaller copy of a picture is the saved picture
    kinds = [node["kind"] for node in nodes]
    assert kinds[:5] == ["heading", "text", "image", "caption", "image"]
    assert (nodes[2]["item"], nodes[4]["item"]) == (PHOTO, SECOND)
    assert nodes[4]["runs"][0]["item"] == TEAM  # a picture that is a link
    assert nodes[5]["runs"][0]["item"] == REPORT
    assert next(node for node in nodes if node["kind"] == "audio")["item"] == HORN
    # what was not saved is a link, and nothing of the page runs
    assert "https://tracker.example.com/pixel.gif" in str(nodes)
    assert not any("tracker" in str(node["item"]) for node in everything(nodes))
    assert "alert" not in str(nodes)
    table = next(node for node in nodes if node["kind"] == "table")
    assert [node["kind"] for node in table["children"]] == ["caption", "row", "row"]
    assert table["children"][1]["children"][0]["columns"] == 2
    assert item["edited_at"] == "2024-05-03T09:00:00+00:00"
    assert (item["cut"], item["picture"]) == (False, None)  # the text shows the picture itself
    assert "content_html" not in item["entity"] and "text" not in item["entity"]
    assert details(posts, STORM)["picture"] == SECOND


def test_a_post_knows_its_place_in_what_was_filtered(posts: Posts) -> None:
    storm = details(posts, STORM)
    assert storm["place"] == 62
    assert storm["previous"] == {"id": LOCKED, "title": "Behind a password"}
    assert storm["next"]["id"] == LAMP
    news = details(posts, STORM, filters=PostFilters(category=STORMS))
    assert (news["place"], news["previous"]["title"], news["next"]) == (20, "Record 0", None)
    back = details(posts, STORM, oldest=True)
    assert (back["place"], back["previous"]["id"]) == (2, LAMP)
    assert details(posts, LOCKED)["nodes"] == []


def test_fr_view_40_a_page_knows_the_pages_around_it(posts: Posts) -> None:
    team = details(posts, TEAM)
    assert team["path"] == [{"id": ABOUT, "title": "About"}]
    assert team["inside"] == [{"id": HISTORY, "title": "History"}]
    assert (team["previous"]["id"], team["next"]["id"]) == (ABOUT, HISTORY)
    assert details(posts, CONTACTS)["previous"] is None


def test_fr_view_41_comments_stand_after_what_they_answer(posts: Posts) -> None:
    comments = posts.comments(LAMP)
    assert [(one["author"], one["depth"], one["answers"]) for one in comments["comments"]] == [
        ("Ivan", 0, None),
        ("Anna Keeper", 1, "Ivan"),
        ("Olga", 0, None),
    ]
    first = comments["comments"][0]
    assert words(first["nodes"][0]["runs"]) == "Thank you!"
    assert first["url"] == f"{HOME}/2024/05/lamp/#comment-40"
    part = posts.comments(TALKED, offset=30, limit=5)
    assert (part["total"], part["offset"], len(part["comments"])) == (TALK, 30, 5)
    assert part["comments"][0]["author"] == "Guest 30"
    assert posts.comments("ent_nothing") == {"total": 0, "offset": 0, "comments": []}


def test_fr_view_05_every_entity_has_a_place(posts: Posts) -> None:
    assert posts.place(STORM) == {"kind": "post", "item": STORM, "comment": None}
    assert posts.place(TEAM) == {"kind": "page", "item": TEAM, "comment": None}
    assert posts.place(SITE.id("comment", 235)) == {
        "kind": "post",
        "item": TALKED,
        "comment": 35,
    }
    assert posts.place(PHOTO) == {"kind": "media", "item": PHOTO, "comment": None}
    assert posts.place(NEWS) is None and posts.place("ent_nothing") is None
    assert posts.item(PHOTO) is None and posts.item("ent_nothing") is None


def test_files_of_media(posts: Posts, blog: tuple[Path, Storage]) -> None:
    file = posts.file(PHOTO)
    assert file is not None
    assert file[0].read_bytes().startswith(b"\x89PNG")
    assert file[1:] == ("image/png", "The tower.png")
    assert posts.file(LOST) is None and posts.file(LAMP) is None and posts.file("ent_no") is None


def test_fr_view_43_the_media_library_is_a_list_of_files(blog: tuple[Path, Storage]) -> None:
    files = Files(*blog)
    try:
        assert files.about()["types"] == {"audio": 1, "image": 3, "pdf": 1}
        page = files.page(sort="date", reverse=True)
        assert page is not None
        assert [(one["name"], one["type"], one["ending"]) for one in page["entries"]] == [
            ("Keepers", "image", "png"),
            ("A lost picture", "image", ""),
            ("The horn", "audio", "wav"),
            ("The report", "pdf", "pdf"),
            ("The tower", "image", "png"),
        ]
        pictures = files.page(kind="image", sort="date", reverse=True)
        assert pictures is not None and pictures["total"] == 3
        tower = files.item(PHOTO, kind="image", sort="date", reverse=True)
        assert tower is not None
        assert tower["owner"] == {"id": LAMP, "kind": "post", "name": "The lamp — first night"}
        assert (tower["previous"]["name"], tower["place"]) == ("A lost picture", 2)
        named = files.page(query="report.pdf")  # the name of the file, not only the title
        assert named is not None and named["total"] == 1
    finally:
        files.close()


# --- captures of others ---------------------------------------------------------------------


def test_wrong_parents_hide_nothing(opened: Callable[..., Posts]) -> None:
    made = Site()
    entities = made.entities()
    by_id = {entity["id"]: entity for entity in entities}
    by_id[ABOUT]["parent_id"] = HISTORY  # three pages in a circle
    by_id[CONTACTS]["parent_id"] = LAMP  # not a page
    by_id[NEWS]["parent_id"] = CITY
    by_id[SITE.id("comment", 40)]["reply_to_id"] = SITE.id("comment", 41)
    by_id[SITE.id("comment", 42)]["reply_to_id"] = SITE.id("comment", 200)  # of another post
    entities.append({"id": "ent_x", "kind": "comment", "parent_id": PHOTO, "text": "nice"})
    posts = opened(made, entities)
    pages = posts.page("page")
    assert sorted(titles(pages)) == ["About", "Contacts", "History", "Team"]
    assert all(details(posts, one["id"])["path"] is not None for one in pages["posts"])
    assert {one["name"] for one in posts.terms("category")["terms"]} == {"News", "City", "Storms"}
    assert len(found(posts, category=CITY)) >= 1
    comments = posts.comments(LAMP)["comments"]
    assert sorted(one["author"] for one in comments) == ["Anna Keeper", "Ivan", "Olga"]
    assert posts.about()["comments"] == 3 + TALK  # the comment on a picture has no place here


def test_fields_of_a_wrong_kind_are_no_error(opened: Callable[..., Posts]) -> None:
    entities: list[dict[str, Any]] = [
        {"id": "ent_1", "kind": "post"},
        {
            "id": "ent_2",
            "kind": "post",
            "title": "Odd",
            "url": "javascript:alert(1)",
            "created_at": "not a date",
            "author": {"name": "Somebody"},
            "content_html": "<a href='http://[x'>a</a><a href='#comment-1'>b</a><img src='//x/y'>",
            "attachments": [{"role": "featured_media", "entity_id": None}],
            "extra": {"categories": 5, "tags": [None], "excerpt": "short", "menu_order": "x"},
        },
        {"id": "ent_2", "kind": "post", "title": "The same id again"},
        {"id": "ent_3", "kind": "comment", "parent_id": "ent_2", "reply_to_id": "ent_3"},
        {"id": "ent_4", "kind": "taxonomy", "native_id": "category:5"},
    ]
    posts = opened(Site(), entities)
    assert titles(posts.page()) == ["Odd", None]
    odd = details(posts, "ent_2")
    assert (odd["url"], odd["created_at"], words(odd["summary"])) == (None, None, "short")
    assert odd["author"] == {"id": "author:Somebody", "name": "Somebody"}
    assert posts.comments("ent_2")["total"] == 1


def test_a_very_long_post_is_cut(opened: Callable[..., Posts]) -> None:
    made = Site()
    made.rows["post"].clear()
    made.post(90, "Long", "<p>A line of the log.</p>" * 60_000)
    item = details(opened(made), made.id("post", 90))
    assert item["cut"] and len(item["nodes"]) > 30_000


@pytest.mark.parametrize(
    ("address", "key"),
    [
        ("https://www.Example.org/a/b/", "example.org/a/b"),
        ("http://example.org/a/b?utm_source=x#part", "example.org/a/b"),
        ("https://example.org/?p=12&preview=1", "example.org?p=12"),
        ("https://example.org:443/a", "example.org/a"),
        ("https://example.org:8443/a", "example.org:8443/a"),
        ("https://example.org/a/#comment-7", "example.org/a#comment-7"),
        ("https://example.org/%D0%B0/", "example.org/а"),
        ("ftp://example.org/a", None),
        ("/a/b", None),
        ("https://[x", None),
        (None, None),
    ],
)
def test_addresses_of_one_page_have_one_key(address: str | None, key: str | None) -> None:
    assert page_key(address) == key


def test_nfr_perf_08_a_big_site(tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    capture = Site(20_000).write(storage)
    began = time.monotonic()
    posts = Posts(capture, Storage(storage))
    try:
        assert time.monotonic() - began < 10
        filters = PostFilters(category=STORMS, author=SITE.id("account", 1), since="2030-01-01")
        began = time.monotonic()
        posts.page(offset=15_000)
        page = posts.page(filters=filters, limit=30)
        details(posts, SITE.id("post", PLAIN + 12_000), filters=filters)
        posts.terms("tag")
        assert time.monotonic() - began < 1
        assert page["total"] > 1000
    finally:
        posts.close()
