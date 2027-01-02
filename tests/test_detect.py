from __future__ import annotations

import gzip
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import maruvan_cli.app as cli
import maruvan_schemas
from maruvan_core.detect import detect_sync, normalize_url
from maruvan_core.http import HttpSession
from maruvan_core.registry import discover_detectors

Handler = Callable[[httpx.Request], httpx.Response]

WP_HTML = """<html><head><title>Example Blog</title>
<meta name="generator" content="WordPress 6.6">
</head><body><img src="/wp-content/uploads/a.jpg"></body></html>"""

TG_HTML = """<html><head><meta property="og:title" content="Example Channel">
<meta property="og:description" content="News"></head><body>
<div class="tgme_page_extra">12 345 subscribers</div></body></html>"""

TG_PREVIEW = """<div class="tgme_widget_message" data-post="example/120"></div>
<div class="tgme_widget_message" data-post="example/121"></div>"""


def html(body: str, **headers: str) -> httpx.Response:
    return httpx.Response(
        200, text=body, headers={"content-type": "text/html; charset=utf-8", **headers}
    )


def run_detect(url: str, handler: Handler) -> dict[str, Any]:
    session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
    return detect_sync(url, http=session)


def check_schema(result: dict[str, Any]) -> None:
    Draft202012Validator(maruvan_schemas.load("detection")).validate(result)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("example.org", "https://example.org/"),
        ("@durov_news", "https://t.me/durov_news"),
        ("t.me/example", "https://t.me/example"),
        ("https://Example.ORG:443/a?utm_source=x&b=1#frag", "https://example.org/a?b=1"),
        ("https://пример.рф/страница", "https://xn--e1afmkfd.xn--p1ai/страница"),
        ("http://example.org:8080/?fbclid=1", "http://example.org:8080/"),
    ],
)
def test_normalize_url(raw: str, expected: str) -> None:
    assert normalize_url(raw) == expected


@pytest.mark.parametrize(
    "raw", ["not a link", "sftp://example.org/x", "https://user:pw@example.org/"]
)
def test_normalize_url_rejects(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_url(raw)


def test_builtin_detectors_are_registered() -> None:
    ids = [cls.id for cls in discover_detectors()]
    assert ids[-1] == "web"
    assert {"file", "wordpress", "telegram", "yandex_disk", "google_drive"} <= set(ids)


def test_file_with_recommended_strategy() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"%PDF-1.7",
            headers={"content-type": "application/pdf", "content-length": "8"},
        )

    result = run_detect("https://example.org/docs/report.pdf", handler)
    check_schema(result)
    first = result["candidates"][0]
    assert (first["resource_type"], first["scope"]) == ("file", "file")
    assert first["strategies"][0]["strategy_id"] == "file.http"
    assert first["strategies"][0]["recommended"] is True


def test_wordpress_site_with_estimates() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/wp-json/":
            body = {"name": "Example Blog", "namespaces": ["oembed/1.0", "wp/v2"]}
            return httpx.Response(200, json=body)
        if path.startswith("/wp-json/wp/v2/"):
            totals = {"posts": "1240", "pages": "80", "media": "3391", "comments": "5210"}
            kind = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=[{"id": 1}], headers={"x-wp-total": totals[kind]})
        link = '<https://blog.example.org/wp-json/>; rel="https://api.w.org/"'
        return html(WP_HTML, link=link)

    result = run_detect("https://blog.example.org/2024/05/post/", handler)
    check_schema(result)
    by_type = {c["resource_type"]: c for c in result["candidates"]}
    wp = by_type["website.wordpress"]
    assert wp["canonical_url"] == "https://blog.example.org/"
    assert wp["estimate"] == {"posts": 1240, "pages": 80, "media": 3391, "comments": 5210}
    assert wp["access"]["rest_api"] == "enabled"
    assert "website" not in by_type  # the generic site candidate is not duplicated
    assert result["candidates"][0]["resource_type"] == "web.page"  # deep link: page first


def test_wordpress_in_subdirectory() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/news/wp-json/":
            return httpx.Response(200, json={"name": "News", "namespaces": ["wp/v2"]})
        if "/wp-json/wp/v2/" in request.url.path:
            return httpx.Response(200, json=[], headers={"x-wp-total": "3"})
        return html(WP_HTML, link='<https://example.org/news/wp-json/>; rel="https://api.w.org/"')

    result = run_detect("https://example.org/news/", handler)
    wp = next(c for c in result["candidates"] if c["resource_type"] == "website.wordpress")
    assert wp["canonical_url"] == "https://example.org/news/"


def test_compressed_file_size_comes_from_head() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            assert request.headers["accept-encoding"] == "identity"
            return httpx.Response(
                200, headers={"content-type": "text/plain", "content-length": "11358"}
            )
        body = gzip.compress(b"x" * 11358)
        headers = {
            "content-type": "text/plain",
            "content-encoding": "gzip",
            "content-length": str(len(body)),
        }
        return httpx.Response(200, content=body, headers=headers)

    result = run_detect("https://example.org/LICENSE.txt", handler)
    assert result["candidates"][0]["estimate"] == {"bytes": 11358}


