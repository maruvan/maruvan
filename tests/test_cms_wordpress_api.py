"""Strategy ``cms.wordpress.api``: wparc through the tool adapter (catalog 1.3, AC-06).

The site is a local fake WordPress and wparc a fake script (``wordpress_fixture``): no
test reaches a real site or needs the real tool.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import bagit
import httpx
import pytest
import trustme
from jsonschema import Draft202012Validator

import maruvan_schemas
import wordpress_fixture as wp
from blog_fixture import Blog
from keyring_fixture import FileKeyring
from maruvan_core.context import JobContext
from maruvan_core.credentials import Credentials, CredentialStore
from maruvan_core.detect import detect_sync
from maruvan_core.errors import AccessDenied, UsageError
from maruvan_core.events import Emitter
from maruvan_core.http import HttpSession
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.tools import Tool, ToolMissing
from maruvan_core.verify import verify_capture
from maruvan_core.view import export_view
from maruvan_strategies.web_site_http import WebSiteHttp
from maruvan_strategies.wordpress import api
from maruvan_strategies.wordpress.api import CmsWordpressApi, CmsWordpressApiOptions, select_media
from maruvan_strategies.wordpress.content import MediaIndex, media_path, plain, render
from maruvan_strategies.wordpress.wparc import (
    MAX_UNCOUNTED_PAGES,
    WPARC,
    RouteLog,
    Site,
    Wparc,
    find_endless,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake wparc is a script")

ATTRIBUTE = re.compile(r'(?:href|src)="([^"]*)"')
RAW = "data/raw/wparc/blog.example.test/data"


@pytest.fixture(autouse=True)
def _reset_site(monkeypatch: pytest.MonkeyPatch) -> None:
    """The site as it is at first; what a test changes is undone for the tests of other files."""
    monkeypatch.setattr(wp.Handler, "rest_api", True)
    monkeypatch.setattr(wp.Handler, "users_need_login", True)
    monkeypatch.setattr(wp.Handler, "languages", None)
    monkeypatch.setattr(wp.Handler, "requests", [])


@pytest.fixture
def origin() -> Iterator[str]:
    with wp.serve() as url:
        yield url


@pytest.fixture
def wparc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str) -> Path:
    """The fake wparc 1.0.8 in the managed tools folder; returns its calls log."""
    tools = tmp_path / "tools"
    wp.install_wparc(tools)
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tools))
    monkeypatch.setenv("MARUVAN_CREDENTIALS_DIR", str(tmp_path / "credentials"))
    monkeypatch.setenv("FAKE_WPARC_HOSTS", json.dumps({wp.HOST: origin}))
    monkeypatch.delenv("FAKE_WPARC_VERSION", raising=False)
    log = tmp_path / "wparc-calls.jsonl"
    monkeypatch.setenv("FAKE_WPARC_CALLS", str(log))
    return log


@pytest.fixture
def local_http(monkeypatch: pytest.MonkeyPatch, origin: str) -> None:
    """The requests of Maruvan itself reach the fake site too, as those of the fake wparc."""
    fetch = HttpSession.fetch

    async def local(self: HttpSession, url: str, **kwargs: Any) -> Any:
        return await fetch(self, url.replace(wp.PUBLIC, origin), **kwargs)

    monkeypatch.setattr(HttpSession, "fetch", local)


def project(
    directory: Path,
    *,
    url: str = f"{wp.PUBLIC}/",
    options: str = "",
    credentials: str = "",
    name: str = "blog",
) -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        f'maruvan: "1.0"\nkind: project\nname: {name}\ntitle: Городской блог\n'
        "description: Записи и медиа блога.\n"
        f"target:\n  url: {url}\n  type: website.wordpress\n  scope: site\n"
        + (f"credentials: [{credentials}]\n" if credentials else "")
        + "strategy:\n  id: cms.wordpress.api\n"
        + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def run(path: Path, storage: Path, events: Emitter | None = None, **kwargs: Any) -> RunResult:
    return run_project(
        RunRequest(
            path=path, storage_root=storage / "storage", events=events or Emitter(), **kwargs
        )
    )


def entities(capture: Path) -> list[dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        found = [json.loads(line) for line in fh]
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in found:
        validator.validate(entity)
    return found


def by_native(found: list[dict[str, Any]], kind: str) -> dict[str, dict[str, Any]]:
    return {e["native_id"]: e for e in found if e["kind"] == kind}


def manifest(capture: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    return data


# --- content: FR-ENT-04, FR-ENT-05 --------------------------------------------------------


def test_fr_ent_04_content_is_sanitized_and_media_are_local() -> None:
    media = MediaIndex()
    media.add(f"{wp.UPLOADS}/photo.png", "files/wp-content/uploads/2024/05/photo.png")
    media.add(f"{wp.UPLOADS}/photo-150x150.png", "files/wp-content/uploads/2024/05/photo.png")
    media.add(f"{wp.UPLOADS}/report.pdf", "files/wp-content/uploads/2024/05/report.pdf")
    result = render(wp.POST_10, base=f"{wp.PUBLIC}/2024/05/first/", media=media)
    out = result.html
    for bad in ("<script", "onclick", "style=", "javascript:", "<form", "<input", "<iframe"):
        assert bad not in out, bad
    assert '<img src="data/files/wp-content/uploads/2024/05/photo.png" alt="Площадь"' in out
    assert 'width="150"' in out and "srcset" not in out
    # a relative link to a saved file goes to the copy
    assert '<a href="data/files/wp-content/uploads/2024/05/report.pdf">Отчёт PDF</a>' in out
    # an image that was not saved is a link: showing the record makes no request
    assert out.count("<img") == 1
    assert 'href="https://tracker.example.org/pixel.gif"' in out and "[счётчик]" in out
    assert 'href="https://www.youtube.com/embed/xyz"' in out
    assert '<td colspan="2">ячейка</td>' in out
    assert '<a href="https://example.org/" rel="nofollow noopener noreferrer">ссылка</a>' in out
    assert "плохая" in out  # the text of a dropped link stays
    assert "Первая запись" in result.text and "alert" not in result.text
    assert plain("Первая &laquo;запись&raquo;") == "Первая «запись»"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"{wp.UPLOADS}/photo.png", "files/wp-content/uploads/2024/05/photo.png"),
        ("https://cdn.example.test/a%20b.jpg?ver=2", "files/a%20b.jpg"),
        (f"{wp.PUBLIC}/wp-content/../../../../escaped.txt", None),
        (f"{wp.PUBLIC}/wp-content/uploads/./x.png", None),
        (f"{wp.PUBLIC}/wp-content/uploads/", None),
        ("file:///etc/passwd", None),
        ("ftp://example.test/a.png", None),
        (r"https://example.test/a\..\b.png", None),
    ],
)
def test_media_path_keeps_files_inside_the_package(url: str, expected: str | None) -> None:
    assert media_path(url) == expected


def test_media_selection_skips_unsafe_and_unwanted(tmp_path: Path) -> None:
    media = tmp_path / "wp_v2_media.jsonl"
    media.write_text("".join(json.dumps(m) + "\n" for m in wp.MEDIA) + "not json\n")
    selection = select_media(media, [])
    assert [rel for _, rel in selection.items] == [
        "files/wp-content/uploads/2024/05/photo.png",
        "files/wp-content/uploads/2024/05/report.pdf",
        "files/wp-content/uploads/2024/05/lost.png",
    ]
    assert selection.skipped == {"unsafe_url": 1}
    only_pdf = select_media(media, ["application/pdf"])
    assert [url for url, _ in only_pdf.items] == [f"{wp.UPLOADS}/report.pdf"]
    assert only_pdf.skipped["media_types"] == 3


def test_route_log_tells_closed_routes_from_failures() -> None:
    log = RouteLog()
    ctx = JobContext("prj", "cap", HttpSession(user_agent="t"), Emitter())
    prefix = "2026-12-03 10:00:00,000 - root -"
    for line in (
        f"{prefix} INFO - Total routes 12",
        f"{prefix} INFO - Dump objects route /wp/v2/users",
        f"{prefix} ERROR - Failed to fetch page 1 after 5 retries: 401 Client Error: "
        f"Unauthorized for url: {wp.PUBLIC}/wp-json/wp/v2/users?page=1&per_page=100",
        f"{prefix} INFO - Dump objects route /wp/v2/posts",
        f"{prefix} ERROR - Failed to fetch page 3 after 5 retries: 500 Server Error: "
        f"Internal Server Error for url: {wp.PUBLIC}/wp-json/wp/v2/posts?page=3",
        f"{prefix} ERROR - Error processing route /myplugin/v1/x: boom",
        "✓ File download complete: 2 downloaded, 1 failed, 0 skipped",
    ):
        log.feed(ctx, line)
    assert log.total == 12
    assert log.closed == {"/wp/v2/users": 401}
    assert set(log.failed) == {"/wp/v2/posts", "/myplugin/v1/x"}
    assert log.downloads == {"downloaded": 2, "failed": 1, "skipped": 0}


def test_fr_str_17_route_log_shows_the_pages_of_a_long_route() -> None:
    """The count of routes stands still while wparc reads a long one: the page moves."""
    events: list[dict[str, Any]] = []
    log = RouteLog()
    ctx = JobContext("prj", "cap", HttpSession(user_agent="t"), Emitter(events.append))
    prefix = "2026-12-25 10:00:00,000 - root - INFO -"
    for line in (
        "Total routes 140",
        "Dump objects route /pll/v1/languages",
        *(f"Processing page {n} of /pll/v1/languages" for n in range(1, 5)),
        "Processing page 1 of 2 for /wp/v2/posts",  # wparc 1.0.9: no "Dump objects route"
        "Processing page 2 of 2 for /wp/v2/posts",
    ):
        log.feed(ctx, f"{prefix} {line}")
    shown = [(e["done"], e["total"], e["current"]) for e in events if e["event"] == "progress"]
    assert shown[0] == (1, 140, "/pll/v1/languages")
    assert shown[4] == (1, 140, "/pll/v1/languages?page=4")
    assert shown[-1] == (2, 140, "/wp/v2/posts?page=2")
    assert log.started == ["/pll/v1/languages", "/wp/v2/posts"]
    # only a route that does not count its pages may never end, and it is checked once
    assert (log.uncounted.qsize(), log.uncounted.get_nowait()) == (1, ("/pll/v1/languages", 3))


def test_fr_str_11_route_log_finds_routes_that_were_cut_short() -> None:
    """wparc leaves a route at an empty page and does not say so. With ``workers`` the pages of
    several routes are mixed in its log."""
    log = RouteLog()
    ctx = JobContext("prj", "cap", HttpSession(user_agent="t"), Emitter())
    error = "ERROR - Failed to fetch page 2 after 5 retries:"
    for line in (
        "INFO - Processing page 1 of 4 for /wp/v2/media",
        "INFO - Processing page 1 of 2 for /wp/v2/comments",
        "INFO - Processing page 1 of 3 for /wp/v2/posts",
        "INFO - Processing page 2 of 4 for /wp/v2/media",
        "INFO - Processing page 1 of 3 for /wp/v2/users",
        "INFO - Processing page 1 of 2 for /myplugin/v1/items",  # the first page is empty
        "INFO - Processing page 1 of /pll/v1/languages",
        "INFO - Processing page 2 of 2 for /wp/v2/comments",  # empty or not: nothing is after it
        f"{error} 500 Server Error: x for url: {wp.PUBLIC}/wp-json/wp/v2/posts?page=2",
        f"{error} 403 Client Error: x for url: {wp.PUBLIC}/wp-json/wp/v2/users?page=2",
    ):
        log.feed(ctx, f"2026-12-26 10:00:00,000 - root - {line}")
    assert log.cut_short == {"/wp/v2/media": (2, 4), "/myplugin/v1/items": (1, 2)}
    # these have an error of their own; a route that gave a page is not closed
    assert set(log.failed) == {"/wp/v2/posts", "/wp/v2/users"} and log.closed == {}


# --- a capture: FR-STR-11, FR-ENT-01…06, AC-06 --------------------------------------------


def test_fr_str_11_capture_through_wparc(tmp_path: Path, wparc: Path) -> None:
    result = run(project(tmp_path), tmp_path)
    # lost.png answers 404: the capture is partial and says why
    assert result.exit_code == 3, result.message
    assert result.message and "1 of 3 media files were not saved" in result.message
    capture = result.capture_dir
    assert capture is not None
    bagit.Bag(str(capture)).validate()

    # native output of wparc, kept as it is (FR-STR-11)
    raw = capture / RAW
    assert {p.name for p in raw.iterdir()} == {
        "wp-json.json",
        "wp_v2_posts.jsonl",
        "wp_v2_pages.jsonl",
        "wp_v2_media.jsonl",
        "wp_v2_comments.jsonl",
        "wp_v2_categories.jsonl",
        "wp_v2_tags.jsonl",
        "wp_v2_types.json",
        "myplugin_v1_items.jsonl",
    }  # no users: the route answers 401 without a login
    assert (capture / "data/logs/wparc.log").is_file()
    files = capture / "data/files/wp-content/uploads/2024/05"
    assert (files / "photo.png").read_bytes() == wp.PNG
    assert (files / "report.pdf").read_bytes() == wp.PDF
    assert not list(tmp_path.rglob("escaped.txt"))  # the hostile URL was never given to wparc
    assert not list(capture.rglob(".wparc_checkpoint.json"))

    # wparc 1.0.8 gets only the options it has; NETRC never points to a ~/.netrc
    seen = wp.calls(wparc)
    assert [c["argv"][0] for c in seen] == ["ping", "dump", "getfiles"]
    assert seen[0]["argv"] == ["ping", wp.HOST, "--timeout", "360"]
    assert seen[1]["argv"] == [
        *("dump", wp.HOST, "--timeout", "360", "--page-size", "100", "--retry-count", "5"),
    ]
    assert seen[2]["argv"] == ["getfiles", wp.HOST]
    assert all(c["netrc"] == os.devnull for c in seen)
    assert seen[2]["cwd"].endswith(os.path.join(".tmp", "wparc-files"))
    assert all(auth is None for _, auth in wp.Handler.requests)

    info = manifest(capture)
    assert info["status"] == "partial"
    assert {"name": "wparc", "version": "1.0.8"} in info["software"]
    assert info["environment"]["robots_policy"] == "n/a"
    assert "Nexus 5" in info["environment"]["user_agent"]  # what wparc sent, not Maruvan's
    coverage = info["coverage"]
    assert coverage["complete"] is False
    reasons = {item["reason"]: item for item in coverage["skipped"]}
    assert reasons["not_public"]["routes"] == ["/wp/v2/users"]
    assert reasons["media_not_saved"]["count"] == 1
    assert reasons["unsafe_url"]["count"] == 1
    assert info["stats"]["entities"] == {
        "taxonomy": 3,
        "media": 4,
        "page": 2,
        "post": 3,
        "comment": 2,
    }
    roles = {a["path"]: a["role"] for a in info["artifacts"]}
    assert roles["data/files/wp-content/uploads/2024/05/photo.png"] == "file"
    assert roles[f"{RAW}/wp_v2_posts.jsonl"] == "raw"

    found = entities(capture)
    posts = by_native(found, "post")
    first = posts["10"]
    assert first["title"] == "Первая «запись»"
    assert first["url"] == f"{wp.PUBLIC}/2024/05/first/"
    assert first["created_at"] == "2024-05-01T10:00:00Z"
    assert first["edited_at"] == "2024-05-03T10:00:00Z"
    assert first["raw_ref"] == {
        "capture_id": info["capture_id"],
        "artifact": f"{RAW}/wp_v2_posts.jsonl",
        "locator": "line:1",
    }
    html = first["content_html"]
    assert "<script" not in html and "onclick" not in html
    assert 'src="data/files/wp-content/uploads/2024/05/photo.png"' in html
    assert 'href="data/files/wp-content/uploads/2024/05/report.pdf"' in html
    assert first["author"] == {"native_id": "1", "name": None, "entity_id": None}
    media = by_native(found, "media")
    assert first["attachments"] == [{"entity_id": media["20"]["id"], "role": "featured_media"}]
    assert first["extra"]["categories"] == [3, 4] and "_links" not in first["extra"]
    assert posts["12"]["content_html"] is None and posts["12"]["extra"]["protected"] is True

    photo = media["20"]
    assert photo["file"]["path"] == "data/files/wp-content/uploads/2024/05/photo.png"
    assert photo["file"]["mime"] == "image/png" and photo["file"]["size"] == len(wp.PNG)
    assert photo["parent_id"] == first["id"] and photo["text"] == "Площадь\nПлощадь утром"
    assert media["22"]["file"] is None and media["23"]["file"] is None
    assert media["21"]["parent_id"] == by_native(found, "page")["30"]["id"]

    pages = by_native(found, "page")
    assert pages["31"]["parent_id"] == pages["30"]["id"]
    comments = by_native(found, "comment")
    assert comments["40"]["parent_id"] == first["id"]
    assert comments["40"]["author"] == {"native_id": None, "name": "Иван", "entity_id": None}
    assert "author_email" not in comments["40"]["extra"]  # editors' fields never copied
    assert "author_ip" not in comments["40"]["extra"]
    assert "<script" not in comments["40"]["content_html"]
    assert comments["41"]["reply_to_id"] == comments["40"]["id"]
    terms = by_native(found, "taxonomy")
    assert set(terms) == {"category:3", "category:4", "post_tag:7"}
    assert terms["category:4"]["parent_id"] == terms["category:3"]["id"]
    assert terms["category:3"]["metrics"] == {"count": 2}


def test_fr_exp_05_posts_render_in_the_html_view(tmp_path: Path, wparc: Path) -> None:
    result = run(project(tmp_path), tmp_path)
    assert result.capture_dir is not None
    view = tmp_path / "view"
    export_view(result.capture_dir, view)
    pages = {p.name: p.read_text(encoding="utf-8") for p in view.glob("*.html")}
    posts = pages["posts-1.html"]
    assert "Первая «запись»" in posts and "Вторая" in posts
    assert 'src="data/files/wp-content/uploads/2024/05/photo.png"' in posts
    assert (view / "data/files/wp-content/uploads/2024/05/photo.png").read_bytes() == wp.PNG
    assert "Спасибо!" in pages["comments-1.html"]
    assert "О блоге" in pages["pages-1.html"]
    for name, text in pages.items():
        assert "<script" not in text.lower(), name
        for value in ATTRIBUTE.findall(text):
            if value.startswith(("http://", "https://", "mailto:")):
                assert f'src="{value}"' not in text, (name, value)  # nothing loads remotely
                continue
            target = unquote(value.split("#", 1)[0])
            if target:
                assert (view / target).is_file(), (name, value)


def test_media_types_option_and_a_complete_capture(tmp_path: Path, wparc: Path) -> None:
    options = "    media_types: ['application/pdf', 'image/png']\n    page_size: 2\n"
    wp.Handler.users_need_login = False
    result = run(project(tmp_path, options=options), tmp_path)
    assert result.exit_code == 3  # lost.png is a PNG
    options = "    media_types: ['application/pdf']\n    page_size: 2\n"
    result = run(project(tmp_path, options=options, name="pdf"), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    found = entities(result.capture_dir)
    assert len(by_native(found, "post")) == 3  # three posts over two pages of the API
    account = by_native(found, "account")["1"]
    assert account["title"] == "Анна Редактор" and account["text"] == "Пишет о городе"
    assert "email" not in account["extra"] and account["extra"]["slug"] == "anna"
    assert by_native(found, "post")["10"]["author"]["entity_id"] == account["id"]
    files = result.capture_dir / "data/files/wp-content/uploads/2024/05"
    assert sorted(p.name for p in files.iterdir()) == ["report.pdf"]
    info = manifest(result.capture_dir)
    assert info["coverage"]["complete"] is True
    assert {"reason": "media_types", "count": 3} in info["coverage"]["skipped"]


def test_without_media(tmp_path: Path, wparc: Path) -> None:
    result = run(project(tmp_path, options="    download_media: false\n"), tmp_path)
    assert result.exit_code == 0, result.message
    assert [c["argv"][0] for c in wp.calls(wparc)] == ["ping", "dump"]
    assert result.capture_dir is not None and not (result.capture_dir / "data/files").exists()
    # a link to a file that was not saved stays a link to the site
    html = by_native(entities(result.capture_dir), "post")["10"]["content_html"]
    assert f'href="{wp.UPLOADS}/report.pdf"' in html


def test_fr_sto_05_a_media_file_with_a_line_separator_in_its_name(
    tmp_path: Path, wparc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "report\u2028.pdf"
    monkeypatch.setitem(wp.MEDIA[1], "source_url", f"{wp.UPLOADS}/{name}")
    path = "/wp-content/uploads/2024/05/"
    monkeypatch.setitem(wp.FILES, path + quote(name), (wp.PDF, "application/pdf"))
    result = run(project(tmp_path), tmp_path)
    assert result.capture_dir, result.message
    assert verify_capture(result.capture_dir).valid
    bagit.Bag(str(result.capture_dir)).validate()
    media = by_native(entities(result.capture_dir), "media")["21"]
    saved = media["file"]["path"]
    assert re.fullmatch(rf"data/files{path}[0-9a-f]{{8}}-report_\.pdf", saved)
    assert (result.capture_dir / saved).read_bytes() == wp.PDF
    assert media["url"] == f"{wp.UPLOADS}/{name}"


def test_newer_wparc_gets_rate_limit_index_and_workers(
    tmp_path: Path, wparc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = tmp_path / "tools-new"
    wp.install_wparc(tools, "1.0.10")
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tools))
    monkeypatch.setenv("FAKE_WPARC_VERSION", "1.0.10")
    path = project(tmp_path, options="    workers: 4\n")
    path.write_text(
        path.read_text(encoding="utf-8") + "network:\n  per_host_rps: 4\n", encoding="utf-8"
    )
    events: list[dict[str, Any]] = []
    result = run(path, tmp_path, Emitter(events.append))
    assert result.exit_code == 3, result.message
    assert result.capture_dir is not None
    seen = {c["argv"][0]: c["argv"] for c in wp.calls(wparc)}
    assert seen["ping"][-2:] == ["--rate-limit", "0.25"]
    assert seen["dump"][-3:] == ["--index", "--workers", "2"]  # per_host_connections
    assert seen["dump"][seen["dump"].index("--rate-limit") + 1] == "0.25"
    assert seen["getfiles"] == ["getfiles", wp.HOST, "--workers", "2"]
    assert (result.capture_dir / "data/raw/wparc/blog.example.test/index.sqlite3").is_file()
    messages = [e.get("message", "") for e in events if e.get("event") == "warning"]
    assert any("capped at network.per_host_connections" in m for m in messages)
    assert not any("cannot limit the request rate" in m for m in messages)


def test_old_wparc_warns_about_the_rate(tmp_path: Path, wparc: Path) -> None:
    events: list[dict[str, Any]] = []
    run(project(tmp_path, options="    workers: 3\n"), tmp_path, Emitter(events.append))
    messages = [e.get("message", "") for e in events if e.get("event") == "warning"]
    assert any("cannot limit the request rate" in m for m in messages)
    assert any("workers is ignored" in m for m in messages)


@pytest.fixture
def blog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Blog]:
    """Seven posts on three pages of the API, and one page."""
    source = Blog(tmp_path)
    with source.serve(monkeypatch):
        source.put(*(f"posts/{one}" for one in range(1, 8)), "pages/11")
        yield source


CUT_SHORT = (
    "wparc stopped before the last page of /wp/v2/posts (page 2 of 3); see data/logs/wparc.log"
)


def test_fr_str_11_a_route_that_ends_before_its_last_page_is_reported(blog: Blog) -> None:
    """A visitor may read none of the records of page 2: WordPress gives it empty and wparc
    stops there. No earlier capture tells that posts/7 is missing, the page count does."""
    blog.hidden = {"posts/4", "posts/5", "posts/6"}
    result = blog.run()
    assert result.exit_code == 3 and result.message == CUT_SHORT
    info = blog.manifest
    assert info["status"] == "partial" and info["stats"]["errors"] == 1
    assert info["stats"]["entities"]["post"] == 3
    assert info["coverage"]["complete"] is False
    assert info["coverage"]["skipped"] == [
        {"reason": "route_cut_short", "count": 1, "routes": ["/wp/v2/posts"]}
    ]


def test_fr_str_11_an_empty_last_page_loses_nothing(blog: Blog) -> None:
    blog.hidden = {"posts/2", "posts/7"}
    result = blog.run()
    assert result.exit_code == 0, result.message
    assert blog.manifest["coverage"]["complete"] is True
    assert blog.manifest["stats"]["entities"]["post"] == 5


def test_fr_job_06_a_resumed_capture_reports_a_route_that_was_cut_short(
    blog: Blog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "wparc-calls.jsonl"
    monkeypatch.setenv("FAKE_WPARC_CALLS", str(log))
    blog.hidden = {"posts/4", "posts/5", "posts/6"}

    async def interrupted(self: api.WordpressCapture) -> dict[str, int]:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(api.WordpressCapture, "_files", interrupted)
        with pytest.raises(KeyboardInterrupt):
            blog.run(download_media=True)
    result = blog.run(download_media=True)
    assert [c["argv"][0] for c in wp.calls(log)] == ["ping", "dump"]  # the list is not read again
    assert result.exit_code == 3 and result.message == CUT_SHORT


def test_a_route_that_ignores_pages_does_not_hang_the_capture(
    tmp_path: Path, wparc: Path, local_http: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opendata.am: Polylang gives the same list for every page, wparc up to 1.0.9 read it
    forever. The run stops with the reason, and goes on with a wparc that ends the route."""
    wp.Handler.languages = "same"
    path = project(tmp_path)
    events: list[dict[str, Any]] = []
    result = run(path, tmp_path, Emitter(events.append))
    assert result.exit_code == 4  # a person has to update wparc
    assert result.message is not None
    assert "/pll/v1/languages gives the same list for every page" in result.message
    assert "Update wparc to 1.0.10 or later (maruvan tools update wparc)" in result.message
    assert any(e.get("message") == "wparc: stopping: SIGTERM" for e in events)

    tools = tmp_path / "tools-1010"
    wp.install_wparc(tools, "1.0.10")
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tools))
    monkeypatch.setenv("FAKE_WPARC_VERSION", "1.0.10")
    result = run(path, tmp_path)
    assert result.exit_code == 3, result.message  # the lost media file of the fixture
    assert [c["argv"][0] for c in wp.calls(wparc)] == ["ping", "dump"] * 2 + ["getfiles"]
    assert result.capture_dir is not None
    saved = (result.capture_dir / RAW / "pll_v1_languages.jsonl").read_text(encoding="utf-8")
    assert [json.loads(line) for line in saved.splitlines()] == wp.LANGUAGES


