"""Strategy web.site.browser: a site crawled in a browser (ADR-0056).

``AppSite`` has one of everything that only a browser finds; one capture of it serves the first
tests. The site of ``crawl_site.py`` is the reference of the crawl over HTTP: on a site without
JavaScript both strategies save the same.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import threading
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import bagit
import pytest
from warcio.archiveiterator import ArchiveIterator

import maruvan_strategies.web_site_browser as module
from app_site import PNG, SHELL, AppSite
from bandwidth_fixture import Counted
from browser_fixture import browser_available, open_browser
from crawl_site import CrawlSite
from maruvan_core.credentials import CredentialStore
from maruvan_core.detect import detect_sync
from maruvan_core.drafts import AmbiguousChoice, choose
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.package import TMP_DIR
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.viewer import Viewer
from maruvan_strategies import browser as browsers
from maruvan_strategies.web_page_browser import PAGES
from maruvan_strategies.web_site_browser import BrowserCrawl, WebSiteBrowserOptions
from pages_fixture import Website
from test_crawl_kill import QUERY_VARIANTS, Crawl, check_saved

pytest.importorskip("playwright")
needs_browser = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")

FAST = {"min_free_memory": 0, "max_retries": 0}
CLIENT = """
const go = () => {
  const route = location.hash.slice(1);
  document.title = "Client " + (route || "home");
  document.getElementById("root").textContent = "The view of " + (route || "home");
};
addEventListener("hashchange", go);
go();
"""
ROWS = """
const list = document.getElementById("list");
let first = 0;
const draw = () => {
  // like a list that keeps only the rows on the screen
  list.replaceChildren(...[0, 1].map((n) => {
    const a = document.createElement("a");
    a.href = "/row/" + "abcdef"[first + n];
    a.textContent = a.href;
    a.style.display = "block";
    return a;
  }));
};
draw();
addEventListener("scroll", () => {
  if (first < 4 && scrollY > first * 200) { first += 2; draw(); }
});
"""


def options_of(options: dict[str, Any]) -> str:
    return "".join(f"    {key}: {json.dumps(value)}\n" for key, value in options.items())


def project(tmp_path: Path, url: str, more: str = "", network: str = "", **options: Any) -> Path:
    path = tmp_path / "app.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: app\ntitle: App\ndescription: A test.\n'
        f"target:\n  url: {url}\nnetwork:\n  per_host_rps: 1000\n{network}{more}"
        f"strategy:\n  id: web.site.browser\n  options:\n{options_of({**FAST, **options})}",
        encoding="utf-8",
    )
    return path


def run(path: Path, tmp_path: Path, **kwargs: Any) -> RunResult:
    return run_project(
        RunRequest(path=path, storage_root=tmp_path / "storage", http_backoff=0, **kwargs)
    )


def rows(path: Path) -> list[dict[str, Any]]:
    data = path.read_bytes()
    text = (gzip.decompress(data) if path.suffix == ".gz" else data).decode("utf-8")
    return [json.loads(line) for line in text.split("\n") if line]


class Saved:
    """What a capture has, with the addresses without the site."""

    def __init__(self, result: RunResult, origin: str) -> None:
        assert result.capture_dir is not None, result.message
        self.result, self.origin, self.dir = result, origin, result.capture_dir
        self.manifest: dict[str, Any] = result.manifest or {}
        entities = rows(self.dir / "data/normalized/entities.jsonl.gz")
        self.pages = {self.path(e["url"]): e for e in entities if e["kind"] == "page"}
        self.files = {self.path(e["url"]): e for e in entities if e["kind"] == "file"}
        self.skipped = {self.path(r["url"]): r["reason"] for r in self.log("skipped")}
        self.records = list(self._records())
        self.answers = Counter(self.path(r["uri"]) for r in self.records if r["type"] != "request")

    def path(self, url: str) -> str:
        return url.removeprefix(self.origin)

    def log(self, name: str) -> list[dict[str, str]]:
        text = (self.dir / f"data/web/logs/{name}.tsv").read_text(encoding="utf-8")
        head, *lines = (line.split("\t") for line in text.splitlines())
        return [dict(zip(head, line, strict=True)) for line in lines]

    def _records(self) -> Iterator[dict[str, Any]]:
        for warc in sorted((self.dir / "data/web/archive").glob("*.warc.gz")):
            with warc.open("rb") as fh:
                for record in ArchiveIterator(fh):
                    if record.rec_type not in ("request", "response", "revisit"):
                        continue
                    yield {
                        "type": record.rec_type,
                        "uri": record.rec_headers.get_header("WARC-Target-URI"),
                        "date": record.rec_headers.get_header("WARC-Date"),
                        "status": record.http_headers.get_statuscode(),
                        "line": record.http_headers.protocol,
                        "headers": dict(record.http_headers.headers),
                        "body": record.content_stream().read(),
                    }

    def body(self, path: str) -> bytes:
        [found] = [
            r["body"] for r in self.records if r["type"] == "response" and r["uri"] == path
        ] or [b""]
        return bytes(found)

    @property
    def index(self) -> list[dict[str, Any]]:
        text = (self.dir / "data/web/indexes/index.cdxj").read_text(encoding="utf-8")
        return [json.loads(line.split(" ", 2)[2]) for line in text.splitlines()]


def build(site: AppSite, other: AppSite) -> None:
    site.robots = "User-agent: *\nDisallow: /closed/\n"
    site.show(
        "/",
        "Ships and lighthouses",
        *("/about", "/moved", "/out", "/jump", "/files/report.pdf", "/download", "/rows"),
        *("/shadow", "/framed", "/client/", "/form", "/template", "/renamed", "/members"),
        *("/teaser", "/missing", "/empty", "/nothing", "/reloads", "/about#team"),
    )
    site.show("/about", "Who keeps the lighthouses", "/", "/?utm_source=menu")
    site.show("/landed", "Where the server sent us")
    site.show("/landed-by-script", "Where the script sent us")
    site.move("/moved", "/landed")
    site.move("/out", "/closed/secret")
    site.put("/closed/secret", "<p>the secret of the harbour</p>")
    site.put(
        "/jump",
        "<title>Jump</title><p>One moment</p>"
        "<script>location.replace('/landed-by-script')</script>",
    )
    site.put("/files/report.pdf", b"%PDF-1.4 report", "application/pdf")
    site.put(
        "/download",
        b"year,ships\n2024,17\n",
        "text/csv",
        Content_Disposition='attachment; filename="ships.csv"',
    )
    site.put("/rows", f"<div id=list></div><p style='height:4000px'></p><script>{ROWS}</script>")
    for letter in "abcdef":
        site.put(f"/row/{letter}", f"<title>Row</title><p>The row {letter * 9}</p>")
    site.put(
        "/shadow",
        "<title>Shadow</title><fancy-menu></fancy-menu><script>"
        "customElements.define('fancy-menu', class extends HTMLElement { connectedCallback() {"
        "this.attachShadow({mode: 'open'}).innerHTML ="
        "'<p>A menu in the shadow</p><a href=\"/in-shadow\">deep</a>'; } });</script>",
    )
    site.show("/in-shadow", "Found in the shadow")
    site.put("/framed", "<title>Framed</title><iframe src='/inner'></iframe>")
    site.put(
        "/inner",
        "<div id=x></div><script>x.innerHTML = '<a href=\"/from-frame\">f</a>'</script>",
    )
    site.show("/from-frame", "Found in a frame")
    site.put(
        "/client/",
        "<title>Client</title><div id=root></div><a href='#/one'>1</a><a href='#/two'>2</a>"
        f"<a href='#top'>top</a><a href='#/'>home</a><script>{CLIENT}</script>",
    )
    site.put(
        "/form",
        "<title>Form</title><p id=x></p><script>fetch('/api/search', {method: 'POST', "
        "body: 'q=ships'}).then((r) => r.json()).then((r) => { x.textContent = r.found; });"
        "</script>",
    )
    site.put(
        "/template",
        '<title>Template</title><a id=x href="/{{ item.slug }}">x</a>'
        f"<img src='/img/small.png' srcset='/img/small.png 1x, /img/large.png 3x'>"
        f"<img src='{other.origin}/far.png'>"
        "<script>x.href = '/from-template'</script>",
    )
    other.put("/far.png", PNG + b"far", "image/png")
    site.put("/img/small.png", PNG, "image/png")
    site.put("/img/large.png", PNG + b"large", "image/png")
    site.show("/from-template", "Found in a template")
    site.put(
        "/renamed",
        "<title>Renamed</title><script>history.replaceState(null, '', '/new-name')</script>",
    )
    site.show("/new-name", "The name that a script gave")
    # a page that sets a cookie and loads itself again, and a file that wants the cookie
    site.put(
        "/members",
        "<title>Members</title><p id=x></p><script>"
        "if (!document.cookie.includes('member=1')) {"
        " document.cookie = 'member=1; path=/'; location.reload();"
        "} else x.innerHTML = 'Welcome aboard <a href=\"/files/members.txt\">list</a>';</script>",
    )
    site.put("/files/members.txt", "The list of the members", "text/plain")
    site.closed_without["/files/members.txt"] = "member=1"
    # a script that loads a page before somebody opens it
    site.put(
        "/teaser",
        "<title>Teaser</title><a href='/fetched'>next</a>"
        "<script>fetch('/fetched').then((r) => r.text())</script>",
    )
    site.show("/fetched", "It was fetched first")
    site.put("/empty", "", status=404)
    site.put("/nothing", "", status=204)
    # the server sends the page to itself with a cookie
    site.put("/reloads", "<title>Reloads</title><p>Here at last</p>")


@pytest.fixture(scope="module")
def site() -> Iterator[AppSite]:
    site, other = AppSite(), AppSite()
    with other.serve() as far, site.serve():
        other.origin = far.replace("127.0.0.1", "localhost")  # another host
        build(site, other)
        yield site


@pytest.fixture(scope="module")
def saved(tmp_path_factory: pytest.TempPathFactory, site: AppSite) -> Saved:
    tmp_path = tmp_path_factory.mktemp("app")
    path = project(tmp_path, f"{site.origin}/", concurrency=4)
    result = run(path, tmp_path)
    assert result.exit_code == 0, result.message
    return Saved(result, site.origin)


# --- what only a browser finds ------------------------------------------------------------------


@needs_browser
def test_the_pages_have_what_the_scripts_made(saved: Saved, site: AppSite) -> None:
    bagit.Bag(str(saved.dir)).validate()
    assert set(site.shown) <= set(saved.pages)
    for path, page in site.shown.items():
        entity = saved.pages[path]
        assert entity["title"] == page["title"]
        assert str(page["text"]) in entity["text"], path
        assert "enable JavaScript" not in entity["text"]
        assert entity["extra"]["browser"].count(" ") == 1 and "notes" not in entity["extra"]
    # the server sent the same empty page for all of them
    assert "Ships and lighthouses" not in SHELL
    lines = rows(saved.dir / "data" / PAGES)
    assert [line["n"] for line in lines] == list(range(1, len(saved.pages) + 1))
    assert {saved.path(line["final_url"]) for line in lines} == set(saved.pages)
    assert saved.manifest["environment"]["viewport"] == "desktop"
    assert "playwright" in {item["name"] for item in saved.manifest["software"]}


@needs_browser
@pytest.mark.parametrize(
    "path",
    [
        *("/row/a", "/row/f"),  # the rows before and after scrolling
        *("/in-shadow", "/from-frame", "/from-template", "/new-name"),
    ],
)
def test_links_that_only_a_browser_sees_are_followed(saved: Saved, path: str) -> None:
    assert path in saved.pages


@needs_browser
def test_the_text_of_shadow_trees_is_in_the_page(saved: Saved) -> None:
    assert "A menu in the shadow" in saved.pages["/shadow"]["text"]


@needs_browser
def test_an_address_after_the_hash_is_a_page(saved: Saved, site: AppSite) -> None:
    client = {path: e["text"] for path, e in saved.pages.items() if path.startswith("/client/")}
    assert set(client) == {"/client/", "/client/#/one", "/client/#/two"}
    assert "The view of home" in client["/client/"]
    assert "The view of /one" in client["/client/#/one"]
    # an anchor on a page is no page
    assert "/about#team" not in saved.pages and "/about" in saved.pages
    # no record has a # in its address, and the list of pages leads to the views
    assert not [r for r in saved.records if "#" in r["uri"]]
    listed = {saved.path(p["url"]) for p in rows(saved.dir / "data/web/pages/pages.jsonl")[1:]}
    assert {"/client/", "/client/#/one", "/client/#/two"} <= listed


# --- redirects ------------------------------------------------------------------------------------


@needs_browser
def test_a_redirect_is_saved_with_its_target_from_one_visit(saved: Saved, site: AppSite) -> None:
    [moved] = [r for r in saved.records if r["uri"].endswith("/moved") and r["type"] != "request"]
    assert moved["status"] == "302" and "/moved" not in saved.pages
    assert "/landed" in saved.pages
    assert site.requests["/moved"] == site.requests["/landed"] == 1


@needs_browser
def test_a_redirect_to_a_closed_page_is_not_saved(saved: Saved, site: AppSite) -> None:
    """The browser follows it before anybody can ask robots.txt."""
    assert site.requests["/closed/secret"] == 1
    assert saved.skipped["/closed/secret"] == "robots.txt"
    assert not saved.answers["/closed/secret"]
    assert not [r for r in saved.records if b"the secret of the harbour" in r["body"]]


@needs_browser
def test_a_script_that_leaves_at_once_leads_to_its_target(saved: Saved) -> None:
    assert "/landed-by-script" in saved.pages
    left = saved.pages["/jump"]
    # the browser has dropped it: the page came once more over HTTP
    assert left["extra"]["notes"] == ["not_shown"] and "One moment" in left["text"]


@needs_browser
@pytest.mark.parametrize("by", ["server", "script"])
def test_fr_crw_21_the_start_url_leads_to_another_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """The start page is opened before the sitemaps are read: once, in the browser too."""
    opened: list[str] = []
    crawls: set[BrowserCrawl] = set()
    visit = BrowserCrawl._visit

    async def noted(self: BrowserCrawl, url: str, **options: Any) -> Any:
        opened.append(url)
        crawls.add(self)
        return await visit(self, url, **options)

    monkeypatch.setattr(BrowserCrawl, "_visit", noted)
    # a proxy of the system would take the requests to localhost
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    site = AppSite()
    site.show("/", "The harbour has moved", "/next")
    site.show("/next", "A page with a link to it")
    site.show("/only", "Only the sitemap names this page")
    with site.serve() as origin:
        old = origin.replace("127.0.0.1", "localhost")
        if by == "server":
            site.move("/old", f"{origin}/")
        else:
            site.put("/old", f"<script>location.replace('{origin}/')</script>One moment")
        named = f"<urlset><url><loc>{origin}/only</loc></url></urlset>"
        site.put("/sitemap.xml", named, "application/xml")
        saved = Saved(run(project(tmp_path, f"{old}/old"), tmp_path), origin)
    assert saved.result.exit_code == 0, saved.result.message
    assert {"/", "/next", "/only"} <= set(saved.pages)
    assert "The harbour has moved" in saved.pages["/"]["text"]
    # the page where it leads comes from the same visit
    assert sorted(opened) == sorted([f"{old}/old", f"{origin}/next", f"{origin}/only"])
    assert [site.requests[path] for path in ("/", "/next", "/only")] == [1, 1, 1]
    assert [crawl._visits for crawl in crawls] == [{}]  # nothing stays open


@needs_browser
def test_a_page_that_loads_itself_again_is_saved_as_it_is_at_the_end(saved: Saved) -> None:
    assert "Welcome aboard" in saved.pages["/members"]["text"]


# --- files and resources --------------------------------------------------------------------------


@needs_browser
def test_files_come_over_http_with_the_cookies_of_the_browser(saved: Saved, site: AppSite) -> None:
    assert set(saved.files) == {"/files/report.pdf", "/download", "/files/members.txt"}
    assert saved.files["/download"]["title"] == "ships.csv"
    assert "member=1" in site.cookies["/files/members.txt"]
    assert saved.body(f"{site.origin}/files/members.txt") == b"The list of the members"


@needs_browser
def test_an_answer_is_saved_once(saved: Saved, site: AppSite) -> None:
    for path in ("/static/app.js", "/static/app.css", "/img/small.png"):
        assert saved.answers[path] == 1, path
    assert site.requests["/static/app.js"] < len(site.shown)  # the browser has a cache


@needs_browser
def test_images_for_other_screens_are_saved_too(saved: Saved, site: AppSite) -> None:
    assert saved.answers["/img/large.png"] == 1
    assert "/%7B%7B%20item.slug%20%7D%7D" not in site.requests  # nor what a template names


@needs_browser
def test_a_page_that_a_script_fetched_is_opened_too(saved: Saved) -> None:
    assert "It was fetched first" in saved.pages["/fetched"]["text"]


@needs_browser
def test_the_answer_to_a_post_is_saved_with_its_request(saved: Saved, site: AppSite) -> None:
    assert "q=ships" in saved.pages["/form"]["text"]
    [asked] = [r for r in saved.records if r["uri"].endswith("/api/search") and r["line"] == "POST"]
    assert asked["body"] == b"q=ships"
    [entry] = [e for e in saved.index if e["url"].endswith("/api/search")]
    assert entry["method"] == "POST" and entry["status"] == "200"
    assert not [path for path in saved.files if "api" in path]


@needs_browser
def test_errors_are_saved_and_are_no_pages(saved: Saved) -> None:
    status = {saved.path(e["url"]): e["status"] for e in saved.index}
    assert status["/missing"] == status["/empty"] == "404" and status["/nothing"] == "204"
    assert not {"/missing", "/empty", "/nothing"} & set(saved.pages)
    assert saved.manifest["coverage"]["complete"] is True


@needs_browser
def test_the_index_and_the_log_have_every_record(saved: Saved) -> None:
    answers = Counter(r["uri"] for r in saved.records if r["type"] != "request")
    assert Counter(e["url"] for e in saved.index) == answers
    log = saved.log("crawl.log")
    assert Counter(row["url"].partition("#")[0] for row in log) == answers
    # a record has the time when its answer came: a page before what it loaded
    dates = {saved.path(r["uri"]): r["date"] for r in saved.records if r["type"] == "response"}
    # (the clock of Windows makes steps of 16 ms)
    assert dates["/"] <= dates["/static/app.js"] <= dates["/api/page?path=%2F"]
    # no body of a visit is left behind
    assert not (saved.dir / TMP_DIR).exists()


@needs_browser
def test_ac_03_the_views_come_back_from_the_capture(saved: Saved, site: AppSite) -> None:
    """The scripts run again in the player, and all that they ask for is in the capture."""
    from playwright.sync_api import sync_playwright

    wanted = {
        "/": ("Page /", "Ships and lighthouses"),
        "/client/": ("Client home", "The view of home"),
        "/client/#/one": ("Client /one", "The view of /one"),
        "/client/#/two": ("Client /two", "The view of /two"),
        "/form": ("Form", "q=ships"),  # the answer to a POST
        "/inner": ("", "f"),  # in the frame of another page
        "/shadow": ("Shadow", ""),
    }
    asked = site.requests.total()
    with sync_playwright() as playwright, Viewer(saved.dir) as viewer:
        browser = open_browser(playwright)

        def shown(page: Any, path: str, title: str, text: str) -> Any:
            for _ in range(200):
                for frame in page.frames:
                    here = "/replay/w/" in frame.url and frame.url.endswith(site.origin + path)
                    if here and frame.title() == title and text in frame.inner_text("body"):
                        return frame
                page.wait_for_timeout(50)
            raise AssertionError(f"no {title!r}, {text!r} in {[f.url for f in page.frames]}")

        for path, (title, text) in wanted.items():
            page = browser.new_page()
            address = site.origin + path.replace("/inner", "/framed")
            page.goto(f"{viewer.replay.start_url}#{urlencode({'url': address})}")
            frame = shown(page, path, title, text)
            if path == "/":  # a link that is there only when the script has run
                frame.click('a[href$="/about"]')
                shown(page, "/about", "Page /about", "Who keeps the lighthouses")
            elif path == "/shadow":
                frame.click("text=deep")
                shown(page, "/in-shadow", "Page /in-shadow", "Found in the shadow")
            page.close()
        browser.close()
    assert site.requests.total() == asked


# --- the rules of the project ---------------------------------------------------------------------


@needs_browser
def test_what_the_project_does_not_want_is_loaded_but_not_saved(tmp_path: Path) -> None:
    site, other = AppSite(), AppSite()
    with other.serve() as far, site.serve() as origin:
        far = far.replace("127.0.0.1", "localhost")
        site.put(
            "/",
            "<title>Home</title><img src='/img/a.png'><img src='/tracker/b.png'>"
            f"<img src='{far}/c.png'><script src='/static/x.js'></script>"
            "<a href='/admin/'>admin</a>",
        )
        for path in ("/img/a.png", "/tracker/b.png"):
            site.put(path, PNG + path.encode(), "image/png")
        other.put("/c.png", PNG, "image/png")
        site.put("/static/x.js", "window.x = 1", "text/javascript")
        path = project(
            tmp_path,
            f"{origin}/",
            exclude=["/tracker/", "/admin/"],
            external_requisites=False,
            skip_types=["script"],
            autoscroll=False,
        )
        saved = Saved(run(path, tmp_path), origin)
        assert site.requests["/tracker/b.png"] == other.requests["/c.png"] == 1
    assert set(saved.answers) == {"/robots.txt", "/sitemap.xml", "/", "/img/a.png"}
    assert saved.skipped == {
        "/tracker/b.png": "exclude",
        "/admin/": "exclude",
        f"{far}/c.png": "external_requisites",
        "/static/x.js": "skip_type:script",
    }


@needs_browser
def test_fr_crw_01_what_only_a_later_start_url_brings_into_the_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page that a script names, and a file that the browser loaded before the redirect."""
    # a proxy of the system would take the requests to localhost
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    site, other = AppSite(), AppSite()
    with other.serve() as far, site.serve() as origin:
        far = far.replace("127.0.0.1", "localhost")
        load = f"window.kept = new Image(); kept.src = ['{far}', 'c.png'].join('/')"
        site.put(
            "/",
            f"<title>Home</title><button onclick=\"window.open('{far}/by-script')\">open</button>"
            f"<button onclick=\"window.open('http://a.test/share')\">share</button>"
            f"<script>{load}</script>",
        )
        site.move("/moved", f"{far}/docs")
        other.put("/docs", "<title>Docs</title>")
        other.put("/by-script", "<title>By script</title>")
        other.put("/c.png", PNG, "image/png")
        path = project(
            tmp_path,
            f"{origin}/",
            seeds=[f"{origin}/moved"],
            external_requisites=False,
            use_sitemaps=False,
            autoscroll=False,
        )
        saved = Saved(run(path, tmp_path), origin)
    assert saved.result.exit_code == 0, saved.result.message
    assert {f"{far}/docs", f"{far}/by-script"} <= set(saved.pages)
    assert f"{far}/c.png" in saved.answers
    assert saved.skipped == {}


