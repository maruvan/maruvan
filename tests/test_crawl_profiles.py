"""Crawl profiles of content management systems (FR-DET-14, FR-DET-16, ADR-0063)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import httpx
import pytest

from crawl_site import CrawlSite
from maruvan_core.errors import UsageError
from maruvan_core.runner import RunResult
from maruvan_strategies import cms
from maruvan_strategies.cms import profile as profiles
from maruvan_strategies.ignoresets import IgnoreRules
from maruvan_strategies.web_site_browser import WebSiteBrowserOptions
from maruvan_strategies.web_site_http import WebSiteHttpOptions
from pages_fixture import Website
from test_detect import check_schema, html, run_detect
from test_web_site_http import all_urls, project, run, tsv

SITE = "https://site.example"


def generator(text: str) -> tuple[dict[str, str], str]:
    return {}, f'<meta name="generator" content="{text}">'


def script(address: str) -> tuple[dict[str, str], str]:
    return {}, f'<script src="{address}"></script>'


SIGNS: dict[str, list[tuple[dict[str, str], str]]] = {
    "bitrix": [
        ({"X-Powered-CMS": "Bitrix Site Manager (0123)"}, ""),
        ({"Set-Cookie": "BITRIX_SM_GUEST_ID=1; path=/"}, ""),
        script("/bitrix/js/main/core/core.min.js?17000"),
        ({}, '<link rel="stylesheet" href="/local/templates/main/styles.css">'),
        ({}, '<img src="/upload/iblock/0a1/photo.jpg">'),
    ],
    "discourse": [generator("Discourse 3.5.0 - https://github.com/discourse/discourse")],
    "dle": [generator("DataLife Engine (http://dle-news.ru)"), ({}, "<script>var dle_root='/';")],
    "dokuwiki": [generator("DokuWiki"), script("/lib/exe/js.php?t=dokuwiki")],
    "drupal": [
        generator("Drupal 10 (https://www.drupal.org)"),
        ({"X-Generator": "Drupal 11 (https://www.drupal.org)"}, ""),
        ({}, '<img src="/sites/default/files/a.png">'),
    ],
    "ghost": [generator("Ghost 5.90")],
    "hostcms": [({}, '<img src="/hostcmsfiles/logo.png">')],
    "instantcms": [generator("InstantCMS")],
    "invision": [({"Set-Cookie": "ips4_guestTime=1"}, ""), ({}, "<body data-ipsHook='x'>")],
    "joomla": [
        generator("Joomla! - Open Source Content Management"),
        script("/media/system/js/c.js"),
    ],
    "livejournal": [],
    "mediawiki": [generator("MediaWiki 1.43.0")],
    "mybb": [
        ({}, '<a href="https://mybb.com">MyBB</a>'),
        ({"Set-Cookie": "mybb[lastvisit]=1"}, ""),
    ],
    "netcat": [({}, '<a href="/netcat_files/12/order.pdf">order</a>')],
    "phpbb": [({"Set-Cookie": "phpbb3_a1b2_u=1"}, ""), ({}, '<body id="phpbb" class="ltr">')],
    "smf": [({}, '<script>var smf_scripturl = "https://site.example/index.php";')],
    "squarespace": [({"Server": "Squarespace"}, ""), ({}, "<!-- This is Squarespace. -->")],
    "tilda": [
        script("https://static.tildacdn.com/js/tilda-blocks-page1.min.js"),
        ({}, "<!-- Made on Tilda -->"),
        script("/js/tilda-scripts-3.0.min.js"),
    ],
    "ucoz": [({"Server": "uServ/3.2.2"}, ""), script("//s101.ucoz.net/src/jquery-3.3.1.min.js")],
    "vbulletin": [generator("vBulletin 4.2.5"), script("/clientscript/vbulletin-core.js?v=425")],
    "wix": [generator("Wix.com Website Builder"), ({"X-Wix-Request-Id": "17"}, "")],
    "wordpress": [
        generator("WordPress 6.8"),
        ({"Link": '<https://site.example/wp-json/>; rel="https://api.w.org/"'}, ""),
        script("/blog/wp-includes/js/jquery/jquery.min.js"),
    ],
    "xenforo": [({}, '<html id="XF" lang="en">'), ({"Set-Cookie": "xf_csrf=1"}, "")],
}

LEFT_OUT: dict[str, list[str]] = {
    "bitrix": [
        "/bitrix/admin/index.php",
        "/auth/?backurl=/news/",
        "/personal/cart/",
        "/search/index.php?q=a",
        "/news/12/?print=Y",
        "/catalog/?sort=price&order=asc",
        "/catalog/?arrFilter_12_MIN=5&set_filter=y",
        "/news/?login=yes",
        "/shop/lamp/?action=ADD2BASKET&id=5",
    ],
    "discourse": ["/u/keeper", "/search?q=lamp", "/raw/12", "/latest?order=views"],
    "dle": [
        "/print:page,1,12-lamp.html",
        "/user/keeper/",
        "/index.php?do=auth-social",
        "/newposts/",
    ],
    "dokuwiki": ["/doku.php?id=start&do=edit", "/start?do=login&sectok=", "/start?rev=1700000000"],
    "drupal": ["/user/login?destination=node/5", "/admin", "/node/5/edit", "/comment/reply/5"],
    "ghost": ["/ghost/#/signin", "/members/?token=1"],
    "hostcms": ["/users/", "/captcha.php?id=1", "/search/?text=a"],
    "instantcms": ["/go/url=https://other.example/", "/auth/login", "/comments/track/5"],
    "invision": ["/profile/5-keeper/", "/topic/5-lamp/?do=getNewComment", "/search/?q=a"],
    "joomla": [
        "/component/users/?view=login",
        "/index.php?option=com_users&view=registration",
        "/news/5-lamp?print=1&layout=default",
        "/news?format=feed&type=rss",
    ],
    "livejournal": ["/5.html?mode=reply", "/5.html?replyto=7", "/friends"],
    "mediawiki": [
        "/index.php?title=Lamp&action=edit",
        "/wiki/Special:RecentChanges",
        "/wiki/%D0%A1%D0%BB%D1%83%D0%B6%D0%B5%D0%B1%D0%BD%D0%B0%D1%8F:%D0%9F%D0%BE%D0%B8%D1%81%D0%BA",
        "/index.php?title=Lamp&oldid=5",
    ],
    "mybb": ["/member.php?action=profile&uid=5", "/printthread.php?tid=5", "/showthread.php?pid=7"],
    "netcat": ["/netcat/modules/auth/?a=1", "/news/add_reply.html", "/news/?action=add"],
    "phpbb": ["/ucp.php?mode=login", "/viewtopic.php?p=7", "/app.php/feed/forum/106"],
    "smf": [
        "/index.php?action=profile;u=5",
        "/index.php?topic=5.msg7",
        "/index.php?topic=5.0;prev_next=next",
        "/index.php/topic,5.msg7.html",
        "/harbour/lamp/msg7/?topicseen",
        "/harbour/?action=.xml;type=rss",
    ],
    "squarespace": ["/cart", "/blog?format=json", "/search?q=a"],
    "tilda": ["/tilda/click/popup/?x=1"],
    "ucoz": ["/panel/", "/index/3", "/index/8-5", "/search/?q=a", "/register"],
    "vbulletin": ["/member.php?u=5", "/showthread.php?p=7", "/printthread.php?t=5", "/login.php"],
    "wix": ["/account/my-orders", "/cart-page"],
    "wordpress": [
        "/wp-admin/",
        "/wp-login.php?redirect_to=%2F",
        "/wp-json/wp/v2/posts/5",
        "/2026/lamp/feed/",
        "/?s=lamp",
        "/shop/?add-to-cart=5",
    ],
    "xenforo": ["/members/keeper.5/", "/threads/lamp.5/latest", "/login/", "/posts/7/react"],
}

KEPT: dict[str, list[str]] = {
    "bitrix": [
        "/news/?ELEMENT_ID=12",
        "/news/?PAGEN_1=2",
        "/personal/",  # some sites have their staff here
        "/about/order/",
        "/catalog/lamps/",
        "/news/author/",
        "/upload/iblock/0a1/order.pdf",
    ],
    "discourse": ["/t/lamp/5", "/c/news/4", "/latest?page=2"],
    "dle": ["/news/12-lamp.html", "/page/2/", "/index.php?newsid=12"],
    "dokuwiki": [
        "/doku.php?id=start",
        "/start?do=index",
        "/lib/exe/detail.php?id=start&media=a.png",
    ],
    "drupal": ["/node/5", "/news?page=2", "/administration-of-the-port", "/user-guide"],
    "ghost": ["/lamp/", "/members-of-the-crew/"],
    "hostcms": ["/news/", "/administration/", "/search-and-rescue/"],
    "instantcms": ["/news/5-lamp.html", "/redirection-of-the-river"],
    "invision": ["/topic/5-lamp/?page=2", "/forum/2-harbour/"],
    "joomla": ["/news/5-lamp", "/index.php?option=com_content&view=article&id=5", "/news?start=10"],
    "livejournal": ["/5.html", "/5.html?thread=7", "/2026/12/31/"],
    "mediawiki": [
        "/wiki/Lamp",
        "/index.php?title=Lamp",
        "/wiki/Special:AllPages",
        "/index.php?title=Special:AllPages&from=Lamp",
        "/wiki/Special:FilePath/Lamp.png",
        "/wiki/Special:MyLanguage/Help:Contents",
        "/wiki/File:Lamp.png",
    ],
    "mybb": ["/showthread.php?tid=5", "/showthread.php?tid=5&page=2", "/forumdisplay.php?fid=2"],
    "netcat": ["/news/news_12.html", "/netcat_files/12/order.pdf", "/news/?curPos=10"],
    "phpbb": ["/viewtopic.php?f=2&t=5", "/viewtopic.php?t=5&start=20", "/download/file.php?id=5"],
    "smf": ["/index.php?topic=5.0", "/index.php?topic=5.20", "/index.php?board=2.0"],
    "squarespace": ["/blog/lamp", "/blog?offset=1700000000"],
    "tilda": ["/tilda-and-others", "/news/lamp"],
    "ucoz": ["/index/about/0-5", "/news/lamp/2026-12-31-5", "/index/0-3", "/load/1-1-0-5"],
    "vbulletin": ["/showthread.php?t=5&page=2", "/forumdisplay.php?f=2", "/attachment.php?id=5"],
    "wix": ["/accounting", "/post/lamp"],
    "wordpress": ["/feed/", "/2026/lamp/", "/?p=12", "/page/2/", "/wp-content/uploads/order.pdf"],
    "xenforo": ["/threads/lamp.5/page-2", "/forums/harbour.2/", "/attachments/lamp-png.5/"],
}


def test_every_profile_is_tested() -> None:
    known = set(cms.available())
    assert known == set(SIGNS) == set(LEFT_OUT) == set(KEPT)
    for name in known:
        assert cms.load(name).id == name and cms.load(name).source


@pytest.mark.parametrize("name", sorted(SIGNS))
def test_fr_det_16_each_sign_is_enough(name: str) -> None:
    for headers, body in SIGNS[name]:
        found = cms.recognize(f"{SITE}/", headers.items(), f"<html><head></head>{body}</html>")
        assert found is not None and found.profile.id == name, (headers, body)
        assert len(found.evidence) == 1


@pytest.mark.parametrize(
    ("url", "name"),
    [
        ("https://school5.gosweb.gosuslugi.ru/news/", "netcat"),
        ("https://keeper.livejournal.com/", "livejournal"),
        ("https://gosuslugi.ru/", None),
        ("https://notlivejournal.com/", None),
    ],
)
def test_fr_det_16_the_host_is_a_sign(url: str, name: str | None) -> None:
    found = cms.recognize(url, [], "<html></html>")
    assert (found.profile.id if found else None) == name


@pytest.mark.parametrize(
    "body",
    [
        '<img src="https://other.example/upload/iblock/0a1/photo.jpg">',
        '<script src="https://other.example/wp-includes/js/jquery.js"></script>',
        '<a href="https://other.example/wp-content/uploads/order.pdf">order</a>',
        '<a href="https://www.drupal.org/">How we moved from Drupal to files</a>',
        '<meta name="generator" content="Hugo 0.140">',
        "<p>1C-Bitrix, WordPress, Joomla! and MediaWiki</p>",
        '<meta name="generator"><script src="http://[::1"></script><base href="http://[::1">',
    ],
)
def test_fr_det_16_what_is_of_another_site_is_no_sign(body: str) -> None:
    assert cms.recognize(f"{SITE}/", [], f"<html><body>{body}</body></html>") is None


def test_fr_det_16_what_the_system_says_of_itself_counts_more() -> None:
    """A site that moved to another system keeps the addresses of its old files."""
    page = '<meta name="generator" content="WordPress 6.8"><img src="/sites/default/files/old.png">'
    found = cms.recognize(f"{SITE}/", [], page)
    assert found is not None and found.profile.id == "wordpress"


@pytest.mark.parametrize("name", sorted(LEFT_OUT))
def test_fr_det_14_what_a_profile_leaves_out(name: str) -> None:
    rules = IgnoreRules([cms.load(name).ignore])
    rules.compile(["site.example"])
    assert [one for one in LEFT_OUT[name] if rules.match(SITE + one) is None] == []
    assert [one for one in KEPT[name] if rules.match(SITE + one) is not None] == []
    # only the site itself has this system
    assert not [one for one in LEFT_OUT[name] if rules.match("https://other.example" + one)]


# --- the crawl ------------------------------------------------------------------------------


class BitrixSite(CrawlSite):
    """A start page with links to service pages, and a page that says who made it."""

    first = '<script src="/bitrix/js/core.js"></script>'

    def __init__(self) -> None:
        super().__init__(0, 0, 0)

    def _build(self, sections: int, articles: int, listed: int) -> None:
        self._page(
            "/",
            [
                "/news/",
                "/news/?print=Y",
                "/auth/?login=yes",
                "/news/?bxajaxid=7",
                "/go",
                "/listed/",
            ],
            images=["/upload/photo.png?print=Y"],
        )
        start = self.answers["/"]
        start.body = start.body.replace(b"</head>", self.first.encode() + b"</head>")
        self._page("/news/", ["/", "/listed/?sort=date"])
        self._page("/listed/", ["/"])
        self._page("/listed/?sort=date", ["/"], title="The list by date")
        self._page("/news/?print=Y", ["/"], title="News for the printer")
        self._page("/auth/?login=yes", ["/"], title="Login")
        self._page("/news/?bxajaxid=7", ["/"], title="A part of the news")
        self._add("/go", "text/html", "", 302, "/auth/?login=yes")
        for path, mime in (
            ("/bitrix/js/core.js", "text/javascript"),
            ("/upload/photo.png?print=Y", "image/png"),
            ("/img/shared.png", "image/png"),
            ("/css/main.css", "text/css"),
        ):
            self._add(path, mime, path)
        self._sitemap("/sitemap.xml", "urlset", ["/listed/?sort=date"])


def paths(result: RunResult, site: CrawlSite) -> set[str]:
    assert result.capture_dir, result.message
    return {url.removeprefix(site.url) for url in all_urls(result.capture_dir)}


def skipped(result: RunResult, site: CrawlSite) -> dict[str, str]:
    assert result.capture_dir
    rows = tsv(result.capture_dir / "data/web/logs/skipped.tsv")
    return {row["url"].removeprefix(site.url): row["reason"] for row in rows}


def coverage(result: RunResult) -> dict[str, Any]:
    assert result.capture_dir
    manifest = json.loads((result.capture_dir / "maruvan.json").read_text(encoding="utf-8"))
    found: dict[str, Any] = manifest["coverage"]
    return found


SERVICE = {"/news/?print=Y", "/auth/?login=yes", "/news/?bxajaxid=7"}


def test_fr_det_14_the_crawl_finds_the_system_itself(tmp_path: Path) -> None:
    with BitrixSite() as site:
        result = run(project(tmp_path, f"{site.url}/"), tmp_path)
        assert result.exit_code == 0, result.message
        seen, left = paths(result, site), skipped(result, site)
        assert not seen & SERVICE
        assert left["/news/?print=Y"] == left["/auth/?login=yes"] == "profile:bitrix"
        # the parameter is taken off, the page behind it is there once
        assert site.requests["/news/"] == 1 and site.requests["/news/?bxajaxid=7"] == 0
        # a file of a page is no page, and the sitemap calls its pages content
        assert {"/upload/photo.png?print=Y", "/listed/", "/listed/?sort=date", "/go"} <= seen
        assert coverage(result)["crawl_profile"] == "bitrix"


@pytest.mark.parametrize("first", ["", '<meta name="generator" content="Hugo">'])
def test_fr_det_14_a_site_without_a_known_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    monkeypatch.setattr(BitrixSite, "first", first)
    with BitrixSite() as site:
        result = run(project(tmp_path, f"{site.url}/"), tmp_path)
        assert paths(result, site) >= SERVICE
        assert "crawl_profile" not in coverage(result)


def test_fr_det_14_none_turns_it_off(tmp_path: Path) -> None:
    with BitrixSite() as site:
        options = "    crawl_profile: none\n"
        result = run(project(tmp_path, f"{site.url}/", options), tmp_path)
        assert paths(result, site) >= SERVICE
        assert "crawl_profile" not in coverage(result)


def test_fr_det_14_a_named_profile_counts_without_signs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(BitrixSite, "first", "")
    with BitrixSite() as site:
        options = "    crawl_profile: bitrix\n"
        result = run(project(tmp_path, f"{site.url}/", options), tmp_path)
        assert not paths(result, site) & SERVICE


def test_fr_det_14_a_profile_of_the_project(tmp_path: Path) -> None:
    (tmp_path / "harbour.yaml").write_text(
        "id: harbour\nignore: ['^/news/$']\nignore_params: ['log*']\n", encoding="utf-8"
    )
    with BitrixSite() as site:
        options = "    crawl_profile: harbour.yaml\n"
        result = run(project(tmp_path, f"{site.url}/", options), tmp_path)
        left = skipped(result, site)
        assert left["/news/"] == left["/auth/?login=yes"] == "profile:harbour"
        assert "/news/?print=Y" in paths(result, site)


def test_fr_det_14_a_start_url_is_saved_though_a_profile_has_it(tmp_path: Path) -> None:
    """What the user names is wanted, and so is the page where its redirect leads."""
    with BitrixSite() as site:
        options = f"    seeds: ['{site.url}/go', '{site.url}/news/?bxajaxid=7']\n"
        result = run(project(tmp_path, f"{site.url}/", options), tmp_path)
        seen = paths(result, site)
        assert {"/go", "/auth/?login=yes", "/news/?bxajaxid=7"} <= seen
        assert "/news/?print=Y" not in seen


def test_fr_det_14_the_scope_page_has_no_profile(tmp_path: Path) -> None:
    with BitrixSite() as site:
        result = run(project(tmp_path, f"{site.url}/", "    scope: page\n"), tmp_path)
        assert "crawl_profile" not in coverage(result)


def test_fr_det_14_a_stopped_capture_keeps_its_profile(tmp_path: Path) -> None:
    """``continue_partial`` reads the saved start page again and learns the system from it."""
    with BitrixSite() as site:
        options = "    continue_partial: true\n    max_pages: 1\n    use_sitemaps: false\n"
        path = project(tmp_path, f"{site.url}/", options)
        first = run(path, tmp_path)
        assert coverage(first)["crawl_profile"] == "bitrix" and not coverage(first)["complete"]
        path.write_text(path.read_text(encoding="utf-8").replace("max_pages: 1", "max_pages: 50"))
        second = run(path, tmp_path)
        assert second.exit_code == 0, second.message
        assert site.requests["/"] == 1
        assert not paths(second, site) & SERVICE
        assert coverage(second)["crawl_profile"] == "bitrix"


def test_fr_det_14_a_dry_run_names_the_profile(tmp_path: Path) -> None:
    with BitrixSite() as site:
        plan = run(project(tmp_path, f"{site.url}/"), tmp_path, dry_run=True).plan
        assert plan is not None
        found = _find(plan, "crawl_profile")
        assert found["id"] == "bitrix" and found["evidence"] == ["file: /bitrix/js/core.js"]
        assert _find(plan, "max_query_variants") == 5000
        assert site.requests["/"] == 1


def _find(value: Any, name: str) -> Any:
    """The first value under this name, at any depth."""
    if isinstance(value, Mapping):
        if name in value and not isinstance(value[name], str):
            return value[name]
        value = list(value.values())
    if isinstance(value, list):
        for one in value:
            if (found := _find(one, name)) is not None:
                return found
    return None


def test_fr_det_14_the_project_has_the_last_word_on_the_trap_guard(tmp_path: Path) -> None:
    with BitrixSite() as site:
        options = "    max_query_variants: 100\n"  # the default, but the project says so
        plan = run(project(tmp_path, f"{site.url}/", options), tmp_path, dry_run=True).plan
        assert _find(plan, "max_query_variants") == 100


def test_fr_det_14_the_sitemap_of_the_system_is_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(BitrixSite, "first", "<!-- Made on Tilda -->")
    with BitrixSite() as site:
        site._page("/tpost/lamp", ["/"])
        site._sitemap("/sitemap-feeds.xml", "urlset", ["/tpost/lamp"])
        result = run(project(tmp_path, f"{site.url}/"), tmp_path)
        assert "/tpost/lamp" in paths(result, site)


def test_fr_ver_05_what_a_profile_leaves_out_is_not_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project that gets a profile with a new version saves less: nothing was deleted."""
    site = Website(tmp_path)
    with site.serve(monkeypatch):
        site.put("/news", "/news?print=Y", "/old")
        site.run(crawl_profile="none")
        assert site.events() == {"new": {"/", "/news", "/news?print=Y", "/old"}}
        site.drop("/old", "/news?print=Y")
        site.asked.clear()
        result = site.run(crawl_profile="bitrix")
        assert result.exit_code == 0, result.message
        assert "/news?print=Y" not in site.asked and site.lost() == {"/old"}