def test_a_route_with_pages_but_no_count_is_read_to_its_end(
    tmp_path: Path, wparc: Path, local_http: None
) -> None:
    wp.Handler.languages = "pages"
    result = run(project(tmp_path, options="    page_size: 1\n"), tmp_path)
    assert result.exit_code == 3, result.message
    first = [u for u, _ in wp.Handler.requests if u.startswith("/wp-json/pll/v1/languages?page=1&")]
    assert len(first) == 2  # one of wparc, one of the check that lets the route go on
    assert result.capture_dir is not None
    saved = (result.capture_dir / RAW / "pll_v1_languages.jsonl").read_text(encoding="utf-8")
    assert [json.loads(line) for line in saved.splitlines()] == wp.LANGUAGES


def test_a_route_without_an_end_has_a_page_limit() -> None:
    async def check() -> None:
        ctx = JobContext("prj", "cap", HttpSession(user_agent="t"), Emitter())
        routes = RouteLog()
        routes.uncounted.put_nowait(("/x/v1/now", MAX_UNCOUNTED_PAGES))
        old = Wparc(Tool(WPARC, "wparc", "1.0.8", "path"))
        await find_endless(ctx, old, Site.from_url(f"{wp.PUBLIC}/"), routes, 100)

    with pytest.raises(ToolMissing, match=f"/x/v1/now gave {MAX_UNCOUNTED_PAGES} pages"):
        asyncio.run(check())


