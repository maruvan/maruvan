"""Strategy ``cms.wordpress.hybrid``: the data of the API and a web copy in one capture
(catalog 1.4, AC-06, FR-STR-10, ADR-0064).

The site is the local fake WordPress of ``wordpress_fixture`` with pages made of its records:
no test reaches a real site.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import zipfile
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import ValidationError

import wordpress_fixture as wp
from blog_fixture import Blog
from browser_fixture import browser_available
from chain_fixture import source_id
from maruvan_cli.serve.views import Views
from maruvan_core.context import JobContext
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.export import export_capture, iter_entities
from maruvan_core.http import HttpSession
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.posts import Posts
from maruvan_core.storage import Storage
from maruvan_core.verify import verify_capture
from maruvan_core.viewer import is_website, replay_assets
from maruvan_core.wacz import saved_page
from maruvan_strategies.web_copy import first_pages
from maruvan_strategies.wordpress.api import CmsWordpressApi
from maruvan_strategies.wordpress.hybrid import (
    REFUSED,
    CmsWordpressHybrid,
    CmsWordpressHybridOptions,
)
from maruvan_strategies.wordpress.wparc import Site

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake wparc is a script")

Shown = tuple[int, bytes, str, dict[str, str]]
RECORDS = ("posts/1", "posts/2", "posts/3", "pages/11", "categories/5", "tags/6", "users/1")
STYLE = "/wp-content/themes/town/style.css"


class Town(Blog):
    """A blog that shows its records: every page links to archives by date and by tag."""

    strategy = "cms.wordpress.hybrid"

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.style = "body { color: black }"
        self.odd_pages: dict[str, Shown] = {"/robots.txt": (404, b"", "text/plain", {})}
        """What the site shows at a path instead of the page of a record."""
        self.opened: list[str] = []
        self.links: dict[str, str] = {}
        """The address of a record that is not the usual one, by its name."""

    def show_page(self, path: str, headers: Message) -> Shown | None:
        if "/wp-content/uploads/" in path:
            return None  # the files that wparc downloads are in wordpress_fixture
        self.opened.append(path)
        if path in self.odd_pages:
            return self.odd_pages[path]
        if path == STYLE:
            return 200, self.style.encode(), "text/css", {}
        name = path.strip("/")
        if name in self.records or path == "/":
            body = self.html(self.records.get(name, "The town"), name)
        elif path.startswith(("/2024/", "/tag/", "/page/", "/categories/5/page/")):
            body = self.html(f"Archive {path}", name)
        else:
            return 404, b"no such page", "text/html", {}
        tag = f'"{hashlib.sha256(body).hexdigest()[:16]}"'
        if headers.get("If-None-Match") == tag:
            return 304, b"", "text/html", {"ETag": tag}
        return 200, body, "text/html; charset=utf-8", {"ETag": tag}

    def html(self, title: str, name: str) -> bytes:
        following = ""
        if name.startswith("categories/5"):
            number = int(name.partition("/page/")[2].strip("/") or 1)
            following = f'<a href="/categories/5/page/{number + 1}/">Older</a>' * (number < 3)
        links = "".join(f'<a href="/{one}/">{one}</a>' for one in sorted(self.records))
        return (
            f"<!DOCTYPE html><html><head><title>{title}</title>"
            f'<link rel="stylesheet" href="{STYLE}"></head><body><h1>{title}</h1>'
            f'<a href="/2024/05/">May</a><a href="/tag/lamp/">lamp</a><a href="/page/2/">Older</a>'
            f"{following}{links}</body></html>"
        ).encode()

    def _record(self, word: str, number: int) -> dict[str, Any]:
        record = super()._record(word, number)
        name = f"{word}/{number}"
        return {**record, "link": self.links.get(name, record["link"])}

    @property
    def entities(self) -> dict[str, dict[str, Any]]:
        """Those that the last capture has itself, by the name of the record."""
        found = iter_entities(self.capture_dir)
        return {self.names[one["kind"], one["native_id"]]: one for one in found}

    @property
    def copies(self) -> dict[str, str]:
        """The records that name their web copy, with the path of it."""
        return {
            name: entity["extra"]["web_copy"].removeprefix(wp.PUBLIC)
            for name, entity in self.entities.items()
            if "web_copy" in entity["extra"]
        }

    @property
    def coverage(self) -> dict[str, Any]:
        found: dict[str, Any] = self.manifest["coverage"]
        return found

    @property
    def titles(self) -> list[str]:
        """The pages of the web copy, by path."""
        path = self.capture_dir / "data/web/pages/pages.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return sorted(row["url"].removeprefix(wp.PUBLIC) for row in rows if "url" in row)


@pytest.fixture
def town(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Town]:
    source = Town(tmp_path)
    monkeypatch.setattr(wp.Handler, "page", source.show_page)
    with source.serve(monkeypatch):
        source.put(*RECORDS)
        yield source


# --- AC-06 --------------------------------------------------------------------------------


def test_ac_06_every_post_and_page_has_a_web_copy(town: Town) -> None:
    result = town.run()
    assert result.exit_code == 0, result.message
    addresses = {"posts/1", "posts/2", "posts/3", "pages/11"}
    assert town.copies == {name: f"/{name}/" for name in addresses}
    # the entities are those of the API: a page of the copy is no object of its own
    assert set(town.entities) == set(RECORDS)
    assert town.titles == ["/", "/pages/11/", "/posts/1/", "/posts/2/", "/posts/3/"]
    # no archive by date, by tag or by number was asked for
    assert sorted(town.opened) == sorted(["/robots.txt", STYLE, *town.titles])
    web = town.capture_dir / "data/web"
    for address in town.copies.values():
        assert saved_page(web, wp.PUBLIC + address) == wp.PUBLIC + address
    assert town.coverage["complete"] is True
    assert town.coverage["web"]["listed"] == {"home": 1, "pages": 1, "posts": 3}
    assert town.coverage["web"]["saved"] == town.coverage["web"]["listed"]
    assert town.coverage["web"]["missing"] == []
    stats = town.manifest["stats"]
    assert stats["pages"] == 5 and stats["requisites"] == 2  # robots.txt and the style
    assert stats["entities"] == {"account": 1, "page": 1, "post": 3, "taxonomy": 2}
    assert verify_capture(town.capture_dir).valid


def test_fr_str_10_both_steps_are_in_the_manifest(town: Town) -> None:
    town.run()
    manifest = town.manifest
    assert "wparc" in [one["name"] for one in manifest["software"]]
    environment = manifest["environment"]
    assert environment["robots_policy"] == "pages"
    # wparc says its own name to the site, the crawl that of the project
    assert "Android" in environment["wparc_user_agent"]
    assert environment["user_agent"] != environment["wparc_user_agent"]
    paths = [one["path"] for one in manifest["artifacts"]]
    assert any(path.startswith("data/raw/wparc/") for path in paths)
    assert "data/web/indexes/index.cdxj" in paths
    assert sum(path.endswith(".warc.gz") for path in paths) == 1


def test_a_hybrid_capture_opens_as_posts_and_as_a_site(town: Town, tmp_path: Path) -> None:
    town.run()
    assert not is_website(town.capture_dir)  # the posts read better, the site is one click away
    target = tmp_path / "town.wacz"
    export_capture(town.capture_dir, "wacz", target)
    with zipfile.ZipFile(target) as wacz:
        assert "indexes/index.cdxj" in wacz.namelist()


@pytest.mark.skipif(replay_assets() is None, reason="needs maruvan-replay")
def test_fr_view_42_a_post_opens_as_it_looked(town: Town) -> None:
    town.run()
    post = town.entities["posts/1"]
    views = Views("http://127.0.0.1:1")
    try:
        opened = [
            views.open("cap_1", town.capture_dir, mode, "en", item=post["id"], entity=post)
            for mode in ("auto", "replay")
        ]
    finally:
        views.close()
    assert [view.mode for view in opened] == ["posts", "replay"]
    assert opened[0].can_replay and not opened[1].missing
    address = parse_qs(urlsplit(str(opened[1].url)).query)["page"]
    assert address == [post["extra"]["web_copy"]]


# --- what the web copy has ------------------------------------------------------------------


def test_archives_are_saved_when_the_project_asks(town: Town) -> None:
    town.run(web_include=["categories", "authors"])
    assert town.titles == ["/categories/5/", "/users/1/"]
    assert town.copies == {}
    town.run(web_include=["categories"], taxonomy_pagination=True)
    assert town.titles == ["/categories/5/", "/categories/5/page/2/", "/categories/5/page/3/"]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://a.test/tag/lamp/page/2/",
            ["https://a.test/tag/lamp/", "https://a.test/tag/lamp"],
        ),
        ("https://a.test/?cat=3&paged=2", ["https://a.test/?cat=3"]),
        ("https://a.test/page/2/", []),
        ("https://a.test/?paged=2", []),
        ("https://a.test/?cat=3", []),
        ("https://a.test/tag/lamp/", []),
    ],
)
def test_the_first_page_of_an_archive(url: str, expected: list[str]) -> None:
    assert first_pages(url) == expected


def test_a_redirect_leads_to_the_web_copy(town: Town) -> None:
    there = {"Location": f"{wp.PUBLIC}/lamps/"}
    town.odd_pages["/posts/1/"] = (301, b"", "text/html", there)
    town.odd_pages["/lamps/"] = (200, b"<title>Lamps</title><p>Lamps", "text/html", {})
    result = town.run()
    assert result.exit_code == 0, result.message
    assert town.copies["posts/1"] == "/lamps/"


def test_a_post_at_another_site_is_not_followed(town: Town) -> None:
    """A plugin may send a post to any address, also to one of the user's own network."""
    town.links["posts/2"] = "http://192.168.1.1/admin/"
    result = town.run()
    assert result.exit_code == 0, result.message
    assert "posts/2" not in town.copies and "posts/2" in town.entities
    assert town.coverage["web"]["missing"] == [{"reason": "other_site", "count": 1}]