@needs_browser
def test_robots_all_closes_the_resources_too(tmp_path: Path) -> None:
    site = AppSite()
    site.robots = "User-agent: *\nDisallow: /private/\n"
    site.put("/", "<title>Home</title><img src='/private/a.png'><img src='/img/b.png'>")
    site.put("/private/a.png", PNG, "image/png")
    site.put("/img/b.png", PNG, "image/png")
    with site.serve() as origin:
        path = project(tmp_path, f"{origin}/", network="  robots_policy: all\n", autoscroll=False)
        saved = Saved(run(path, tmp_path), origin)
    assert not site.requests["/private/a.png"] and saved.answers["/img/b.png"] == 1
    assert saved.skipped == {"/private/a.png": "robots.txt"}


@needs_browser
def test_a_limit_stops_the_crawl(tmp_path: Path) -> None:
    site = AppSite()
    names = [f"/{word}" for word in ("anchor", "buoy", "cable", "dock", "engine", "flag")]
    site.show("/", "Home", *names)
    for name in names:
        site.show(name, f"All about {name}")
    with site.serve() as origin:
        path = project(tmp_path, f"{origin}/", max_pages=2, autoscroll=False)
        result = run(path, tmp_path)
    assert result.exit_code == ExitCode.PARTIAL, result.message
    assert result.manifest is not None
    assert result.manifest["coverage"]["stopped_by"] == "max_pages"
    assert "the next run starts from the beginning" in (result.message or "")
    assert "continue_partial" not in (result.message or "")