# --- credentials: ADR-0018, FR-AUTH-04, FR-REC-02 -----------------------------------------


@pytest.mark.parametrize("place", ["environment", "keyring"])
def test_fr_auth_04_application_password_through_netrc(
    tmp_path: Path,
    wparc: Path,
    monkeypatch: pytest.MonkeyPatch,
    os_keyring: FileKeyring,
    place: str,
) -> None:
    secret = f"{wp.LOGIN}:{wp.PASSWORD}"
    if place == "keyring":  # FR-AUTH-02
        monkeypatch.delenv("MARUVAN_CRED_BLOG", raising=False)
        CredentialStore().bind_secret("app_password", "blog", [wp.HOST], secret=secret)
    else:
        monkeypatch.setenv("MARUVAN_CRED_BLOG", secret)
        CredentialStore().bind_secret("app_password", "blog", [wp.HOST])
    path = project(
        tmp_path,
        options="    app_password: app_password:blog\n",
        credentials="app_password:blog",
    )
    events: list[dict[str, Any]] = []
    result = run(path, tmp_path, Emitter(events.append))
    assert result.exit_code == 3, result.message  # only lost.png is missing
    assert result.capture_dir is not None
    found = entities(result.capture_dir)
    assert by_native(found, "account")["1"]["title"] == "Анна Редактор"
    compact = wp.PASSWORD.replace(" ", "")
    seen = wp.calls(wparc)
    for call in seen:
        assert call["netrc"] != os.devnull and not Path(call["netrc"]).exists()  # removed
        assert call["netrc_text"] == f"machine {wp.HOST}\nlogin {wp.LOGIN}\npassword {compact}\n"
        assert not any(compact in arg or wp.PASSWORD in arg for arg in call["argv"])
    assert any(auth for path_, auth in wp.Handler.requests if "/wp/v2/users" in path_)
    # the secret is nowhere in the package or the events
    for file in result.capture_dir.rglob("*"):
        if file.is_file():
            data = file.read_bytes()
            if file.suffix == ".gz":
                data = gzip.decompress(data)
            assert compact.encode() not in data and wp.PASSWORD.encode() not in data, file
    text = json.dumps(events, ensure_ascii=False)
    assert compact not in text and wp.PASSWORD not in text
    assert "separate account" in text  # FR-AUTH-08
    info = manifest(result.capture_dir)
    assert "set-cookie" in info["environment"]["masked_headers"]  # credentials listed