def test_a_draft_has_no_page(town: Town) -> None:
    town.change("posts/2", status="draft")
    town.run()
    assert town.coverage["web"]["listed"]["posts"] == 2
    assert "/posts/2/" not in town.opened


def test_an_empty_blog_has_only_data(town: Town) -> None:
    town.put("categories/5")
    result = town.run(web_include=["posts", "pages"])
    assert result.exit_code == 0, result.message
    assert "web" not in town.coverage and not (town.capture_dir / "data/web").exists()


# --- pages that are missing -----------------------------------------------------------------


def test_robots_txt_leaves_pages_out(town: Town) -> None:
    rules = b"User-agent: *\nDisallow: /posts/2/\n"
    town.odd_pages["/robots.txt"] = (200, rules, "text/plain", {})
    result = town.run()
    assert result.exit_code == 0, result.message  # the project follows the rules of the site
    assert set(town.copies) == {"posts/1", "posts/3", "pages/11"}
    assert town.coverage["web"]["missing"] == [{"reason": "robots.txt", "count": 1}]
    assert {"reason": "no_web_copy", "count": 1} in town.coverage["skipped"]
    assert "/posts/2/" not in town.opened


def test_a_post_without_a_page_makes_the_capture_partial(town: Town) -> None:
    town.odd_pages["/posts/3/"] = (404, b"gone", "text/html", {})
    result = town.run()
    assert result.exit_code == ExitCode.PARTIAL
    assert "1 of 4 posts and pages have no web copy" in (result.message or "")
    assert town.coverage["complete"] is False
    assert town.coverage["web"]["missing"] == [{"reason": "http_404", "count": 1}]
    assert "web_copy" not in town.entities["posts/3"]["extra"]


