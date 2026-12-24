"""The posts of a site in the API of ``maruvan serve`` (FR-VIEW-06, FR-VIEW-40, FR-VIEW-41,
FR-VIEW-43, ADR-0043)."""

from __future__ import annotations

import statistics
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from channel_fixture import CAPTURE
from folder_fixture import Folder
from maruvan_cli.serve import Interface
from maruvan_cli.serve.routes import ROUTES
from site_fixture import TALK, Site
from test_serve import ask
from test_serve_feed import get

POSTS = f"/captures/{CAPTURE}/posts"
FILES = f"/captures/{CAPTURE}/files"
SITE = Site(60)
LAMP, STORM = SITE.id("post", 10), SITE.id("post", 11)
PHOTO = SITE.id("media", 20)


@pytest.fixture(scope="module")
def interface(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Interface]:
    root = tmp_path_factory.mktemp("blog") / "storage"
    SITE.write(root)
    with Interface(root, verify_every=0) as running:
        yield running


def test_fr_view_06_a_site_from_its_cms_opens_as_posts(interface: Interface) -> None:
    status, view = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"language": "en"})
    assert status == 200
    assert (view["mode"], view["url"], view["can_posts"]) == ("posts", None, True)
    assert not view["can_feed"] and not view["can_files"]
    _, plain = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"mode": "static"})
    assert plain["mode"] == "static" and plain["url"] and plain["can_posts"]
    status, document = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"mode": "files"})
    assert (status, document["error"]["code"]) == (400, "usage")


def test_fr_view_06_a_folder_has_no_posts(tmp_path: Path) -> None:
    Folder().write(tmp_path / "storage")
    with Interface(tmp_path / "storage", verify_every=0) as interface:
        assert ask(interface, "GET", POSTS)[0] == 400
        status, document = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"mode": "posts"})
        assert (status, document["error"]["code"]) == (400, "usage")


def test_fr_view_40_posts_and_their_filters(interface: Interface) -> None:
    _, about = ask(interface, "GET", POSTS)
    assert (about["posts"], about["pages"], about["media"]) == (65, 4, 5)
    _, terms = ask(interface, "GET", f"{POSTS}/terms?kind=category")
    news = next(term for term in terms["terms"] if term["name"] == "News")
    _, page = ask(interface, "GET", f"{POSTS}/list?category={news['id']}&oldest=true")
    assert [post["id"] for post in page["posts"]][:2] == [LAMP, STORM]
    picture = page["posts"][0]["picture"]
    assert picture["id"] == PHOTO
    assert picture["url"].startswith(interface.files.base_url)
    assert get(picture["url"])[1].startswith(b"\x89PNG")
    _, pages = ask(interface, "GET", f"{POSTS}/list?kind=page&limit=2")
    assert (pages["total"], [post["title"] for post in pages["posts"]]) == (
        4,
        ["Contacts", "About"],
    )
    _, none = ask(interface, "GET", f"{POSTS}/list?q=%20&since=2024-05-02&until=2024-05-03")
    assert [post["id"] for post in none["posts"]] == [STORM]  # no words are no filter


def test_fr_view_41_a_post_with_its_media_and_comments(interface: Interface) -> None:
    _, item = ask(interface, "GET", f"{POSTS}/item?item={LAMP}")
    shown = {node["kind"]: node for node in item["nodes"] if node["item"]}
    assert set(shown) == {"image", "audio"}
    response, sound = get(shown["audio"]["file_url"])
    assert response.headers["Content-Type"] == "audio/wav" and sound.startswith(b"RIFF")
    assert "sandbox" in response.headers["Content-Security-Policy"]
    _, comments = ask(interface, "GET", f"{POSTS}/comments?item={LAMP}&offset=1&limit=1")
    assert (comments["total"], comments["comments"][0]["answers"]) == (3, "Ivan")
    _, place = ask(interface, "GET", f"{POSTS}/place?item={SITE.id('comment', 235)}")
    assert place == {"kind": "post", "item": SITE.id("post", 14), "comment": TALK - 6}


def test_fr_view_43_the_media_library_has_the_paths_of_files(interface: Interface) -> None:
    _, page = ask(interface, "GET", f"{FILES}/list?type=image&sort=date&reverse=true")
    assert [one["name"] for one in page["entries"]] == ["Keepers", "A lost picture", "The tower"]
    _, item = ask(interface, "GET", f"{FILES}/item?item={PHOTO}&type=image")
    assert item["owner"]["id"] == LAMP and item["description"].startswith("The tower at dusk")
    response, _ = get(f"{item['file_url']}?download")
    assert "The%20tower.png" in response.headers["Content-Disposition"]


def test_what_the_capture_does_not_have_is_said(interface: Interface) -> None:
    for path, status, code in (
        (f"{POSTS}/item?item=ent_nothing", 404, "not_found"),
        (f"{POSTS}/item?item={PHOTO}", 404, "not_found"),
        (f"{POSTS}/place?item=ent_nothing", 404, "not_found"),
        (f"{POSTS}/item", 422, "invalid_request"),
        (f"{POSTS}/terms?kind=smell", 422, "invalid_request"),
        (f"{POSTS}/list?limit=1000", 422, "invalid_request"),
        (f"{POSTS}/list?since=yesterday", 422, "invalid_request"),
        ("/captures/cap_nothing/posts", 404, "not_found"),
    ):
        answer = ask(interface, "GET", path)
        assert (answer[0], answer[1]["error"]["code"]) == (status, code), path
    # only media that were saved are given as files
    for entity_id in (LAMP, SITE.id("media", 23), "ent_nothing"):
        address = f"{interface.files.base_url}{CAPTURE}/media/{entity_id}/x"
        assert get(address)[0].status == 404


def test_nfr_perf_01_a_big_site_is_answered_fast(tmp_path: Path) -> None:
    """The paths of posts in ``ROUTES``, which ``test_serve.py`` leaves out."""
    made = Site(5000)
    made.write(tmp_path / "storage")
    category, author = made.id("taxonomy", "category:5"), made.id("account", 1)
    queries = {
        "/posts": [""],
        "/posts/list": [
            "offset=2500",
            f"category={category}&author={author}&since=2025-01-01",
            "q=keeper&offset=4000",
            "kind=page",
        ],
        "/posts/terms": ["kind=tag", "kind=tag&q=tag"],
        "/posts/place": [f"item={made.id('comment', 235)}"],
        "/posts/item": [f"item={made.id('post', 4000)}&category={category}", f"item={LAMP}"],
        "/posts/comments": [f"item={made.id('post', 14)}&offset=20"],
    }
    named = {route.path.partition("{capture_id}")[2] for route in ROUTES if "/posts" in route.path}
    assert named == set(queries)
    paths = [
        f"/captures/{CAPTURE}{path}?{query}" for path, each in queries.items() for query in each
    ]
    times: dict[str, list[float]] = {}
    with Interface(tmp_path / "storage", verify_every=0) as interface:
        for path in paths:  # the first one reads the whole capture
            assert ask(interface, "GET", path)[0] == 200, path
        for _ in range(10):
            for path in paths:
                began = time.monotonic()
                assert ask(interface, "GET", path)[0] == 200, path
                times.setdefault(path, []).append(time.monotonic() - began)
    everything = [seconds for each in times.values() for seconds in each]
    slowest = {path: round(max(each), 3) for path, each in times.items()}
    assert statistics.quantiles(everything, n=20)[-1] <= 0.2, slowest  # p95