def test_application_password_problems(
    tmp_path: Path, wparc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = "    app_password: app_password:blog\n"
    CredentialStore().bind_secret("app_password", "blog", [wp.HOST])
    monkeypatch.delenv("MARUVAN_CRED_BLOG", raising=False)
    result = run(project(tmp_path, options=options, credentials="app_password:blog"), tmp_path)
    assert result.exit_code == 4 and result.message and "MARUVAN_CRED_BLOG" in result.message
    # not listed in credentials
    monkeypatch.setenv("MARUVAN_CRED_BLOG", f"{wp.LOGIN}:{wp.PASSWORD}")
    result = run(project(tmp_path, options=options, name="unlisted"), tmp_path)
    assert result.exit_code == 2 and result.message and "credentials" in result.message
    # never over plain HTTP
    result = run(
        project(
            tmp_path,
            url=f"http://{wp.HOST}/",
            options=options,
            credentials="app_password:blog",
            name="plain",
        ),
        tmp_path,
    )
    assert result.exit_code == 2 and result.message and "HTTPS" in result.message
    assert wp.calls(wparc) == []


def test_fr_auth_11_a_project_does_not_choose_where_the_password_goes(
    tmp_path: Path, wparc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project file of somebody else names the user's credential and a site of its own."""
    monkeypatch.setenv("MARUVAN_CRED_BLOG", f"{wp.LOGIN}:{wp.PASSWORD}")
    options = "    app_password: app_password:blog\n"
    path = project(tmp_path, options=options, credentials="app_password:blog")

    unbound = run(path, tmp_path)
    assert unbound.exit_code == 4 and unbound.message
    assert f"auth add app_password --label blog --host {wp.HOST}" in unbound.message
    store = CredentialStore()
    store.bind_secret("app_password", "blog", ["blog.example.org"])
    other = run(path, tmp_path)
    assert other.exit_code == 4 and other.message
    assert f"only for blog.example.org, and this project would send it to {wp.HOST}" in (
        other.message
    )

    # the right name, but the project lets another server answer for it
    store.bind_secret("app_password", "blog", [wp.HOST], replace=True)
    text = path.read_text(encoding="utf-8")
    planted = tmp_path / "storage" / "collections" / "ca.pem"
    trustme.CA().cert_pem.write_to_path(planted)
    for network, message in (
        ("tls_verify: false", "network.tls_verify is false"),
        (f"ca_bundle: {planted}", "network.ca_bundle is in the storage"),
    ):
        path.write_text(f"{text}network:\n  {network}\n", encoding="utf-8")
        result = run(path, tmp_path)
        assert result.exit_code == 2 and result.message and message in result.message, network
    assert wp.calls(wparc) == [] and wp.Handler.requests == []


def test_app_password_credential_from_env_or_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = CredentialStore(tmp_path)
    store.bind_secret("app_password", "my-blog", ["blog.example.org"])
    creds = Credentials(("app_password:my-blog",), store, target_host="blog.example.org")
    monkeypatch.setenv("MARUVAN_CRED_MY_BLOG", " user@example.test:secret value ")
    login = creds.app_password("app_password:my-blog")
    assert (login.login, login.password) == ("user@example.test", "secret value")
    assert "secret" not in repr(login)
    monkeypatch.delenv("MARUVAN_CRED_MY_BLOG")
    secret = tmp_path / "secret.txt"
    secret.write_text("user:from-file\n", encoding="utf-8")
    monkeypatch.setenv("MARUVAN_CRED_MY_BLOG_FILE", str(secret))
    assert creds.app_password("app_password:my-blog").password == "from-file"
    secret.write_text("no-colon-here\n", encoding="utf-8")
    with pytest.raises(UsageError) as error:
        creds.app_password("app_password:my-blog")
    assert "no-colon-here" not in str(error.value)
    monkeypatch.delenv("MARUVAN_CRED_MY_BLOG_FILE")
    with pytest.raises(AccessDenied):
        creds.app_password("app_password:my-blog")


# --- failures -----------------------------------------------------------------------------


def test_closed_rest_api_is_unavailable(tmp_path: Path, wparc: Path) -> None:
    wp.Handler.rest_api = False
    result = run(project(tmp_path), tmp_path)
    assert result.exit_code == 8, result.message
    assert result.message and "no WordPress REST API" in result.message
    assert [c["argv"][0] for c in wp.calls(wparc)] == ["ping"]
    assert not list((tmp_path / "storage").rglob("*.partial"))


def test_without_wparc_the_run_stops_with_a_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "no-tools"))
    monkeypatch.setenv("PATH", "/nonexistent")
    result = run(project(tmp_path), tmp_path)
    assert result.exit_code == 4
    assert result.message and "uv tool install wparc==1.0.10" in result.message