def test_telegram_channel_and_post() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/s/"):
            return html(TG_PREVIEW)
        return html(TG_HTML)

    result = run_detect("https://t.me/example/121", handler)
    check_schema(result)
    types = [c["resource_type"] for c in result["candidates"]]
    assert types[:2] == ["telegram.post", "telegram.channel"]
    channel = result["candidates"][1]
    assert channel["title"] == "Example Channel"
    assert channel["estimate"] == {"subscribers": 12345, "last_message_id": 121}
    assert channel["attributes"]["preview"] is True
    strategies = {s["strategy_id"]: s for s in channel["strategies"]}
    assert set(strategies) == {"telegram.channel.preview", "telegram.channel.mtproto"}
    preview = strategies["telegram.channel.preview"]
    assert preview["recommended"] and preview["estimate"]["last_message_id"] == 121
    # a public channel needs no account: the account strategy is offered, not recommended
    account = strategies["telegram.channel.mtproto"]
    assert not account["recommended"] and account["score"] < preview["score"]
    assert account["requires"] == ["credential:telegram"]
    assert any("limited or banned" in w for w in account["warnings"])  # FR-STR-12
    assert result["language"] == "en"  # FR-STR-15
    russian = detect_sync(
        "https://t.me/example/121",
        http=HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0),
        language="ru",
    )
    check_schema(russian)
    [first, *_] = russian["candidates"][1]["strategies"]
    assert russian["language"] == "ru" and "Не нужна учётная запись Telegram" in first["pros"]


def test_telegram_invite_needs_auth() -> None:
    result = run_detect("https://t.me/+AbCdEf123", lambda r: html("<html></html>"))
    channel = result["candidates"][0]
    assert channel["access"]["level"] == "needs_auth"
    # the web preview cannot open it; only a Telegram account can (catalog 1.6)
    [strategy] = channel["strategies"]
    assert strategy["strategy_id"] == "telegram.channel.mtproto" and strategy["recommended"]