# --- detection and options --------------------------------------------------------------------


def test_fr_det_14_detection_names_the_system() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/":
            return httpx.Response(404)
        return html("<title>Port</title>", **{"X-Powered-CMS": "Bitrix Site Manager (0123)"})

    result = run_detect("https://example.org/", handler)
    check_schema(result)
    [found] = result["candidates"]
    assert found["resource_type"] == "website" and found["attributes"] == {"cms": "bitrix"}
    assert found["evidence"] == ["HTML page", "1C-Bitrix: header: x-powered-cms: Bitrix"]


@pytest.mark.parametrize("model", [WebSiteHttpOptions, WebSiteBrowserOptions])
def test_fr_det_14_an_unknown_profile_is_refused(
    model: type[WebSiteHttpOptions] | type[WebSiteBrowserOptions],
) -> None:
    for name in ("auto", "none", "wordpress", "own.yaml"):
        assert model.model_validate({"crawl_profile": name}).crawl_profile == name
    with pytest.raises(ValueError, match="unknown crawl profile 'wordpres'"):
        model.model_validate({"crawl_profile": "wordpres"})


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "has no id"),
        ({"id": "x", "ignored": []}, "unknown fields"),
        ({"id": "x", "ignore": "/a"}, "not a list"),
        ({"id": "x", "ignore": ["("]}, "bad pattern"),
        ({"id": "x", "signs": {"smell": ["a"]}}, "signs are lists"),
        ({"id": "x", "signs": {"header": ["("]}}, "bad pattern"),
        ({"id": "x", "ignore_sets": ["nothing"]}, "unknown ignore sets"),
        ({"id": "x", "max_query_variants": 0}, "not a number"),
        ({"id": "x", "sitemaps": ["sitemap.xml"]}, "begins with /"),
    ],
)
def test_a_broken_profile_says_what_is_wrong(data: dict[str, Any], message: str) -> None:
    with pytest.raises(UsageError, match=message):
        profiles.parse(data, "own.yaml")


def more() -> list[dict[str, Any]]:
    return [
        {"id": "harbour", "signs": {"generator": ["^Harbour CMS"]}, "ignore": ["/desk/"]},
        {"id": "bitrix", "ignore": ["/"]},  # a built-in one wins
    ]


def test_fr_det_16_plugins_bring_profiles(monkeypatch: pytest.MonkeyPatch) -> None:
    def points(*, group: str) -> list[EntryPoint]:
        assert group == "maruvan.crawl_profiles"
        return [
            EntryPoint("harbour", "test_crawl_profiles:more", group),
            EntryPoint("broken", "no_such_module:more", group),
        ]

    monkeypatch.setattr(profiles, "entry_points", points)
    profiles._known.cache_clear()
    try:
        found = cms.recognize(f"{SITE}/", [], '<meta name="generator" content="Harbour CMS 2">')
        assert found is not None and found.profile.id == "harbour"
        assert cms.load("bitrix").name == "1C-Bitrix"
    finally:
        profiles._known.cache_clear()