@needs_browser
def test_a_site_that_does_not_answer_is_unavailable(tmp_path: Path) -> None:
    with AppSite().serve() as origin:
        pass
    result = run(project(tmp_path, f"{origin}/"), tmp_path)
    assert result.exit_code == ExitCode.UNAVAILABLE
    assert "connection refused" in (result.message or "")


@needs_browser
def test_fr_net_07_a_site_that_does_not_answer_behind_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The browser knows only that its proxy did not get there."""
    Counted(monkeypatch, tmp_path)
    monkeypatch.setattr(browsers, "system_proxy", lambda: None)
    with AppSite().serve() as origin:
        pass
    # robots.txt is asked for without the browser
    path = project(tmp_path, f"{origin}/", network="  robots_policy: ignore\n")
    result = run(path, tmp_path)
    assert result.exit_code == ExitCode.UNAVAILABLE
    assert "connection refused" in (result.message or "")


LOADER = """
for (const name of NAMES) {
  const script = document.createElement("script");
  script.src = name;
  document.head.append(script);
}
"""
"""Files that only a browser asks for: no address of them is in the HTML."""


def page_with(*names: str) -> str:
    script = LOADER.replace("NAMES", json.dumps(names))
    return f"<!DOCTYPE html><title>Files</title><p>The page</p><script>{script}</script>"


@needs_browser
def test_a_file_that_the_network_cut_is_not_saved_as_whole(tmp_path: Path) -> None:
    site = AppSite()
    whole = "/" * 40_000
    site.put("/", page_with("/once.js", "/never.js", "/marked.js") + '<img src="/cut.png">')
    site.put("/once.js", whole, "text/javascript")
    site.put("/never.js", whole, "text/javascript")
    site.put("/cut.png", PNG * 400, "image/png")
    # the browser gives it without its mark, three bytes shorter than the server said
    site.put("/marked.js", b"\xef\xbb\xbf" + b"/" * 30_000, "text/javascript")
    site.breaks = {"/once.js": 1, "/never.js": 99, "/cut.png": 99}
    told: list[dict[str, Any]] = []
    with site.serve() as origin:
        path = project(tmp_path, f"{origin}/", max_retries=1)
        saved = Saved(run(path, tmp_path, events=Emitter(told.append)), origin)
    assert saved.result.exit_code == 0 and saved.pages["/"]["text"] == "The page"
    assert saved.body(f"{origin}/once.js") == whole.encode()
    assert not saved.answers["/never.js"] and not saved.answers["/cut.png"]
    assert site.requests["/marked.js"] == 1 and saved.answers["/marked.js"] == 1
    lost = {saved.path(row["url"]): row["note"] for row in saved.log("crawl.log") if row["note"]}
    assert lost == {"/never.js": "failed:network", "/cut.png": "failed:network"}
    assert saved.manifest["stats"]["errors"] == 2
    warnings = [event["message"] for event in told if event["event"] == "warning"]
    assert any("/never.js" in one and "peer closed connection" in one for one in warnings)


@needs_browser
def test_a_page_that_the_network_cut_is_asked_for_again(tmp_path: Path) -> None:
    site = AppSite()
    page = "<!DOCTYPE html><title>Long</title>" + "<p>more</p>" * 4000
    site.show("/", "Home", "/once", "/never")
    site.put("/once", page)
    site.put("/never", page + "<p>other</p>")
    site.breaks = {"/once": 1, "/never": 99}
    with site.serve() as origin:
        path = project(tmp_path, f"{origin}/", max_retries=1, autoscroll=False)
        saved = Saved(run(path, tmp_path), origin)
    assert saved.result.exit_code == 0 and set(saved.pages) == {"/", "/once"}
    assert saved.body(f"{origin}/once") == page.encode()
    [lost] = [row for row in saved.log("crawl.log") if row["note"]]
    assert lost["url"] == f"{origin}/never" and lost["note"] == "failed:network"


@needs_browser
def test_a_file_that_does_not_end_is_asked_for_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A script whose answer stops in its middle: the browser does not even say that it began."""
    monkeypatch.setattr(module, "DRAIN_TIMEOUT", 0.5)
    site = AppSite()
    site.put("/", page_with("/stuck.js"))
    site.put("/stuck.js", "/" * 40_000, "text/javascript")
    site.hangs = {"/stuck.js"}
    network = "  timeouts: {read: 1s}\n"
    with site.serve() as origin:
        path = project(tmp_path, f"{origin}/", network=network, wait_timeout=1, autoscroll=False)
        saved = Saved(run(path, tmp_path), origin)
    assert saved.result.exit_code == 0 and saved.pages["/"]["text"] == "The page"
    assert site.requests["/stuck.js"] >= 2 and not saved.answers["/stuck.js"]
    [lost] = [row for row in saved.log("crawl.log") if row["note"]]
    assert lost["url"] == f"{origin}/stuck.js" and lost["note"] == "failed:timeout"
    assert saved.manifest["stats"]["errors"] == 1