def test_a_limit_ends_the_web_copy_and_not_the_data(town: Town) -> None:
    result = town.run(max_pages=2)
    assert result.exit_code == ExitCode.PARTIAL
    assert town.coverage["stopped_by"] == "max_pages"
    assert set(town.entities) == set(RECORDS)
    [left] = town.coverage["web"]["missing"]
    saved = sum(town.coverage["web"]["saved"].values())  # those under way are finished
    assert left == {"reason": "limit", "count": 5 - saved} and saved < 5


# --- a run that ends in the middle ------------------------------------------------------------


def test_fr_str_10_a_site_that_closes_its_pages_keeps_the_data(town: Town) -> None:
    """The API may be open and the pages behind a check: the first refusal leaves the data for
    the next run, the second one makes a capture of them."""
    closed = (403, b"no robots", "text/html", {})
    town.odd_pages = dict.fromkeys([f"/{name}/" for name in RECORDS] + ["/"], closed)
    assert town.run().exit_code == ExitCode.BLOCKED
    [partial] = (town.project_dir / "captures").glob("*.partial")
    state = json.loads((partial / ".tmp/wordpress.json").read_text(encoding="utf-8"))
    assert state["steps"][REFUSED] is True
    wp.Handler.requests.clear()
    result = town.run()
    assert not any("/wp-json/" in path for path, _ in wp.Handler.requests)
    assert result.exit_code == ExitCode.PARTIAL
    assert result.message is not None and "only the data of the API" in result.message
    assert set(town.entities) == set(RECORDS) and town.copies == {}
    assert verify_capture(town.capture_dir).valid


