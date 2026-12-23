"""The sources of a text, saved as one collection (FR-AGT-09): from a list of addresses to a
capture and a citation of each, with nothing but what is at the address."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core.detect import detect_sync
from maruvan_core.drafts import AmbiguousChoice, choose, draft_projects
from maruvan_core.errors import UsageError
from maruvan_core.http import HttpSession
from maruvan_core.linklists import Link
from maruvan_core.registry import discover_strategies
from maruvan_strategies import browser as browsers

PAGES = {
    "/": "<title>Statistics office</title><a href='/tables.html'>tables</a>",
    "/tables.html": "<title>Tables</title>",
    "/news/reform.html": "<title>The reform</title><a href='/news/other.html'>other</a>",
    "/news/other.html": "<title>Other news</title>",
}


class Site:
    def __init__(self) -> None:
        self.asked: list[str] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_HEAD(self) -> None:
                self.do_GET()

            def do_GET(self) -> None:
                site.asked.append(self.path)
                pdf = self.path == "/report.pdf"
                data = b"%PDF-1.4 report" if pdf else PAGES.get(self.path, "").encode()
                self.send_response(200 if data else 404)
                self.send_header("Content-Type", "application/pdf" if pdf else "text/html")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command == "GET":
                    self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()


@pytest.fixture
def site() -> Iterator[Site]:
    running = Site()
    yield running
    running.server.shutdown()
    running.server.server_close()


@pytest.fixture
def without_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """The HTTP crawl is recommended for a page when Playwright is not installed."""
    monkeypatch.setattr(browsers, "playwright_installed", lambda: False)


def cli(*args: str) -> tuple[int, Any]:
    result = CliRunner().invoke(app, [*args, "--json"])
    return result.exit_code, json.loads(result.stdout)


@pytest.mark.usefixtures("without_browser")
def test_fr_agt_09_from_a_list_to_the_citations(tmp_path: Path, site: Site) -> None:
    sources = tmp_path / "sources.csv"
    sources.write_text(
        "url,title\n"
        f"{site.url}/news/reform.html#part-2,The reform explained\n"
        f"{site.url}/,\n"
        f"{site.url}/report.pdf,Yearly report\n"
        f"{site.url}/gone.html,A page that is gone\n",
        encoding="utf-8",
    )
    projects, storage = str(tmp_path / "projects"), str(tmp_path / "storage")
    new = ["project", "new", "--from-file", str(sources), "-o", projects, "--scope", "page"]
    new += ["--collection", "my-article"]

    # a page has several ways, a file has one: nobody chooses for the user
    code, report = cli(*new)
    assert [item["name"] for item in report["created"]] == ["yearly-report"]
    assert [item["input"] for item in report["ambiguous"]] == [
        f"{site.url}/news/reform.html#part-2",
        f"{site.url}/",
    ]
    assert code == 1  # a choice and a missing page

    code, report = cli(*new, "--policy", "recommended", "--force")
    assert code == 8 and report["ambiguous"] == []
    assert [(i["name"], i["title"], i["url"], i["scope"]) for i in report["created"]] == [
        ("the-reform-explained", "The reform explained", f"{site.url}/news/reform.html", "page"),
        ("statistics-office", "Statistics office", f"{site.url}/", "page"),
        ("yearly-report", "Yearly report", f"{site.url}/report.pdf", "file"),
    ]
    assert [(i["input"], i["exit_code"]) for i in report["failed"]] == [
        (f"{site.url}/gone.html", 8)
    ]
    # before the capture: the collection has nothing to cite, and says which projects wait
    assert cli("cite", "--collection", "my-article", "--storage", storage)[0] == 2

    site.asked.clear()
    code, runs = cli("run", projects, "--yes", "--storage", storage)
    assert code == 0, runs
    assert "/tables.html" not in site.asked and "/news/other.html" not in site.asked

    code, cited = cli("cite", "--collection", "my-article", "--storage", storage)
    assert code == 0 and cited["missing"] == []
    by_project = {item["project"]: item for item in cited["citations"]}
    assert set(by_project) == {item["name"] for item in report["created"]}
    for item in report["created"]:
        citation = by_project[item["name"]]
        assert citation["url"] == item["url"] and citation["status"] == "complete"
        assert (Path(citation["path"]) / "maruvan.json").is_file()
        assert citation["text"].startswith(f"{item['title']}. {item['url']}. Archived on ")
        assert f"sha256 {citation['manifest_sha256']}" in citation["text"]


@pytest.mark.usefixtures("without_browser")
def test_fr_agt_09_sources_without_a_capture_are_named(tmp_path: Path, site: Site) -> None:
    storage = str(tmp_path / "storage")
    for name in ("reform", "other"):
        path = tmp_path / f"{name}.yaml"
        url = f"{site.url}/news/{name}.html"
        code, made = cli(
            *("project", "new", url, "--scope", "page", "--policy", "recommended"),
            *("--name", name, "--collection", "news", "-o", str(path)),
        )
        assert code == 0, made
    assert cli("run", str(tmp_path / "reform.yaml"), "--storage", storage)[0] == 0
    queued = cli("run", str(tmp_path / "other.yaml"), "--storage", storage, "--queue")
    assert queued[0] == 0, queued

    code, cited = cli("cite", "--collection", "news", "--storage", storage)
    assert code == 3
    assert [item["project"] for item in cited["citations"]] == ["reform"]
    assert cited["missing"] == [{"project": "other", "url": f"{site.url}/news/other.html"}]
    text = CliRunner().invoke(app, ["cite", "--collection", "news", "--storage", storage])
    assert text.exit_code == 3 and len(text.stdout.splitlines()) == 1
    assert "no finished capture yet: other" in text.stderr
    # a capture that is named is looked for in the collection, as before
    code, one = cli("cite", "reform", "--collection", "news", "--storage", storage)
    assert code == 0 and one["citations"] == cited["citations"] and one["missing"] == []


def test_fr_cli_10_cite_wants_a_capture_or_a_collection(tmp_path: Path) -> None:
    code, answer = cli("cite", "--storage", str(tmp_path))
    assert code == 2 and "--collection" in answer["error"]
    code, answer = cli("cite", "--collection", "nothing", "--storage", str(tmp_path))
    assert code == 2 and "no projects in the collection 'nothing'" in answer["error"]


# --- what is at an address -----------------------------------------------------------------

CHANNEL = """<html><head><meta property="og:title" content="Example channel"></head>
<body><div class="tgme_page_extra">12 345 subscribers</div></body></html>"""
WORDPRESS = """<html><head><title>Blog</title><meta name="generator" content="WordPress 6.8">
</head><body><img src="/wp-content/a.png"></body></html>"""


def detected(url: str, answer: Callable[[httpx.Request], httpx.Response]) -> dict[str, Any]:
    session = HttpSession(user_agent="test", transport=httpx.MockTransport(answer), retries=0)
    return detect_sync(url, http=session)


def html(text: str) -> httpx.Response:
    return httpx.Response(200, text=text, headers={"content-type": "text/html; charset=utf-8"})


@pytest.mark.usefixtures("without_browser")
def test_fr_agt_09_a_post_is_not_its_channel(tmp_path: Path) -> None:
    preview = '<div class="tgme_widget_message" data-post="example/121"></div>'

    def telegram(request: httpx.Request) -> httpx.Response:
        return html(preview if request.url.path.startswith("/s/") else CHANNEL)

    post = detected("https://t.me/example/42", telegram)
    choice = choose(post, scope="page", policy="recommended")
    assert choice.candidate["resource_type"] == "web.page"
    assert choice.candidate["canonical_url"] == "https://t.me/example/42"
    assert choice.strategy_id == "web.site.http"

    channel = detected("https://t.me/example", telegram)
    with pytest.raises(UsageError, match="not one page but a whole channel"):
        choose(channel, scope="page", policy="recommended")
    # in a list it is told about, and nothing is written for it
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    batch = draft_projects(
        [Link("https://t.me/example", 1)],
        [channel],
        tmp_path,
        strategies,
        policy="recommended",
        scope="page",
    )
    assert batch.created == [] and batch.failed[0]["exit_code"] == 2
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("without_browser")
def test_fr_agt_09_the_home_page_of_a_platform_is_a_page() -> None:
    def blog(request: httpx.Request) -> httpx.Response:
        return html(WORDPRESS) if request.url.path == "/" else httpx.Response(404)

    home = detected("https://blog.example.org/", blog)
    assert [c["scope"] for c in home["candidates"]] == ["site"]
    choice = choose(home, scope="page", policy="recommended")
    assert choice.candidate["resource_type"] == "web.page"
    assert choice.candidate["scope"] == "page" and choice.candidate["title"] == "Blog"
    # what the user did not decide stays a question, and the whole site stays the default
    with pytest.raises(AmbiguousChoice):
        choose(home, scope="page")
    assert choose(home, policy="warc-only").candidate["scope"] == "site"


@pytest.mark.usefixtures("without_browser")
def test_fr_agt_09_a_page_is_the_one_that_opened() -> None:
    def moved(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.org":
            return httpx.Response(301, headers={"location": "https://www.example.org/"})
        return html("<title>Example</title>") if request.url.path == "/" else httpx.Response(404)

    choice = choose(detected("https://example.org/", moved), scope="page", policy="recommended")
    assert choice.candidate["canonical_url"] == "https://www.example.org/"