@pytest.mark.parametrize("host", ["disk.yandex.ru", "disk.360.yandex.ru", "yadi.sk"])
def test_yandex_disk_public_folder(host: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "cloud-api.yandex.net":
            assert f"public_key=https%3A%2F%2F{host}%2Fd%2FAbC" in str(request.url)
            body = {"type": "dir", "name": "Отчёты", "_embedded": {"total": 42, "items": []}}
            return httpx.Response(200, json=body)
        return html("<html><title>Яндекс Диск</title></html>")

    result = run_detect(f"https://{host}/d/AbC", handler)
    check_schema(result)
    [first] = result["candidates"]
    assert (first["resource_type"], first["scope"], first["title"]) == (
        "cloud.yandex_disk",
        "folder",
        "Отчёты",
    )
    assert first["estimate"] == {"top_level_items": 42}


def test_google_drive_folder_with_resource_key() -> None:
    url = "https://drive.google.com/drive/folders/1AbC_dEf-123?resourcekey=0-XyZ"
    result = run_detect(url, lambda r: html("<html></html>"))
    check_schema(result)
    first = result["candidates"][0]
    assert first["resource_type"] == "cloud.gdrive"
    assert first["attributes"] == {"id": "1AbC_dEf-123", "kind": "folder", "resource_key": "0-XyZ"}


def test_generic_website() -> None:
    result = run_detect("https://example.org/", lambda r: html("<title>Example</title>"))
    assert [(c["resource_type"], c["title"]) for c in result["candidates"]] == [
        ("website", "Example")
    ]
    crawl, *browsers = result["candidates"][0]["strategies"]
    assert crawl["strategy_id"] == "web.site.http" and crawl["recommended"]
    # they can too, and take ten times longer
    assert [one["strategy_id"] for one in browsers] == ["web.site.browser", "web.site.browsertrix"]
    assert result["candidates"][0]["attributes"] == {}


SHELLS = {
    "react": '<div id="root"></div><script src="/static/js/main.4f2a9b1c.js"></script>',
    "vue": "<div id=app></div><script type=module src=/assets/index-DkQ2x1aB.js></script>",
    "angular": "<app-root></app-root><script src=runtime.1f0c2d3e4b5a6978.js></script>",
    "next": '<div id="__next"><div class="spinner">Loading…</div></div>',
    "asks": "<noscript>You need to enable JavaScript to run this app.</noscript><div></div>",
    "asks in russian": "<noscript>Включите JavaScript в браузере</noscript><p>Загрузка</p>",
    "bundle": '<div class="wrap"></div><script src="/js/chunk-vendors.8e1f22aa.js"></script>',
}
TEXT = "<p>" + "The keeper lit the lamp every evening. " * 10 + "</p>"
PAGES = {
    "a page with a script": f'{TEXT}<script src="/js/main.min.js"></script>',
    # Next.js and others may send the whole page in the container that they fill
    "a container with the page": f'<div id="__next">{TEXT}</div><script src="/_next/static/a.js">',
    "a page that asks for more": f"{TEXT}<noscript>Enable JavaScript to comment</noscript>",
    "a short page": '<h1>Hello</h1><a href="/about">about</a><script src="/js/main.js"></script>',
    "a counter": '<h1>Soon</h1><noscript><img src="//count.example/1.gif"></noscript>',
    "frames": '<frameset><frame src="/menu.html"></frameset><noframes>no frames</noframes>',
}


@pytest.mark.parametrize("name", sorted(SHELLS))
def test_fr_det_13_a_site_built_by_javascript_needs_a_browser(name: str) -> None:
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return html(f"<html><head><title>App</title></head><body>{SHELLS[name]}</body></html>")

    result = run_detect("https://example.org/news/one", handler)
    check_schema(result)
    assert [c["resource_type"] for c in result["candidates"]] == ["web.page", "website"]
    for found, best in zip(
        result["candidates"], ("web.page.browser", "web.site.browser"), strict=True
    ):
        assert found["attributes"] == {"rendering": "javascript"}
        assert found["evidence"][1].startswith("almost no text without JavaScript: ")
        first = found["strategies"][0]
        assert first["strategy_id"] == best and first["recommended"]
        http = next(s for s in found["strategies"] if s["strategy_id"] == "web.site.http")
        assert "almost without text" in http["warnings"][0]


@pytest.mark.parametrize("name", sorted(PAGES))
def test_fr_det_13_a_page_with_its_text_needs_no_browser(name: str) -> None:
    body = f"<html><head><title>Lamp</title></head><body>{PAGES[name]}</body></html>"
    [found] = run_detect("https://example.org/", lambda r: html(body))["candidates"]
    assert found["attributes"] == {} and found["evidence"] == ["HTML page"]
    assert found["strategies"][0]["strategy_id"] == "web.site.http"


def test_fr_det_13_the_check_asks_for_no_page_of_its_own() -> None:
    def count(body: str) -> list[str]:
        asked: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            asked.append(str(request.url))
            return html(body)

        run_detect("https://example.org/", handler)
        return asked

    assert count(SHELLS["react"]) == count(PAGES["a short page"])


TITLE_RU = 'ФЭБ: Фундаментальная электронная библиотека "Русская литература"'


@pytest.mark.parametrize(
    ("content_type", "head"),
    [
        # charset only in <meta http-equiv>, after the title, as on many old sites
        (
            "text/html",
            f"<TITLE>{TITLE_RU}</TITLE>\n"
            '<META http-equiv="Content-Type" content="text/html; charset=windows-1251">',
        ),
        ("text/html", f'<meta charset="windows-1251"><title>{TITLE_RU}</title>'),
        ("text/html; charset=windows-1251", f"<title>{TITLE_RU}</title>"),
        ("text/html", f"<title>{TITLE_RU}</title>"),  # no declaration: a guess
    ],
    ids=["meta-http-equiv", "meta-charset", "header", "guess"],
)
def test_title_of_a_page_in_a_legacy_encoding(content_type: str, head: str) -> None:
    body = f"<html><head>{head}</head><body></body></html>".encode("cp1251")
    result = run_detect(
        "https://example.org/",
        lambda r: httpx.Response(200, content=body, headers={"content-type": content_type}),
    )
    assert [c["title"] for c in result["candidates"]] == [TITLE_RU]


def test_unreachable_and_not_found() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nodename nor servname provided", request=request)

    assert run_detect("https://nope.invalid/", down)["availability"] == "unreachable"
    missing = run_detect("https://example.org/gone", lambda r: httpx.Response(404, text="no"))
    assert missing["availability"] == "not_found"
    assert missing["candidates"] == []


def test_fr_det_08_tls_errors_and_status_codes() -> None:
    def bad_certificate(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", request=request
        )

    assert run_detect("https://self-signed.example/", bad_certificate)["availability"] == (
        "tls_error"
    )
    for status, expected in ((503, "unreachable"), (500, "unreachable"), (429, "blocked")):
        result = run_detect("https://example.org/", lambda r, s=status: httpx.Response(s))
        assert result["availability"] == expected, status


def test_fr_det_08_text_output_explains_and_suggests_a_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake(values: list[str], **_: object) -> list[dict[str, object]]:
        return [
            {
                "input": values[0],
                "normalized_url": values[0],
                "final_url": None,
                "availability": "tls_error",
                "candidates": [],
            }
        ]

    monkeypatch.setattr(cli, "detect_many_sync", fake)
    result = CliRunner().invoke(cli.app, ["detect", "https://self-signed.example/"])
    assert "the TLS connection failed" in result.stdout
    assert "try again through a proxy" in result.stdout


def test_probe_budget_is_respected() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return html(WP_HTML, link='<https://example.org/wp-json/>; rel="https://api.w.org/"')

    run_detect("https://example.org/", handler)
    assert len(calls) <= 20
    assert json.dumps(calls)  # requests are plain URLs
