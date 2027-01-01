"""What a link is called first: the site, or the page in it (AC-02), and links that say little."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from maruvan_core import detect as core
from maruvan_core.detect import detect_sync
from maruvan_core.http import HttpSession

Handler = Callable[[httpx.Request], httpx.Response]
PAGE = "<html><head><title>Town</title></head><body><p>Words of the town.</p></body></html>"
WORDPRESS = PAGE.replace("</body>", '<img src="/blog/wp-content/a.png"></body>')
CONFLUENCE = PAGE.replace(
    "</head>", '<meta name="ajs-base-url" content="https://wiki.example.org/confluence"></head>'
)
ANUBIS = (
    "<html><head><title>Making sure you&#39;re not a bot!</title>"
    '<script id="anubis_challenge" type="application/json">{}</script></head></html>'
)


def html(text: str, **headers: str) -> httpx.Response:
    return httpx.Response(200, text=text, headers={"content-type": "text/html", **headers})


def found(url: str, handler: Handler) -> list[str]:
    session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
    candidates = detect_sync(url, http=session)["candidates"]
    return [f"{c['resource_type']}/{c['scope']}" for c in candidates]


def moved(pages: dict[str, str | tuple[str]]) -> Handler:
    """Pages by address; an address in a tuple is where the link leads."""

    def handler(request: httpx.Request) -> httpx.Response:
        page = pages.get(str(request.url))
        if isinstance(page, tuple):
            return httpx.Response(302, headers={"location": page[0]})
        return html(page) if page is not None else httpx.Response(404)

    return handler


@pytest.mark.parametrize(
    ("link", "target", "first"),
    [
        ("https://town.example.org/", "https://town.example.org/en/", "website/site"),
        ("https://town.example.org/", "https://other.example.org/start", "website/site"),
        ("https://town.example.org/en/", "https://town.example.org/en/home", "web.page/page"),
        ("https://short.example/abc", "https://town.example.org/en/", "web.page/page"),
        ("https://short.example/abc", "https://town.example.org/", "website/site"),
    ],
)
def test_ac_02_the_home_page_is_the_site_wherever_it_leads(
    link: str, target: str, first: str
) -> None:
    assert found(link, moved({link: (target,), target: PAGE}))[0] == first


def test_ac_02_the_address_of_a_platform_in_a_folder_is_its_site() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/blog/wp-json"):
            return httpx.Response(200, json={"name": "Blog", "namespaces": ["wp/v2"]})
        link = '<https://example.org/blog/wp-json/>; rel="https://api.w.org/"'
        return html(WORDPRESS, link=link)

    site, page = "website.wordpress/site", "web.page/page"
    assert found("https://example.org/blog/", handler) == [site, page]
    assert found("https://example.org/blog", handler) == [site, page]
    assert found("https://example.org/blog/post/", handler) == [page, site]


def test_ac_02_a_page_of_confluence_is_a_page() -> None:
    """Its site has the address of the page too, because that names the space."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rest/api/space"):
            return httpx.Response(200, json={"results": []})
        return html(CONFLUENCE)

    site, page = "website.confluence/site", "web.page/page"
    assert found("https://wiki.example.org/confluence/", handler) == [site, page]
    assert found("https://wiki.example.org/confluence/display/ENG/Home", handler) == [page, site]


def test_fr_det_08_a_bot_check_is_no_site() -> None:
    session = HttpSession(
        user_agent="test", transport=httpx.MockTransport(lambda _: html(ANUBIS)), retries=0
    )
    result = detect_sync("https://town.example.org/", http=session)
    assert (result["availability"], result["candidates"]) == ("blocked", [])


def test_fr_det_03_what_is_asked_after_the_first_answer_ends_in_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if "wp-json" in request.url.path:
            await asyncio.sleep(30)
        return html(WORDPRESS)

    monkeypatch.setattr(core, "PROBE_DEADLINE_S", 0.5)
    started = time.monotonic()
    assert found("https://example.org/", handler) == ["website.wordpress/site"]  # type: ignore[arg-type]
    assert time.monotonic() - started < 10


def test_fr_det_03_the_first_answer_may_take_longer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.5)
        return html(PAGE)

    monkeypatch.setattr(core, "PROBE_DEADLINE_S", 0.1)
    assert found("https://example.org/", handler) == ["website/site"]  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("view", "scope"), [("public-file-share", "file"), ("public-share", "folder")]
)
def test_the_page_of_a_new_nextcloud_tells_a_file_from_a_folder(view: str, scope: str) -> None:
    def state(name: str, value: Any) -> str:
        code = base64.b64encode(json.dumps(value).encode()).decode()
        return f'<input type="hidden" id="initial-state-files_sharing-{name}" value="{code}">'

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/status.php":
            return httpx.Response(200, json={"installed": True, "productname": "Nextcloud"})
        return html(state("isPublic", True) + state("view", view) + state("filename", "Карта.pdf"))

    session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
    result = detect_sync("https://cloud.example.org/s/AbCdEf123456", http=session)
    [candidate] = result["candidates"]
    assert (candidate["scope"], candidate["title"]) == (scope, "Карта.pdf")
