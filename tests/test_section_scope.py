"""One section of a site (FR-CRW-22): ``--scope section`` of ``maruvan project new`` drafts a
project that saves the page at the address and the pages under it, and nothing beside them."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core.detect import detect_sync
from maruvan_core.drafts import MAX_TITLE, choose, section_options, shorten
from maruvan_core.errors import UsageError
from maruvan_core.http import HttpSession
from maruvan_core.project import parse_project_text

LONG = "GitHost - owner/project: " + "a long description of what the project does " * 12

PAGES = {
    "/": "<title>GitHost</title><a href='/owner/project'>project</a><a href='/about'>about</a>",
    "/about": "<title>About</title>",
    "/owner/project": f"<title>{LONG}</title>"
    "<link rel='stylesheet' href='/assets/site.css'>"
    "<a href='/'>home</a><a href='/owner'>owner</a><a href='/about'>about</a>"
    "<a href='/owner/project/issues'>issues</a><a href='/owner/project?tab=readme'>readme</a>"
    "<a href='/owner/project-two'>two</a><a href='/owner/other/issues'>other</a>"
    "<a href='/login?return_to=/owner/project'>sign in</a>",
    "/owner/project?tab=readme": "<title>Readme</title>",
    "/owner/project/issues": "<title>Issues</title><a href='/owner/project/issues/1'>1</a>"
    "<a href='/owner/project-two/issues'>two</a>",
    "/owner/project/issues/1": "<title>Issue 1</title><a href='/owner/project'>up</a>",
    "/owner": "<title>Owner</title>",
    "/owner/project-two": "<title>Two</title>",
    "/owner/project-two/issues": "<title>Issues of two</title>",
    "/owner/other/issues": "<title>Issues of another</title>",
    "/login?return_to=/owner/project": "<title>Sign in</title>",
    "/news/": "<title>News</title><a href='/news/1.html'>1</a><a href='/about'>about</a>",
    "/news/index.html": "<title>News</title><a href='1.html'>1</a><a href='/about'>about</a>",
    "/news/1.html": "<title>First</title><a href='/news/'>news</a>",
    "/темы/наука": "<title>Наука</title><a href='/темы/наука/физика'>физика</a>"
    "<a href='/темы/наука-и-жизнь'>журнал</a>",
    "/темы/наука/физика": "<title>Физика</title>",
    "/темы/наука-и-жизнь": "<title>Журнал</title>",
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
                path = unquote(self.path)
                site.asked.append(path)
                kind, text = "text/html; charset=utf-8", PAGES.get(path)
                if path == "/assets/site.css":
                    kind, text = "text/css", "body { color: black }"
                elif path == "/report.pdf":
                    kind, text = "application/pdf", "%PDF-1.4 report"
                elif path == "/news":  # a folder without its slash
                    self.send_response(301)
                    self.send_header("Location", "/news/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = (text or "").encode()
                self.send_response(200 if data else 404)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command == "GET":
                    self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server.server_port}"
        self.url = f"http://{self.host}"
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()


@pytest.fixture
def site() -> Iterator[Site]:
    running = Site()
    yield running
    running.server.shutdown()
    running.server.server_close()


RECOMMENDED = ("--policy", "recommended")


def cli(*args: str) -> tuple[int, Any]:
    result = CliRunner().invoke(app, [*args, "--json"])
    return result.exit_code, json.loads(result.stdout)


def saved(site: Site, project: Path, storage: Path) -> set[str]:
    """What a run of the project asked the site for, without the files that every crawl reads."""
    text = project.read_text(encoding="utf-8")
    project.write_text(text + "network:\n  per_host_rps: 50\n", encoding="utf-8")
    site.asked.clear()
    code, result = cli("run", str(project), "--storage", str(storage))
    assert code == 0, result
    return set(site.asked) - {"/robots.txt", "/sitemap.xml"}


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        (
            "/owner/project",
            {
                "/owner/project",
                "/owner/project?tab=readme",
                "/owner/project/issues",
                "/owner/project/issues/1",
                "/assets/site.css",
            },
        ),
        ("/news/", {"/news/", "/news/1.html"}),
        ("/news", {"/news/", "/news/1.html"}),
        ("/news/index.html", {"/news/index.html", "/news/", "/news/1.html"}),
        ("/темы/наука", {"/темы/наука", "/темы/наука/физика"}),
    ],
)
def test_fr_crw_22_only_the_section_is_saved(
    tmp_path: Path, site: Site, address: str, expected: set[str]
) -> None:
    project = tmp_path / "project.yaml"
    code, made = cli(
        *("project", "new", site.url + address, "--scope", "section", "--name", "part"),
        *("-o", str(project), *RECOMMENDED),
    )
    assert code == 0, made
    assert made["strategy"] == "web.site.http" and made["problems"] == []
    assert saved(site, project, tmp_path / "storage") == expected


def test_fr_crw_22_the_draft_says_what_is_kept(tmp_path: Path, site: Site) -> None:
    address = f"{site.url}/owner/project"
    # HTTP or a browser: the user chooses (FR-STR-03)
    code, answer = cli("project", "new", address, "--scope", "section")
    assert code == 2 and "web.site.http (recommended), web.site.browser" in answer["error"]
    code, made = cli("project", "new", address, "--scope", "section", *RECOMMENDED)
    assert code == 0, made
    data = parse_project_text(made["text"]).data
    assert data["target"] == {"url": address, "type": "website", "scope": "site"}
    assert data["strategy"] == {
        "id": "web.site.http",
        "options": {
            "scope": "prefix",
            "include": [f"^https?://{re.escape(site.host)}/owner/project([/?]|$)"],
        },
    }
    # what the user sets goes over it
    code, made = cli(
        *("project", "new", address, "--scope", "section", "--set", "max_pages=20"),
        *("--set", "include=[/issues]", *RECOMMENDED),
    )
    options = parse_project_text(made["text"]).data["strategy"]["options"]
    assert code == 0 and options == {"scope": "prefix", "include": ["/issues"], "max_pages": 20}


@pytest.mark.parametrize(
    ("url", "inside", "outside"),
    [
        (
            "https://example.org/a.b/my-project",
            ["https://example.org/a.b/my-project/x", "http://example.org/a.b/my-project?x=1"],
            [
                "https://example.org/a.b/my-project-2",
                "https://example.org/aXb/my-project",
                "https://example.org/?to=https://example.org/a.b/my-project",
            ],
        ),
        ("https://example.org/v1.2", ["https://example.org/v1.2/"], ["https://example.org/v1.20"]),
        ("https://example.org/c++", ["https://example.org/c++/x"], ["https://example.org/cc"]),
    ],
)
def test_fr_crw_22_the_filter_is_exact(url: str, inside: list[str], outside: list[str]) -> None:
    options = section_options(url)
    [pattern] = options["include"]
    assert options["scope"] == "prefix" and "\\-" not in pattern
    assert all(re.search(pattern, one) for one in [url, *inside])
    assert not any(re.search(pattern, one) for one in outside)


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("https://example.org/", "save the whole site with --scope site"),
        ("https://example.org/?cat=5", "save the whole site with --scope site"),
        ("https://example.org/about.html", "at the top of the site"),
        ("https://example.org/forum/viewforum.php?f=3", "names its section in the query"),
    ],
)
def test_fr_crw_22_an_address_without_a_section_is_refused(url: str, message: str) -> None:
    with pytest.raises(UsageError, match=re.escape(message)):
        section_options(url)


def test_fr_crw_22_only_a_website_has_sections(tmp_path: Path, site: Site) -> None:
    code, answer = cli("project", "new", f"{site.url}/", "--scope", "section")
    assert code == 2 and "--scope site" in answer["error"]
    code, answer = cli("project", "new", f"{site.url}/report.pdf", "--scope", "section")
    assert code == 2 and "not a section of a website but a file" in answer["error"]
    code, answer = cli(
        *("project", "new", f"{site.url}/news/", "--scope", "section"),
        *("--strategy", "web.page.browser"),
    )
    assert code == 2
    assert "is saved by web.site.http or web.site.browser" in answer["error"]
    assert "not web.page.browser" in answer["error"]
    code, answer = cli("project", "new", f"{site.url}/gone", "--scope", "section")
    assert code == 2 and "nothing matching was detected" in answer["error"]


def test_fr_crw_22_a_section_of_a_platform_is_a_web_copy() -> None:
    page = (
        '<html><head><title>Blog</title><meta name="generator" content="WordPress 6.8"></head>'
        '<body><img src="/wp-content/a.png"></body></html>'
    )

    def blog(request: httpx.Request) -> httpx.Response:
        if request.url.path in ("/", "/category/science/"):
            return httpx.Response(200, text=page, headers={"content-type": "text/html"})
        return httpx.Response(404)

    session = HttpSession(user_agent="test", transport=httpx.MockTransport(blog), retries=0)
    found = detect_sync("https://blog.example.org/category/science/", http=session)
    for policy in ("recommended", "warc-only"):
        choice = choose(found, scope="section", policy=policy)  # type: ignore[arg-type]
        assert choice.strategy_id == "web.site.http" and choice.options == {"scope": "prefix"}
        assert choice.candidate["resource_type"] == "website"
        assert choice.candidate["canonical_url"] == "https://blog.example.org/category/science/"


# --- titles that are longer than a project takes ------------------------------------------


def test_fr_prj_06_a_long_title_of_a_page_is_cut(tmp_path: Path, site: Site) -> None:
    assert len(LONG) > MAX_TITLE
    address = f"{site.url}/owner/project"
    code, made = cli("project", "new", address, "--scope", "section", *RECOMMENDED)
    title = parse_project_text(made["text"]).data["title"]
    assert code == 0 and made["problems"] == []
    assert len(title) <= MAX_TITLE and title.endswith("…") and LONG.startswith(title[:-1])

    # the titles of bookmarks are those of the pages too
    links = tmp_path / "links.csv"
    links.write_text(f"url,title\n{address},{LONG}\n{site.url}/news/,\n", encoding="utf-8")
    code, report = cli(
        *("project", "new", "--from-file", str(links), "-o", str(tmp_path / "projects")),
        *("--scope", "section", *RECOMMENDED),
    )
    assert code == 0, report
    assert [(item["title"], item["url"]) for item in report["created"]] == [
        (title, address),
        ("News", f"{site.url}/news/"),
    ]

    # a title that the user wrote is not changed behind their back
    long = ("--title", "x" * 301)
    code, made = cli("project", "new", address, "--scope", "section", *long, *RECOMMENDED)
    assert code != 0 and "too long" in made["problems"][0]["message"]


def test_fr_prj_06_a_title_is_cut_at_a_word() -> None:
    assert shorten("short", 10) == "short" and shorten("exactly 10", 10) == "exactly 10"
    assert shorten("one two three", 10) == "one two…"
    assert shorten("one two, three", 10) == "one two…"
    assert shorten("字" * 20, 10) == "字" * 9 + "…"