@needs_browser
def test_two_pages_are_open_at_the_same_time(tmp_path: Path) -> None:
    """Also after a first page that takes long: the others wait for its links."""
    site = AppSite()
    site.show("/", "Home", "/left", "/right")
    both = threading.Barrier(2)
    met = []
    answer = site.answer

    def together(target: str) -> Any:
        if target in ("/left", "/right"):
            both.wait(20)
            met.append(target)
        return answer(target)

    site.answer = together  # type: ignore[method-assign]
    site.show("/left", "Port")
    site.show("/right", "Starboard")
    with site.serve() as origin:
        saved = Saved(run(project(tmp_path, f"{origin}/"), tmp_path), origin)
    assert sorted(met) == ["/left", "/right"] and {"/left", "/right"} <= set(saved.pages)


@needs_browser
def test_fr_crw_22_a_section_is_crawled_in_the_browser_too(tmp_path: Path) -> None:
    site = AppSite()
    site.show("/", "Home", "/news/", "/about")
    site.show("/about", "Not of the section")
    site.show("/news/", "The news", "/news/one", "/about")
    site.show("/news/one", "The first of the news", "/")
    with site.serve() as origin:
        detection = detect_sync(f"{origin}/news/")
        with pytest.raises(AmbiguousChoice, match=r"web\.site\.browser \(recommended\)"):
            choose(detection, scope="section")
        choice = choose(detection, scope="section", policy="recommended")
        other = choose(detection, scope="section", policy="warc-only")
        for made in (choice, other):
            assert made.strategy_id == "web.site.browser"
            assert made.options == {"scope": "prefix"}
        path = project(tmp_path, f"{origin}/news/", autoscroll=False, **choice.options)
        saved = Saved(run(path, tmp_path), origin)
    assert set(saved.pages) == {"/news/", "/news/one"}


