from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
from jsonschema import Draft202012Validator

import maruvan_schemas
from maruvan_core.detect import detect_sync
from maruvan_core.drafts import choose
from maruvan_core.http import HttpSession

Handler = Callable[[httpx.Request], httpx.Response]

MW_HTML = """<html><head><title>Main Page - Test Wiki</title>
<meta name="generator" content="MediaWiki 1.41.0">
<link rel="EditURI" type="application/rsd+xml" href="/w/api.php?action=rsd">
</head><body><div id="mw-content-text">Hello</div></body></html>"""

MW_SITEINFO = {
    "batchcomplete": True,
    "query": {
        "general": {
            "sitename": "Test Wiki",
            "generator": "MediaWiki 1.41.0",
            "base": "https://wiki.example.org/wiki/Main_Page",
            "lang": "ru",
        },
        "statistics": {"pages": 120, "articles": 40, "edits": 900, "images": 7},
    },
}

# a wiki without its API is a website: over HTTP first, or in a browser
WEB_COPIES = ["web.site.http", "web.site.browser", "web.site.browsertrix"]


def html(body: str, status: int = 200, **headers: str) -> httpx.Response:
    return httpx.Response(
        status, text=body, headers={"content-type": "text/html; charset=utf-8", **headers}
    )


def json_response(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status, content=json.dumps(data).encode(), headers={"content-type": "application/json"}
    )


def run_detect(url: str, handler: Handler) -> dict[str, Any]:
    session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
    result = detect_sync(url, http=session)
    Draft202012Validator(maruvan_schemas.load("detection")).validate(result)
    return result


def by_type(result: dict[str, Any], resource_type: str) -> dict[str, Any]:
    return next(c for c in result["candidates"] if c["resource_type"] == resource_type)


def test_mediawiki_detected_with_api_and_recommended() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/w/api.php":
            return json_response(MW_SITEINFO)
        if request.url.path in ("/wiki/Main_Page", "/"):
            return html(MW_HTML)
        return html("not found", 404)

    result = run_detect("https://wiki.example.org/wiki/Main_Page", handler)
    candidate = by_type(result, "website.mediawiki")
    assert candidate["canonical_url"] == "https://wiki.example.org/wiki/Main_Page"
    assert candidate["title"] == "Test Wiki"
    assert candidate["access"]["api"] == "enabled"
    assert candidate["estimate"] == {"pages": 120, "articles": 40, "revisions": 900, "files": 7}
    assert candidate["attributes"]["api_url"] == "https://wiki.example.org/w/api.php"
    strategies = {s["strategy_id"]: s for s in candidate["strategies"]}
    assert strategies["wiki.mediawiki.api"]["recommended"] is True
    assert "web.site.http" in strategies  # a web copy stays available
    choice = choose(result, resource_type="website.mediawiki", policy="recommended")
    assert choice.strategy_id == "wiki.mediawiki.api"


def test_mediawiki_without_api_leaves_web_copy() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/w/api.php":
            return html("API disabled", 403)
        return html(MW_HTML)

    result = run_detect("https://old.example.org/", handler)
    candidate = by_type(result, "website.mediawiki")
    assert candidate["access"]["api"] == "disabled"
    assert [s["strategy_id"] for s in candidate["strategies"]] == WEB_COPIES


def test_private_mediawiki_needs_auth() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/w/api.php":
            return json_response({"error": {"code": "readapidenied", "info": "no"}})
        return html(MW_HTML)

    candidate = by_type(run_detect("https://private.example.org/", handler), "website.mediawiki")
    assert candidate["access"] == {"level": "needs_auth", "api": "private"}


def test_wikimedia_project_warns_about_dumps() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/w/api.php":
            data = json.loads(json.dumps(MW_SITEINFO))
            data["query"]["general"]["base"] = "https://ru.wikipedia.org/wiki/Main"
            data["query"]["statistics"]["pages"] = 8_000_000
            return json_response(data)
        return html(MW_HTML)

    result = run_detect("https://ru.wikipedia.org/wiki/Main", handler)
    candidate = by_type(result, "website.mediawiki")
    assert candidate["attributes"]["wikimedia"] is True
    [assessment] = [s for s in candidate["strategies"] if s["strategy_id"] == "wiki.mediawiki.api"]
    assert any("dumps.wikimedia.org" in w for w in assessment["warnings"])
    assert any("max_pages" in w for w in assessment["warnings"])


def test_plain_site_is_not_a_wiki() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return html("<html><head><title>Shop</title></head><body>hi</body></html>")

    result = run_detect("https://shop.example.org/", handler)
    assert [c["resource_type"] for c in result["candidates"]] == ["website"]


DW_HTML = """<html><head><title>start [Docs]</title>
<meta name="generator" content="DokuWiki"/>
<link rel="stylesheet" href="/wiki/lib/exe/css.php?t=dokuwiki&amp;tseed=1"/>
</head><body>start</body></html>"""

DW_INDEX = """<div id="index__tree"><ul class="idx">
<li><a href="/wiki/doku.php?id=start&amp;idx=ns" class="idx_dir">ns</a></li>
<li><a href="/wiki/doku.php?id=start" class="wikilink1" title="start">start</a></li>
</ul></div>"""