def test_fr_job_06_a_resumed_capture_goes_on_with_the_pages(town: Town) -> None:
    asked: list[str] = []
    capture = HttpSession.capture
    of_crawl = CmsWordpressHybridOptions.of_crawl

    def one_by_one(opts: CmsWordpressHybridOptions) -> dict[str, Any]:
        """A page that is on its way at the interruption is rightly opened again: have none."""
        return of_crawl(opts) | {"concurrency": 1}

    async def interrupted(session: HttpSession, url: str, **kwargs: Any) -> Any:
        asked.append(url)
        if url.endswith("/posts/2/") and asked.count(url) == 1:
            raise KeyboardInterrupt
        return await capture(session, url, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(HttpSession, "capture", interrupted)
        patch.setattr(CmsWordpressHybridOptions, "of_crawl", one_by_one)
        with pytest.raises(KeyboardInterrupt):
            town.run()
        first = list(town.opened)
        wp.Handler.requests.clear()
        town.opened.clear()
        result = town.run()
    assert result.exit_code == 0, result.message
    assert not any("/wp-json/" in path for path, _ in wp.Handler.requests)
    assert set(town.copies) == {"posts/1", "posts/2", "posts/3", "pages/11"}
    pages = [path for path in first if path.startswith(("/posts/", "/pages/"))]
    assert pages and not set(pages) & set(town.opened)  # each page was opened once


# --- captures of what changed -------------------------------------------------------------------


def test_fr_ver_02_an_incremental_capture_saves_what_changed(town: Town, tmp_path: Path) -> None:
    town.mode = "incremental"
    town.run()
    parent = town.capture_id
    town.records["posts/2"] = "Another title"
    town.change("posts/2", modified_gmt="2024-06-01T10:00:00")
    town.odd_pages["/posts/1/"] = (200, town.html("Record posts/1", "x") + b"<hr>", "text/html", {})
    town.opened.clear()
    result = town.run()
    assert result.exit_code == 0, result.message
    manifest = town.manifest
    assert (manifest["mode"], manifest["parent_capture_id"]) == ("incremental", parent)
    assert set(town.entities) == {"posts/2"}
    assert town.copies == {"posts/2": "/posts/2/"}
    assert town.coverage["web"]["saved"] == {"home": 1, "pages": 1, "posts": 3}
    web = town.capture_dir / "data/web"
    index = (web / "indexes/index.cdxj").read_text(encoding="utf-8")
    earlier = {
        json.loads(line.split(" ", 2)[2])["url"].removeprefix(wp.PUBLIC)
        for line in index.splitlines()
        if '"earlier"' in line
    }
    # the home page names all records, so it changed by no title; the style is the same
    assert {"/pages/11/", "/posts/3/", STYLE} <= earlier
    assert not {"/posts/1/", "/posts/2/"} & earlier
    assert verify_capture(town.capture_dir).valid
    target = tmp_path / "whole.wacz"
    export_capture(town.capture_dir, "wacz", target)
    with zipfile.ZipFile(target) as wacz:
        whole = wacz.read("indexes/index.cdxj").decode()
    assert '"earlier"' not in whole and "/posts/3/" in whole


def test_fr_ver_04_a_deleted_post_is_told_from_the_api(town: Town) -> None:
    town.run()
    town.drop("posts/2")
    town.run()
    assert town.events() == {"gone": {"posts/2"}}
    assert "/posts/2/" not in town.titles


# --- choosing it ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "options",
    [
        {"web_include": []},
        {"web_include": ["dates"]},
        {"taxonomy_pagination": True},
        {"web_renderer": "curl"},
        {"continue_partial": True},
    ],
)
def test_wrong_options_are_refused(options: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CmsWordpressHybridOptions(**options)


def candidate(**estimate: int) -> ResourceCandidate:
    return ResourceCandidate(
        candidate_id="cnd_x",
        resource_type="website.wordpress",
        scope="site",
        canonical_url=f"{wp.PUBLIC}/",
        confidence=1.0,
        access={"rest_api": "enabled"},
        estimate=estimate,
    )


def test_the_data_alone_are_recommended_first() -> None:
    about = candidate(posts=1000, pages=20, media=300, comments=50)
    api, hybrid = CmsWordpressApi().assess(about), CmsWordpressHybrid().assess(about)
    assert hybrid.applicable and hybrid.rating is not None
    assert hybrid.score == hybrid.rating.score < api.score
    assert hybrid.estimate["requests"] == api.estimate["requests"] + 1021


def test_a_dry_run_counts_the_pages(town: Town, monkeypatch: pytest.MonkeyPatch) -> None:
    fetch = HttpSession.fetch

    async def local(session: HttpSession, url: str, **kwargs: Any) -> Any:
        return await fetch(session, url.replace(wp.PUBLIC, town.origin), **kwargs)

    monkeypatch.setattr(HttpSession, "fetch", local)

    async def plan(**options: Any) -> dict[str, Any]:
        async with HttpSession(user_agent="test") as http:
            ctx = JobContext("prj_x", "cap_x", http, Emitter(), network={})
            opts = CmsWordpressHybridOptions(**options)
            return await CmsWordpressHybrid().estimate(ctx, candidate(), opts)

    found = asyncio.run(plan(web_include=["posts", "home", "tags"], max_pages=3))
    assert found["estimate"]["web_pages"] == 5
    assert any("ends at max_pages (3)" in one for one in found["warnings"])
    assert found["web"]["renderer"] == "http"
    town.odd_pages["/robots.txt"] = (200, b"User-agent: *\nDisallow: /\n", "text/plain", {})
    found = asyncio.run(plan())
    assert any("data of the API only" in one for one in found["warnings"])


@pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")
def test_a_browser_makes_the_web_copy(town: Town, monkeypatch: pytest.MonkeyPatch) -> None:
    # a browser opens no address that only the tests know: the site is at the local port
    monkeypatch.setattr(Site, "problems", lambda self: [])
    monkeypatch.setenv(
        "FAKE_WPARC_HOSTS", json.dumps(dict.fromkeys(["127.0.0.1", wp.HOST], town.origin))
    )
    town.url = f"{town.origin}/"
    town.links = {name: f"{town.origin}/{name}/" for name in RECORDS}
    script = b"<title>Lamps</title><div id=a></div><script>a.textContent = 'Lit'</script>"
    town.odd_pages["/posts/1/"] = (200, script, "text/html", {})
    result = town.run(web_renderer="browser")
    assert result.exit_code == 0, result.message
    assert set(town.copies) == {"posts/1", "posts/2", "posts/3", "pages/11"}
    assert set(town.entities) == set(RECORDS)
    assert town.coverage["web"]["renderer"] == "browser"
    assert "playwright" in {one["name"] for one in town.manifest["software"]}


# --- the page of a post in the viewer -----------------------------------------------------


def test_fr_view_42_the_viewer_names_the_web_copy_of_a_post(town: Town) -> None:
    town.links["posts/2"] = "http://192.168.1.1/admin/"  # no copy of it is made
    town.run()
    first = town.capture_dir

    def copies(capture: Path) -> dict[str, tuple[str, str] | None]:
        posts = Posts(capture, Storage(town.storage))
        try:
            lines = [one for one in (*posts.page()["posts"], *posts.page("page")["posts"])]
            items = [posts.item(one["id"]) for one in lines]
        finally:
            posts.close()
        return {
            str(one["title"]): (one["web"]["capture"], one["web"]["url"]) if one["web"] else None
            for one in items
            if one is not None
        }

    titles = {name: town.records[name] for name in ("posts/1", "posts/2", "posts/3", "pages/11")}
    found = copies(first)
    own = source_id(first)
    assert found[titles["posts/1"]] == (own, f"{wp.PUBLIC}/posts/1/")
    assert found[titles["pages/11"]] == (own, f"{wp.PUBLIC}/pages/11/")
    assert found[titles["posts/2"]] is None
    # an incremental capture has neither the post nor its page again
    town.mode = "incremental"
    town.change("posts/3", title="Another title")
    town.run()
    assert town.capture_dir != first
    later = copies(town.capture_dir)
    assert later[titles["posts/1"]] is not None and later[titles["posts/2"]] is None
    capture, address = later[titles["posts/1"]] or ("", "")
    web = {own: first, source_id(town.capture_dir): town.capture_dir}[capture] / "data/web"
    assert saved_page(web, address) == address == f"{wp.PUBLIC}/posts/1/"