@needs_browser
def test_fr_auth_05_a_profile_opens_a_site_for_members(tmp_path: Path) -> None:
    """The files that come over HTTP get the login too; its cookies are nowhere in the capture."""
    ref, secret = "browser_profile:club", "sid=s3cr3t-of-the-club"
    site, other = AppSite(), AppSite()
    store = CredentialStore(tmp_path / "credentials")
    profile, _ = store.create_browser_profile("club")
    with other.serve() as far, site.serve() as origin:
        far = far.replace("127.0.0.1", "localhost")
        other.put("/far.txt", "Seen by everybody", "text/plain")
        site.put("/login", "<p>in</p>", Set_Cookie=f"{secret}; Path=/; HttpOnly")
        links = f"<a href='/hall'>hall</a><a href='/list.txt'>list</a><a href='{far}/far.txt'>x</a>"
        links += "<a href='/logout'>leave</a><a href='/#/logout'>leave</a>"
        site.put("/logout", "<p>out</p>", Set_Cookie="sid=; Path=/; Max-Age=0")
        site.put("/", f"<title>Club</title><p>For members</p>{links}")
        site.put("/hall", "<title>Hall</title><p>The hall of the club</p>")
        site.put("/list.txt", "The members", "text/plain")
        for path in ("/", "/hall", "/list.txt"):
            site.closed_without[path] = secret
        asyncio.run(browsers.login(profile, f"{origin}/login", timeout=1, headless=True))
        more = f"credentials: [{ref}]\n"
        file = project(tmp_path, f"{origin}/", more, profile=ref, autoscroll=False, scope="host")
        plan = run(file, tmp_path, credentials_root=store.root, dry_run=True).plan
        assert plan is not None and any(ref in text for text in plan["warnings"])
        saved = Saved(run(file, tmp_path, credentials_root=store.root), origin)
    assert set(saved.pages) == {"/", "/hall"} and set(saved.files) == {"/list.txt"}
    assert not site.requests["/logout"]  # it would end the session of the user
    assert saved.skipped["/logout"] == saved.skipped["/#/logout"] == "logout"
    assert secret in site.cookies["/list.txt"]
    assert not any(secret.partition("=")[2] in text for text in other.cookies.values())
    for file in saved.dir.rglob("*"):
        if file.is_file():
            data = file.read_bytes()
            data = gzip.decompress(data) if file.suffix == ".gz" else data
            assert b"s3cr3t" not in data, file
    assert saved.manifest["environment"]["browser_profile"] == ref