def test_dokuwiki_detected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/wiki/doku.php" and request.url.params.get("do") == "index":
            return html(DW_INDEX)
        return html(DW_HTML)

    result = run_detect("https://docs.example.org/wiki/doku.php?id=start", handler)
    candidate = by_type(result, "website.dokuwiki")
    assert candidate["canonical_url"] == "https://docs.example.org/wiki/"
    assert candidate["access"]["api"] == "enabled"
    strategies = {s["strategy_id"]: s for s in candidate["strategies"]}
    assert strategies["wiki.dokuwiki.api"]["recommended"] is True


CF_HTML = """<html><head><title>Home - Engineering - Confluence</title>
<meta name="ajs-base-url" content="https://c.example.org/confluence">
<meta name="ajs-version-number" content="8.5.4">
</head><body>Home</body></html>"""


def test_confluence_space_detected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/confluence/rest/api/space":
            return json_response({"results": [{"key": "ENG"}], "size": 1})
        return html(CF_HTML)

    url = "https://c.example.org/confluence/display/ENG/Home"
    candidate = by_type(run_detect(url, handler), "website.confluence")
    assert candidate["canonical_url"] == url
    assert candidate["attributes"] == {
        "base_url": "https://c.example.org/confluence",
        "space": "ENG",
        "version": "8.5.4",
    }
    strategies = {s["strategy_id"]: s for s in candidate["strategies"]}
    assert strategies["wiki.confluence.api"]["recommended"] is True


def test_confluence_login_only() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rest/api/space"):
            return json_response({"message": "login"}, 401)
        return html(CF_HTML)

    candidate = by_type(
        run_detect("https://c.example.org/confluence/", handler), "website.confluence"
    )
    assert candidate["access"] == {"level": "needs_auth", "api": "private"}
    assert [s["strategy_id"] for s in candidate["strategies"]] == WEB_COPIES


XW_HTML = """<html data-xwiki-reference="xwiki:Main.WebHome" data-xwiki-wiki="xwiki"
data-xwiki-rest-url="/xwiki/rest/wikis/xwiki/spaces/Main/pages/WebHome">
<head><title>Home - XWiki</title></head><body>Home</body></html>"""


def test_xwiki_detected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/xwiki/rest/":
            return json_response({"version": "17.4.4"})
        if request.url.path == "/xwiki/rest/wikis/xwiki/pages":
            return json_response({"pageSummaries": [{"id": "xwiki:Main.WebHome"}]})
        return html(XW_HTML)

    result = run_detect("https://x.example.org/xwiki/bin/view/Main/", handler)
    candidate = by_type(result, "website.xwiki")
    assert candidate["canonical_url"] == "https://x.example.org/xwiki/"
    assert candidate["attributes"] == {
        "rest_url": "https://x.example.org/xwiki/rest",
        "wiki": "xwiki",
        "version": "17.4.4",
    }
    strategies = {s["strategy_id"]: s for s in candidate["strategies"]}
    assert strategies["wiki.xwiki.api"]["recommended"] is True


def test_confluence_cloud_probes_v2() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/wiki/api/v2/spaces":
            return json_response({"results": [{"id": "1", "key": "ENG"}], "_links": {}})
        return html(
            CF_HTML.replace("https://c.example.org/confluence", "https://e.atlassian.net/wiki")
        )

    url = "https://e.atlassian.net/wiki/spaces/ENG/overview"
    candidate = by_type(run_detect(url, handler), "website.confluence")
    assert candidate["access"]["api"] == "enabled"
    assert "/wiki/rest/api/space" not in seen


def test_wiki_pages_behind_bot_check_but_open_api() -> None:
    """Fandom: HTML pages answer a challenge, api.php answers JSON."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api.php":
            data = json.loads(json.dumps(MW_SITEINFO))
            data["query"]["general"]["base"] = "https://hp.fandom.com/wiki/Main_Page"
            return json_response(data)
        return html("<title>Just a moment...</title>", 403)

    result = run_detect("https://hp.fandom.com/wiki/Main_Page", handler)
    assert result["availability"] == "blocked"
    candidate = by_type(result, "website.mediawiki")
    assert candidate["attributes"]["api_url"] == "https://hp.fandom.com/api.php"
    assert candidate["access"]["api"] == "enabled"


def test_blocked_page_without_wiki_api_gives_nothing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return html("<title>Bot Check</title>", 402)

    result = run_detect("https://bots.example.org/wiki/Page", handler)
    assert result["availability"] == "blocked"
    assert result["candidates"] == []


WJ_HTML = """<html><head><title>Docs</title>
<script>var siteConfig = {"title":"Docs Wiki","lang":"en"};</script>
<script src="/_assets/js/app.js?1700000000"></script></head>
<body><div id="root"></div></body></html>"""


def test_wikijs_detected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/graphql":
            return json_response({"data": {"pages": {"list": [{"id": 1}]}}})
        return html(WJ_HTML)

    result = run_detect("https://docs.example.org/en/home", handler)
    candidate = by_type(result, "website.wikijs")
    assert candidate["canonical_url"] == "https://docs.example.org/"
    assert candidate["title"] == "Docs Wiki" and candidate["access"]["api"] == "enabled"
    strategies = {s["strategy_id"]: s for s in candidate["strategies"]}
    assert strategies["wiki.wikijs.graphql"]["recommended"] is True