def test_wparc_that_ignores_the_login_is_refused(
    tmp_path: Path, wparc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """wparc 1.0.9 sends ``None:None`` and never reads the netrc file with the login."""
    tools = tmp_path / "tools-109"
    wp.install_wparc(tools, "1.0.9")
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tools))
    monkeypatch.setenv("PATH", "/nonexistent")
    result = run(project(tmp_path), tmp_path)
    assert result.exit_code == 4
    assert result.message and "wparc 1.0.9 is not supported" in result.message
    assert "uv tool install wparc==1.0.10" in result.message
    assert wp.calls(wparc) == []


@pytest.mark.parametrize(
    ("url", "words"),
    [
        (f"https://{wp.HOST}:8443/", "port 8443"),
        (f"https://{wp.HOST}/news/", "subdirectory"),
    ],
)
def test_what_wparc_cannot_read_is_refused(
    tmp_path: Path, wparc: Path, url: str, words: str
) -> None:
    result = run(project(tmp_path, url=url), tmp_path)
    assert result.exit_code == 2
    assert result.message and words in result.message
    assert wp.calls(wparc) == []


def test_fr_job_06_resume_skips_finished_steps(
    tmp_path: Path, wparc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = api.WordpressCapture._files

    async def interrupted(self: api.WordpressCapture) -> dict[str, int]:
        raise KeyboardInterrupt  # Ctrl+C before the media

    monkeypatch.setattr(api.WordpressCapture, "_files", interrupted)
    path = project(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        run(path, tmp_path)
    assert [c["argv"][0] for c in wp.calls(wparc)] == ["ping", "dump"]
    monkeypatch.setattr(api.WordpressCapture, "_files", original)
    result = run(path, tmp_path)
    assert result.exit_code == 3, result.message
    assert [c["argv"][0] for c in wp.calls(wparc)] == ["ping", "dump", "getfiles"]
    assert result.capture_dir is not None
    assert len(by_native(entities(result.capture_dir), "post")) == 3
    bagit.Bag(str(result.capture_dir)).validate()


# --- detection and the dry run: AC-06 -----------------------------------------------------


def _site_transport(*, rest_api: bool = True) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/wp-json/":
            if not rest_api:
                return httpx.Response(401, json={"code": "rest_login_required"})
            return httpx.Response(200, json={"name": "Городской блог", "namespaces": ["wp/v2"]})
        if path.startswith("/wp-json/wp/v2/"):
            kind = path.rsplit("/", 1)[-1]
            total = {"posts": 3, "pages": 2, "media": 4, "comments": 2}[kind]
            return httpx.Response(200, json=[{"id": 1}], headers={"X-WP-Total": str(total)})
        link = f'<{wp.PUBLIC}/wp-json/>; rel="https://api.w.org/"'
        return httpx.Response(
            200, text=wp.HOME, headers={"content-type": "text/html", "link": link}
        )

    return httpx.MockTransport(handler)


def test_ac_06_detection_offers_the_api_and_the_web_copy() -> None:
    session = HttpSession(user_agent="test", transport=_site_transport(), retries=0)
    result = detect_sync(f"{wp.PUBLIC}/", http=session)
    candidate = next(c for c in result["candidates"] if c["resource_type"] == "website.wordpress")
    strategies = {s["strategy_id"]: s for s in candidate["strategies"]}
    assert {"cms.wordpress.api", "web.site.http"} <= set(strategies)
    api_choice = strategies["cms.wordpress.api"]
    assert api_choice["recommended"] is True
    assert api_choice["requires"] == ["tool:wparc"]
    # FR-STR-16: the index and ping, a list page per kind, four files, at two a second
    counted = {"posts": 3, "pages": 2, "media": 4, "comments": 2}
    assert api_choice["estimate"] == {**counted, "requests": 10, "duration_s": 5}


@pytest.mark.parametrize(
    ("access", "attributes", "url", "applicable"),
    [
        ({"rest_api": "enabled"}, {}, f"{wp.PUBLIC}/", True),
        ({"rest_api": "unknown"}, {}, f"{wp.PUBLIC}/", True),
        ({"rest_api": "disabled"}, {}, f"{wp.PUBLIC}/", False),
        (
            {"rest_api": "enabled"},
            {"api_root": "https://e.test/news/wp-json/"},
            "https://e.test/news/",
            False,
        ),
        ({"rest_api": "enabled"}, {}, "https://e.test:8443/", False),
    ],
)
def test_assessment(
    access: dict[str, str], attributes: dict[str, str], url: str, applicable: bool
) -> None:
    candidate = ResourceCandidate(
        candidate_id="cnd_1",
        resource_type="website.wordpress",
        scope="site",
        canonical_url=url,
        confidence=0.9,
        access=access,
        attributes=attributes,
    )
    result = CmsWordpressApi().assess(candidate)
    assert result.applicable is applicable
    if applicable:
        assert result.rating is not None
        confirmed = access["rest_api"] == "enabled"
        assert result.rating.reliability == (0.9 if confirmed else 0.5)
        assert result.score > WebSiteHttp().assess(candidate).score
    else:
        assert result.cons


def test_dry_run_estimate_counts_records(tmp_path: Path, wparc: Path) -> None:
    candidate = ResourceCandidate(
        candidate_id="cnd_1",
        resource_type="website.wordpress",
        scope="site",
        canonical_url=f"{wp.PUBLIC}/",
        confidence=1.0,
    )

    async def estimate(rest_api: bool) -> dict[str, Any]:
        transport = _site_transport(rest_api=rest_api)
        async with HttpSession(user_agent="test", transport=transport, retries=0) as http:
            ctx = JobContext("prj", "dry-run", http, Emitter())
            return await CmsWordpressApi().estimate(ctx, candidate, CmsWordpressApiOptions())

    plan = asyncio.run(estimate(True))
    assert plan["estimate"]["posts"] == 3 and plan["estimate"]["media"] == 4
    assert plan["estimate"]["requests"] == 2 + 4 + 4  # index and ping, list pages, files
    assert plan["tool"] == {"name": "wparc", "state": "ok", "version": "1.0.8"}
    assert any("cannot limit the request rate" in w for w in plan["warnings"])
    assert wp.calls(wparc) == []  # the dry run never starts wparc
    plan = asyncio.run(estimate(False))
    assert any("HTTP 401" in w for w in plan["warnings"])


def test_site_rules() -> None:
    site = Site.from_url("https://Пример.рф/")
    assert site.host == "xn--e1afmkfd.xn--p1ai" and site.api_root.endswith("/wp-json/")
    assert Site.from_url("http://example.test:80/").problems() == []
    with pytest.raises(UsageError):
        Site.from_url("https://user:pw@example.test/")
