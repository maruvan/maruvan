"""Pages whose address is after the ``#``, such as ``/#/about`` (ADR-0056): from the link of the
user to the project, the capture and its replay. Nothing on the way may turn such a page into the
home page without a word, and no request may have the ``#`` in it."""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from jsonschema import Draft202012Validator
from ruamel.yaml import YAML
from typer.testing import CliRunner

import maruvan_schemas
from app_site import AppSite
from browser_fixture import browser_available, open_browser
from maruvan_cli.app import app
from maruvan_core.detect import detect_sync, normalize_url
from maruvan_core.drafts import choose
from maruvan_core.http import HttpSession
from maruvan_core.linklists import read_links
from maruvan_core.normalize import normalize_capture
from maruvan_core.project import parse_project_text, validate_project
from maruvan_core.registry import discover_normalizers, discover_strategies
from maruvan_core.routes import at_route, route_of
from maruvan_core.viewer import Viewer, page_thumbnails
from maruvan_core.warc import has_secret_param, mask_url
from maruvan_strategies import browser as browsers

needs_browser = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")

CLIENT = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Harbour</title></head>
<body><div id="root"></div><noscript>Please enable JavaScript</noscript><script>
const go = async () => {
  const route = location.hash.replace(/^#!?/, "") || "/";
  const answer = await fetch("/api/page?path=" + encodeURIComponent(route));
  const page = await answer.json();
  document.title = page.title;
  document.getElementById("root").textContent = page.text;
};
addEventListener("hashchange", go);
go();
</script></body></html>"""


@pytest.fixture
def site() -> Iterator[AppSite]:
    """One document for all pages; what each one shows comes from the API."""
    site = AppSite()
    site.show("/", "Ships in the harbour")
    site.show("/about", "Who keeps the lighthouses")
    site.show("/news", "The bridge is open")
    shown = site.answer

    def answer(target: str) -> Any:
        return site.answers["/"] if target == "/" else shown(target)

    site.put("/", CLIENT)
    site.answer = answer  # type: ignore[method-assign]
    with site.serve():
        yield site


def cli(*args: str) -> tuple[int, Any]:
    result = CliRunner().invoke(app, [*args, "--json"])
    return result.exit_code, json.loads(result.stdout)


def load(path: Path) -> dict[str, Any]:
    data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


# --- the rule -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "route"),
    [
        ("https://example.org/#/about", "/about"),
        ("https://example.org/a?b=1#!/news/5", "!/news/5"),
        ("https://example.org/#!news", "!news"),
        ("https://example.org/#/о нас", "/%D0%BE%20%D0%BD%D0%B0%D1%81"),
        ("https://example.org/#/%D0%BE", "/%D0%BE"),
        ("https://example.org/#top", ""),
        ("https://example.org/#/", ""),
        ("https://example.org/#!/", ""),
        ("https://example.org/", ""),
    ],
)
def test_what_is_an_address_after_the_hash(url: str, route: str) -> None:
    assert route_of(url) == route
    assert route_of(at_route("https://example.org/x#top", route)) == route


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://App.Example.org/?utm_source=x#/about", "https://app.example.org/#/about"),
        ("app.example.org#/about", "https://app.example.org/#/about"),
        ("https://app.example.org/a#!/news/5", "https://app.example.org/a#!/news/5"),
        ("https://app.example.org/#/о", "https://app.example.org/#/%D0%BE"),
        ("https://app.example.org/#team", "https://app.example.org/"),
        ("https://app.example.org/#/", "https://app.example.org/"),
        ("ftp://example.org/pub#/a", "ftp://example.org/pub"),
    ],
)
def test_fr_det_01_a_route_stays_and_an_anchor_does_not(link: str, expected: str) -> None:
    assert normalize_url(link) == expected
    assert normalize_url(expected) == expected


def test_fr_rec_02_a_secret_in_a_route_is_masked() -> None:
    url = "https://app.example.org/?a=1#/reset?token=SECRET&step=2"
    assert mask_url(url) == "https://app.example.org/?a=1#/reset?token=<masked>&step=2"
    assert has_secret_param(url)
    both = "https://app.example.org/?key=SECRET#!/reset?token=SECRET"
    assert mask_url(both) == "https://app.example.org/?key=<masked>#!/reset?token=<masked>"
    for plain in ("https://app.example.org/#/about?step=2", "https://app.example.org/#a?token=b"):
        assert mask_url(plain) == plain and not has_secret_param(plain)


# --- detection ------------------------------------------------------------------------------------


def detected(
    url: str, answer: Callable[[httpx.Request], httpx.Response] | None = None
) -> tuple[dict[str, Any], list[str]]:
    """The detection and the addresses that it asked for."""
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.raw_path.decode())
        if answer is not None:
            return answer(request)
        return httpx.Response(200, text=CLIENT, headers={"content-type": "text/html"})

    session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
    result = detect_sync(url, http=session)
    Draft202012Validator(maruvan_schemas.load("detection")).validate(result)
    assert asked and not [path for path in asked if "#" in path or "%23" in path]
    return result, asked


def found(result: dict[str, Any]) -> list[tuple[str, str]]:
    return [(c["scope"], c["canonical_url"]) for c in result["candidates"]]


def test_fr_det_01_a_route_is_found_as_a_page_of_the_site() -> None:
    result, asked = detected("https://app.example.org/#/about")
    assert result["normalized_url"] == result["final_url"] == "https://app.example.org/#/about"
    assert found(result) == [
        ("page", "https://app.example.org/#/about"),
        ("site", "https://app.example.org/"),
    ]
    page = result["candidates"][0]
    assert page["attributes"] == {"rendering": "javascript"}  # FR-DET-13
    # the same requests as for the address without the route
    assert asked == detected("https://app.example.org/")[1]


@pytest.mark.parametrize("anchor", ["", "#team", "#/", "#!"])
def test_fr_det_01_an_anchor_names_no_page(anchor: str) -> None:
    result, _ = detected(f"https://app.example.org/{anchor}")
    assert result["normalized_url"] == "https://app.example.org/"
    assert found(result) == [("site", "https://app.example.org/")]


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("/app/", "https://app.example.org/app/#/about"),
        ("/app/#top", "https://app.example.org/app/"),
        ("/app/#/welcome", "https://app.example.org/app/#/welcome"),
    ],
)
def test_fr_det_18_a_redirect_keeps_the_route_as_in_a_browser(location: str, expected: str) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(302, headers={"location": location})
        return httpx.Response(200, text=CLIENT, headers={"content-type": "text/html"})

    result, _ = detected("https://app.example.org/#/about", answer)
    assert result["final_url"] == expected
    assert found(result)[0] == ("page", expected)
    assert choose(result, scope="page", policy="recommended").candidate["canonical_url"] == expected


# --- the project ----------------------------------------------------------------------------------


@pytest.mark.parametrize("scope", [("--scope", "page"), ()])
def test_fr_prj_06_the_draft_has_the_page_of_the_link(
    tmp_path: Path, site: AppSite, scope: tuple[str, ...]
) -> None:
    path = tmp_path / "about.yaml"
    link = f"{site.origin}/#/about"
    code, result = cli("project", "new", link, *scope, "--policy", "recommended", "-o", str(path))
    assert code == 0, result
    assert result["strategy"] == "web.page.browser" and result["problems"] == []
    project = load(path)
    assert project["target"] == {"url": link, "type": "web.page", "scope": "page"}
    assert link in project["description"]


def test_fr_prj_06_the_site_of_a_route_is_the_whole_site(tmp_path: Path, site: AppSite) -> None:
    path = tmp_path / "site.yaml"
    code, result = cli(
        *("project", "new", f"{site.origin}/#/about", "--scope", "site"),
        *("--policy", "recommended", "-o", str(path)),
    )
    assert code == 0, result
    assert load(path)["target"] == {"url": f"{site.origin}/", "type": "website", "scope": "site"}


def test_fr_crw_22_a_section_is_a_part_of_the_path() -> None:
    result, _ = detected("https://app.example.org/docs/#/about")
    choice = choose(result, scope="section", policy="recommended")
    assert choice.candidate["canonical_url"] == "https://app.example.org/docs/"
    assert choice.options == {"scope": "prefix"}


def test_fr_prj_09_two_routes_of_a_list_are_two_projects(tmp_path: Path, site: AppSite) -> None:
    source = tmp_path / "links.txt"
    routes = ["/#/about", "/#/news"]
    source.write_text(
        "\n".join(site.origin + p for p in [*routes, "/#/about", "/", "/#top"]), encoding="utf-8"
    )
    assert [link.line for link in read_links(source)] == [1, 2, 4]
    code, result = cli(
        *("project", "new", "--from-file", str(source), "-o", str(tmp_path / "all")),
        *("--scope", "page", "--policy", "recommended"),
    )
    assert code == 0, result
    urls = [load(Path(item["path"]))["target"]["url"] for item in result["created"]]
    assert urls == [site.origin + path for path in [*routes, "/"]]
    assert len({item["name"] for item in result["created"]}) == 3


# --- a crawl over HTTP cannot save it -------------------------------------------------------------


def draft(url: str, strategy: str, options: str = "", scope: str = "page") -> str:
    kind = "web.page" if scope == "page" else "website"
    return (
        'maruvan: "1.0"\nkind: project\nname: about\ntitle: About\ndescription: Test.\n'
        f'target:\n  url: "{url}"\n  type: {kind}\n  scope: {scope}\n'
        f"network:\n  per_host_rps: 1000\nstrategy:\n  id: {strategy}\n{options}"
    )


@pytest.mark.parametrize("installed", [True, False])
def test_fr_str_15_the_crawl_over_http_says_that_it_saves_another_page(
    monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    monkeypatch.setattr(browsers, "playwright_installed", lambda: installed)
    page = detected("https://app.example.org/#/about")[0]["candidates"][0]
    best, http = page["strategies"]
    # also without Playwright: a run that asks to install it is better than a wrong page
    assert (best["strategy_id"], best["recommended"]) == ("web.page.browser", True)
    assert http["strategy_id"] == "web.site.http" and http["rating"]["completeness"] == 0
    assert any("only a browser can open it" in text for text in http["warnings"])


@pytest.mark.parametrize(
    ("url", "strategy", "options", "warned"),
    [
        ("https://app.example.org/#/about", "web.site.http", "", True),
        ("https://app.example.org/#!news", "web.site.http", "", True),
        # an old site that gives such a page to an HTTP client too (FR-CRW-16)
        (
            "https://app.example.org/#!news",
            "web.site.http",
            "  options: {escaped_fragment: true}\n",
            False,
        ),
        ("https://app.example.org/#team", "web.site.http", "", False),
        ("https://app.example.org/#/about", "web.page.browser", "", False),
        ("https://app.example.org/#/about", "web.site.browser", "", False),
    ],
)
def test_fr_prj_05_a_project_that_would_save_another_page_is_warned(
    url: str, strategy: str, options: str, warned: bool
) -> None:
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    problems = validate_project(parse_project_text(draft(url, strategy, options)), strategies)
    assert [(p.path, p.severity, p.line) for p in problems] == (
        [("target.url", "warning", 7)] if warned else []
    )


def test_fr_str_05_a_crawl_over_http_is_warned_and_never_asks_for_the_route(
    tmp_path: Path, site: AppSite
) -> None:
    path = tmp_path / "about.yaml"
    path.write_text(draft(f"{site.origin}/#/about", "web.site.http"), encoding="utf-8")
    result = CliRunner().invoke(app, ["run", str(path), "--storage", str(tmp_path / "s")])
    assert result.exit_code == 0, result.output
    assert "only a browser can open the address after the #" in " ".join(result.stderr.split())
    assert site.requests["/"] == 1 and not [path for path in site.requests if "#" in path]


# --- the capture and its replay -------------------------------------------------------------------


def rows(path: Path) -> list[dict[str, Any]]:
    data = path.read_bytes()
    text = (gzip.decompress(data) if path.suffix == ".gz" else data).decode("utf-8")
    return [json.loads(line) for line in text.split("\n") if line]


@needs_browser
def test_ac_05_the_page_of_a_route_is_saved_and_opens_in_the_viewer(
    tmp_path: Path, site: AppSite
) -> None:
    from playwright.sync_api import sync_playwright

    project = tmp_path / "about.yaml"
    link = f"{site.origin}/#/about"
    code, drafted = cli(
        *("project", "new", link, "--scope", "page", "--policy", "recommended"),
        *("-o", str(project)),
    )
    assert code == 0, drafted
    site.requests.clear()
    code, result = cli("run", str(project), "--storage", str(tmp_path / "s"))
    assert code == 0, result
    assert not [path for path in site.requests if "#" in path]
    assert "/api/page?path=%2Fnews" not in site.requests
    capture = Path(result["capture"])

    [page] = rows(capture / "data/normalized/entities.jsonl.gz")
    assert (page["url"], page["title"]) == (link, "Page /about")
    assert "Who keeps the lighthouses" in page["text"]
    assert "requested_url" not in page["extra"]
    assert set(page_thumbnails(capture)) == {link}
    [listed] = rows(capture / "data/web/pages/pages.jsonl")[1:]
    assert listed["url"] == link
    check = normalize_capture(capture, discover_normalizers())
    assert (check.status, check.entities) == ("same", 1)

    asked = site.requests.total()
    with sync_playwright() as playwright, Viewer(capture) as viewer:
        browser = open_browser(playwright)
        # as the capture opens by itself, and at the address of the page
        for start in (viewer.url, f"{viewer.url}?page={quote(link, safe='')}"):
            window = browser.new_page()
            window.goto(start)
            for _ in range(200):
                texts = [f.inner_text("body") for f in window.frames if "/replay/w/" in f.url]
                if any("Who keeps the lighthouses" in text for text in texts):
                    break
                window.wait_for_timeout(50)
            else:
                raise AssertionError(f"not shown: {[f.url for f in window.frames]}")
            window.close()
        browser.close()
    assert site.requests.total() == asked


@needs_browser
@pytest.mark.parametrize("strategy", ["web.site.browser", "web.page.browser"])
def test_a_route_is_kept_through_a_redirect(tmp_path: Path, site: AppSite, strategy: str) -> None:
    """As in the window of a browser: the site sends ``/`` to ``/app/`` and knows no route."""
    site.move("/", "/app/")
    site.put("/app/", CLIENT)
    path = tmp_path / "about.yaml"
    path.write_text(draft(f"{site.origin}/#/about", strategy), encoding="utf-8")
    code, result = cli("run", str(path), "--storage", str(tmp_path / "s"))
    assert code == 0, result
    pages = rows(Path(result["capture"]) / "data/normalized/entities.jsonl.gz")
    assert [(p["url"], p["title"]) for p in pages if p["kind"] == "page"] == [
        (f"{site.origin}/app/#/about", "Page /about")
    ]
    assert site.requests["/"] == site.requests["/app/"] == 1  # one visit


@needs_browser
@pytest.mark.parametrize("cache", ["no-store", "max-age=600"])
def test_ac_05_routes_of_one_document_are_pages_of_their_own(
    tmp_path: Path, site: AppSite, cache: str
) -> None:
    site.put("/", CLIENT, Cache_Control=cache)
    path = tmp_path / "pages.yaml"
    options = f'  options:\n    urls: ["{site.origin}/#/news", "{site.origin}/#top"]\n'
    path.write_text(draft(f"{site.origin}/#/about", "web.page.browser", options), encoding="utf-8")
    code, result = cli("run", str(path), "--storage", str(tmp_path / "s"))
    assert code == 0, result
    capture = Path(result["capture"])
    pages = rows(capture / "data/normalized/entities.jsonl.gz")
    assert [(p["url"].removeprefix(site.origin), p["title"]) for p in pages] == [
        ("/#/about", "Page /about"),
        ("/#/news", "Page /news"),
        ("/", "Page /"),
    ]
    assert len({p["extra"]["screenshot"] for p in pages}) == 3
    if cache == "no-store":  # each page has the record of its own document
        assert len({p["raw_ref"]["locator"] for p in pages}) == 3