class InBrowser(Website):
    strategy = "web.site.browser"

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.options = {**FAST, "autoscroll": False, "concurrency": 4}


@needs_browser
def test_fr_ver_05_the_history_of_a_site_in_a_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same questions about pages without a link as over HTTP, asked in a tab."""
    site = InBrowser(tmp_path)
    with site.serve(monkeypatch):
        site.put("/a", "/b", "/c", "/d", "/files/one.txt")
        assert site.run().exit_code == 0
        assert site.events() == {"new": {"/", "/a", "/b", "/c", "/d", "/files/one.txt"}}
        site.drop("/b", "/files/one.txt")
        site.unlink("/c", "/files/one.txt")
        site.pages["/a"] = "Another text"
        assert site.run().exit_code == 0
        assert site.events() == {"changed": {"/a"}, "gone": {"/b", "/files/one.txt"}}
        assert site.reasons == dict.fromkeys(("/b", "/files/one.txt"), "status:404")
        assert "/c" in site.there()  # it lost its link only: it was opened and saved again


# --- a crawl that is stopped, and a browser that stops --------------------------------------------


class Killed(Crawl):
    """``maruvan run`` of the reference site with the browser, each time as a process."""

    def write_project(self, more: str = "") -> None:
        options = {
            **FAST,
            "concurrency": 4,
            "autoscroll": False,
            "max_query_variants": QUERY_VARIANTS,
        }
        self.project.write_text(
            'maruvan: "1.0"\nkind: project\nname: killed\ntitle: Killed\n'
            f"description: A crawl that is killed.\ntarget:\n  url: {self.site.url}/\n"
            "network:\n  per_host_rps: 1000\n"
            f"strategy:\n  id: web.site.browser\n  options:\n{options_of(options)}{more}",
            encoding="utf-8",
        )


@needs_browser
def test_a_site_without_javascript_is_saved_as_over_http(tmp_path: Path) -> None:
    with CrawlSite(sections=1, articles=4, listed=2) as site:
        check_saved(Killed(tmp_path, site).finish(), site)


@needs_browser
def test_ac_04_a_crawl_killed_again_and_again_saves_every_page_once(tmp_path: Path) -> None:
    with CrawlSite(sections=1, articles=4, listed=2) as site:
        crawl = Killed(tmp_path, site)
        for number in (12, 40):
            crawl.kill_at_request(number)
        crawl.kill_before("maruvan_strategies.web_site_http:Frontier.loaded", 1)
        check_saved(crawl.finish(), site)


@needs_browser
@pytest.mark.parametrize("what", ["tab", "browser"])
def test_a_page_is_opened_again_after_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    site = AppSite()
    site.show("/", "Home", "/next")
    site.show("/next", "The next page")
    look, crashed = BrowserCrawl._look, []

    async def once(self: BrowserCrawl, page: Any, traffic: Any, visit: Any) -> None:
        if visit.url.endswith("/next") and not crashed:
            crashed.append(what)
            if what == "tab":
                session = await page.context.new_cdp_session(page)
                await session.send("Page.crash")
            else:
                await page.context.browser.close()
        await look(self, page, traffic, visit)

    monkeypatch.setattr(BrowserCrawl, "_look", once)
    said: list[dict[str, Any]] = []
    with site.serve() as origin:
        path = project(tmp_path, f"{origin}/", autoscroll=False)
        saved = Saved(run(path, tmp_path, events=Emitter(said.append)), origin)
    assert crashed == [what] and set(saved.pages) == {"/", "/next"}
    assert "notes" not in saved.pages["/next"]["extra"] and saved.answers["/next"] == 1
    warned = [e["message"] for e in said if e["event"] == "warning"]
    assert warned == ([] if what == "tab" else ["the browser stopped working: it is started again"])


@needs_browser
def test_a_browser_that_never_works_leaves_the_capture_to_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = AppSite()
    site.show("/", "Home", "/next", "/last")
    site.show("/next", "The next page")
    site.show("/last", "The last page")
    look = BrowserCrawl._look

    async def broken(self: BrowserCrawl, page: Any, traffic: Any, visit: Any) -> None:
        if not visit.url.endswith("/"):
            raise module.PageCrashed("no memory")
        await look(self, page, traffic, visit)

    with site.serve() as origin:
        path = project(tmp_path, f"{origin}/", autoscroll=False, concurrency=1)
        with monkeypatch.context() as patch:
            patch.setattr(BrowserCrawl, "_look", broken)
            patch.setattr(module, "MAX_CRASHES", 2)
            result = run(path, tmp_path)
        assert result.exit_code == ExitCode.ERROR
        assert "run the same command again to continue" in (result.message or "")
        saved = Saved(run(path, tmp_path), origin)
    assert set(saved.pages) == {"/", "/next", "/last"}
    assert saved.answers["/"] == 1  # it was saved by the run before


# --- without a browser ----------------------------------------------------------------------------


def test_options_that_mean_nothing_in_a_browser_are_refused() -> None:
    names = set(WebSiteBrowserOptions.model_fields)
    assert not names & {"continue_partial", "escaped_fragment", "remote_encoding"}
    assert {"wait_timeout", "profile", "hash_routes", "max_pages"} <= names
    for name, value in (("continue_partial", True), ("remote_encoding", "utf-8")):
        with pytest.raises(ValueError, match="Extra inputs"):
            WebSiteBrowserOptions.model_validate({name: value})
    with pytest.raises(ValueError):
        WebSiteBrowserOptions(concurrency=5)
