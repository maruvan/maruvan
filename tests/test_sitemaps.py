"""The sitemaps of a large site (FR-CRW-21): all parts of an index are read, also packed ones,
an index without an end is not, and what is left unread is named. In a crawl of one part of a
site only the pages of that part count for ``max_pages``."""

from __future__ import annotations

import gzip
import json
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies import htmlparse, web_site_http
from maruvan_strategies.htmlparse import parse_sitemap
from maruvan_strategies.web_site_http import Crawl, HostLimiter

PARTS = 141  # the index of a real site had as many
MAP = '<?xml version="1.0"?><{kind} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</{kind}>'


class Site(BaseHTTPRequestHandler):
    """A home page without links, and what a test adds by path."""

    answers: Callable[[str], bytes | None]
    hits: Counter[str]

    def do_GET(self) -> None:
        self.hits[self.path] += 1
        body = page("home") if self.path == "/" else type(self).answers(self.path)
        self.send_response(404 if body is None else 200)
        kinds = {".xml": "application/xml", ".gz": "application/x-gzip", ".txt": "text/plain"}
        self.send_header("Content-Type", kinds.get(Path(self.path).suffix, "text/html"))
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def url() -> Iterator[str]:
    Site.answers, Site.hits = staticmethod(lambda path: None), Counter()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def page(title: str) -> bytes:
    text = " ".join(f"{title}{n}" for n in range(40))
    return f"<html><head><title>{title}</title></head><body>{text}</body></html>".encode()


def sitemap(*urls: str, index: bool = False) -> bytes:
    kind, item = ("sitemapindex", "sitemap") if index else ("urlset", "url")
    items = "".join(f"<{item}><loc>{url}</loc></{item}>" for url in urls)
    return MAP.format(kind=kind, items=items).encode()


def in_parts(url: str, parts: int, suffix: str = ".xml") -> None:
    """An index of ``parts`` sitemaps with one page in each; no page has a link to them."""

    def answers(path: str) -> bytes | None:
        if path == "/sitemap.xml":
            return sitemap(*(f"{url}/part-{n}{suffix}" for n in range(parts)), index=True)
        name = path[1:].removesuffix(suffix)
        if name.startswith("part-") and path.endswith(suffix):
            body = sitemap(f"{url}/only-in-{name}")
            return gzip.compress(body) if suffix.endswith(".gz") else body
        return page(name) if name.startswith("only-in-") else None

    Site.answers = staticmethod(answers)


def sections(url: str, *parts: tuple[str, int]) -> None:
    """An index with a sitemap for each part: a folder and the number of its pages, which no
    page has a link to."""

    def answers(path: str) -> bytes | None:
        if path == "/sitemap.xml":
            return sitemap(*(f"{url}/s{n}.xml" for n in range(1, len(parts) + 1)), index=True)
        if path.startswith("/s") and path.endswith(".xml"):
            folder, count = parts[int(path[2:-4]) - 1]
            return sitemap(*(f"{url}/{folder}/{n}" for n in range(1, count + 1)))
        known = {f"/{folder}/" for folder, _ in parts}
        return page(path) if any(path.startswith(folder) for folder in known) else None

    Site.answers = staticmethod(answers)


def run(tmp_path: Path, url: str, options: str = "", start: str = "/", **kwargs: Any) -> RunResult:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: large-site\ntitle: Site\n'
        f"description: A site with many sitemaps.\ntarget:\n  url: {url}{start}\n"
        "network:\n  per_host_rps: 1000\n"
        f"strategy:\n  id: web.site.http\n  options:\n    concurrency: 1\n{options}",
        encoding="utf-8",
    )
    storage = tmp_path / "storage"
    return run_project(RunRequest(path=path, storage_root=storage, http_backoff=0, **kwargs))


def saved(result: RunResult) -> set[str]:
    """The numbers of the parts whose page is in the capture."""
    assert result.capture_dir, result.message
    lines = (result.capture_dir / "data/web/pages/pages.jsonl").read_text(encoding="utf-8")
    pages = [json.loads(line)["url"] for line in lines.splitlines()[1:]]
    return {page.rpartition("part-")[2] for page in pages if "only-in-" in page}


def paths(result: RunResult) -> list[str]:
    """The paths of the pages of the capture."""
    assert result.capture_dir, result.message
    lines = (result.capture_dir / "data/web/pages/pages.jsonl").read_text(encoding="utf-8")
    return sorted(urlsplit(json.loads(line)["url"]).path for line in lines.splitlines()[1:])


def coverage(result: RunResult) -> dict[str, Any]:
    assert result.manifest
    found: dict[str, Any] = result.manifest["coverage"]
    return found


def warnings(result: RunResult) -> list[str]:
    assert result.capture_dir
    log = (result.capture_dir / "data/logs/maruvan.jsonl").read_text(encoding="utf-8")
    events = [json.loads(line) for line in log.splitlines()]
    return [event["message"] for event in events if event["event"] == "warning"]


def left_out(result: RunResult) -> dict[str, tuple[str, str]]:
    assert result.capture_dir
    lines = (result.capture_dir / "data/web/logs/skipped.tsv").read_text(encoding="utf-8")
    rows = [line.split("\t") for line in lines.splitlines()[1:]]
    return {row[1]: (row[2], row[3]) for row in rows}


def numbers(count: int) -> set[str]:
    return {str(n) for n in range(count)}


@pytest.mark.parametrize("suffix", [".xml", ".xml.gz"])
def test_fr_crw_21_all_parts_of_a_large_index(tmp_path: Path, url: str, suffix: str) -> None:
    in_parts(url, PARTS, suffix)
    result = run(tmp_path, url)
    assert result.exit_code == 0, result.message
    assert saved(result) == numbers(PARTS)
    assert coverage(result)["complete"] and coverage(result)["skipped"] == []
    assert warnings(result) == []


def test_fr_crw_21_unread_sitemaps_are_named(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(web_site_http, "MAX_SITEMAPS", 5)
    in_parts(url, 14)
    result = run(tmp_path, url)
    assert result.exit_code == 0, result.message
    assert saved(result) == numbers(4)  # the index is one of the five
    assert coverage(result)["skipped"] == [{"reason": "sitemap_limit", "count": 10}]
    assert left_out(result) == {
        f"{url}/part-{n}.xml": (f"{url}/sitemap.xml", "sitemap_limit") for n in range(4, 14)
    }
    [warning] = warnings(result)
    assert "10 more" in warning and "sitemap_limit" in warning


def test_fr_crw_21_index_without_an_end(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every index names itself, the first one and the next one."""
    monkeypatch.setattr(web_site_http, "MAX_SITEMAPS", 20)

    def answers(path: str) -> bytes | None:
        if path == "/sitemap.xml":
            return sitemap(f"{url}/sitemap.xml", f"{url}/index-0.xml", index=True)
        if not path.startswith("/index-"):
            return None
        after = int(path[len("/index-") : -len(".xml")]) + 1
        names = (path, "/sitemap.xml", f"/index-{after}.xml")
        return sitemap(*(url + name for name in names), index=True)

    Site.answers = staticmethod(answers)
    result = run(tmp_path, url)
    assert result.exit_code == 0, result.message
    asked = {path: count for path, count in Site.hits.items() if path.endswith(".xml")}
    assert len(asked) == 20 and set(asked.values()) == {1}
    assert coverage(result)["skipped"] == [{"reason": "sitemap_limit", "count": 1}]


def test_fr_crw_21_reading_ends_with_the_limits_of_the_capture(tmp_path: Path, url: str) -> None:
    in_parts(url, PARTS)
    result = run(tmp_path, url, "    max_bytes: 12000\n")
    assert result.exit_code == 3 and coverage(result)["stopped_by"] == "max_bytes"
    assert 0 < sum(path.startswith("/part-") for path in Site.hits) < PARTS


def test_fr_crw_21_continued_capture(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A partial capture that read some of the sitemaps: its pages are taken, not downloaded
    again, and the pages of the other sitemaps are saved."""
    in_parts(url, 30, ".xml.gz")
    with monkeypatch.context() as patch:
        patch.setattr(web_site_http, "MAX_SITEMAPS", 10)
        first = run(tmp_path, url, "    max_pages: 6\n")
    assert first.exit_code == 3 and saved(first) == numbers(5)

    result = run(tmp_path, url, "    continue_partial: true\n")
    assert result.exit_code == 0, result.message
    assert saved(result) == numbers(30)
    assert {n for path, n in Site.hits.items() if "only-in-" in path} == {1}
    assert coverage(result)["skipped"] == []


def test_fr_crw_21_dry_run(tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The dry run counts the pages of all parts at the rate of the host, not for long."""
    turns: list[str] = []
    wait_turn = HostLimiter.wait_turn

    async def counted(self: HostLimiter, host: str) -> None:
        turns.append(host)
        await wait_turn(self, host)

    monkeypatch.setattr(HostLimiter, "wait_turn", counted)
    in_parts(url, 30, ".xml.gz")
    result = run(tmp_path, url, dry_run=True)
    assert result.exit_code == 0 and result.plan, result.message
    assert result.plan["estimate"]["pages"] == 30 and result.plan["warnings"] == []
    assert len(turns) == 31

    monkeypatch.setattr(web_site_http, "MAX_SITEMAPS", 11)
    result = run(tmp_path, url, dry_run=True)
    assert result.plan and result.plan["estimate"]["pages"] == 10
    [warning] = result.plan["warnings"]
    assert "sitemaps" in warning

    monkeypatch.setattr(web_site_http, "DRY_RUN_SITEMAPS_TIME", 0.0)
    result = run(tmp_path, url, dry_run=True)
    assert result.plan and result.plan["estimate"]["pages"] is None
    assert any("sitemaps" in warning for warning in result.plan["warnings"])


NEWS = "    include: ['/news/']\n    max_pages: 5\n"


class Stop(BaseException):
    """Ends a run in the middle, as a kill does."""


def stop_at(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """The run ends when the response of ``path`` is in the WARC file."""
    follow = Crawl._follow

    def stopping(self: Crawl, frontier: Any, item: Any, *args: Any) -> None:
        if item.url.endswith(path):
            raise Stop
        follow(self, frontier, item, *args)

    monkeypatch.setattr(Crawl, "_follow", stopping)


def queue_of(tmp_path: Path) -> sqlite3.Connection:
    [partial] = (tmp_path / "storage").glob("collections/*/projects/*/captures/*.partial")
    return sqlite3.connect(partial / ".tmp/frontier.sqlite")


@pytest.mark.parametrize(
    ("options", "start"),
    [
        ("    include: ['/news/']\n", "/"),
        ("    scope: prefix\n", "/news/"),
        ("    exclude: ['/other/']\n", "/"),
    ],
)
def test_fr_crw_21_only_kept_pages_count_for_the_limit(
    tmp_path: Path, url: str, options: str, start: str
) -> None:
    """The pages of the section are only in the sitemap after one with more others than
    ``max_pages``."""
    sections(url, ("other", 6), ("news", 2))
    result = run(tmp_path, url, options + "    max_pages: 5\n", start)
    assert result.exit_code == 0, result.message
    assert set(paths(result)) >= {"/news/1", "/news/2"}
    assert coverage(result)["complete"] and warnings(result) == []
    assert not [path for path in Site.hits if path.startswith("/other/")]

    result = run(tmp_path, url, options + "    max_pages: 5\n", start, dry_run=True)
    assert result.plan and result.plan["estimate"]["pages"] == 2
    assert result.plan["warnings"] == []


def test_fr_crw_21_limit_in_a_crawl_of_the_whole_site(tmp_path: Path, url: str) -> None:
    """Without rules every page counts: the reading ends at the limit, and the log says so."""
    sections(url, ("other", 6), ("news", 2), ("last", 1))
    result = run(tmp_path, url, "    max_pages: 5\n")
    assert result.exit_code == 3 and coverage(result)["stopped_by"] == "max_pages"
    assert paths(result) == ["/", *(f"/other/{n}" for n in range(1, 5))]
    assert coverage(result)["queued_left"] == 1 and coverage(result)["skipped"] == []
    assert Site.hits["/s1.xml"] == 1 and not Site.hits["/s2.xml"]
    [warning] = warnings(result)
    assert warning.startswith("max_pages was reached") and "3 of them" in warning

    result = run(tmp_path, url, "    max_pages: 5\n", dry_run=True)
    assert result.plan and result.plan["estimate"]["pages"] == 5
    [warning] = result.plan["warnings"]
    assert "max_pages (5)" in warning and warning.endswith("to the end: 3")


def test_fr_crw_21_limit_that_all_sitemaps_fit_in(tmp_path: Path, url: str) -> None:
    """Nothing is unread: there is nothing to tell."""
    sections(url, ("news", 3), ("other", 4), ("news", 1))
    result = run(tmp_path, url, "    include: ['/news/']\n    max_pages: 4\n", dry_run=True)
    assert result.plan and result.plan["estimate"]["pages"] == 4
    assert result.plan["warnings"] == []


def test_fr_crw_21_limit_with_all_pages_saved(tmp_path: Path, url: str) -> None:
    """The sitemaps name a page many times: the capture ends before ``max_pages``, and only the
    warning says that a sitemap was not read."""

    def answers(path: str) -> bytes | None:
        if path == "/sitemap.xml":
            return sitemap(f"{url}/s1.xml", f"{url}/s2.xml", index=True)
        if path == "/s1.xml":
            return sitemap(*[f"{url}/news/1"] * 5)
        if path == "/s2.xml":
            return sitemap(f"{url}/news/2")
        return page(path) if path.startswith("/news/") else None

    Site.answers = staticmethod(answers)
    result = run(tmp_path, url, NEWS)
    assert result.exit_code == 0 and paths(result) == ["/", "/news/1"]
    [warning] = warnings(result)
    assert "max_pages" in warning and "1 of them is not read" in warning


@pytest.mark.parametrize("option", ["max_bytes: 1500", "max_duration: 0s"])
def test_fr_crw_21_limits_of_the_capture_are_told(tmp_path: Path, url: str, option: str) -> None:
    sections(url, *[("other", 6)] * 20, ("news", 2))
    result = run(tmp_path, url, f"    include: ['/news/']\n    {option}\n")
    name = option.partition(":")[0]
    assert result.exit_code == 3 and coverage(result)["stopped_by"] == name
    assert not Site.hits["/s21.xml"]
    [warning] = warnings(result)
    assert warning.startswith(f"{name} was reached while the sitemaps were read")


def test_fr_crw_21_addresses_left_out_are_counted_and_the_first_are_listed(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(web_site_http, "OTHERS_LISTED", 4)
    sections(url, ("other", 6), ("old/news", 7), ("news", 3))
    options = "    scope: prefix\n    exclude: ['/old/', '/news/3$']\n    max_pages: 5\n"
    result = run(tmp_path, url, options, "/news/")
    assert result.exit_code == 0 and paths(result) == ["/news/", "/news/1", "/news/2"]
    assert coverage(result)["skipped"] == [
        {"reason": "exclude", "count": 8},
        {"reason": "out_of_scope", "count": 6},
    ]
    assert left_out(result) == {
        f"{url}/other/{n}": ("sitemap", "out_of_scope") for n in range(1, 5)
    }


def test_fr_crw_21_dry_run_without_a_kept_page(tmp_path: Path, url: str) -> None:
    sections(url, ("other", 6))
    result = run(tmp_path, url, NEWS, dry_run=True)
    assert result.plan and result.plan["estimate"]["pages"] is None
    [warning] = result.plan["warnings"]
    assert "6 addresses" in warning and "no pages inside the scope" in warning


def test_fr_crw_21_continued_capture_of_a_section(tmp_path: Path, url: str) -> None:
    """The saved sitemaps are read by the same rules: the pages of the section are taken."""
    sections(url, ("other", 9), ("news", 5))
    first = run(tmp_path, url, "    include: ['/news/']\n    max_pages: 3\n")
    assert first.exit_code == 3 and paths(first) == ["/", "/news/1", "/news/2"]

    options = "    include: ['/news/']\n    max_pages: 8\n    continue_partial: true\n"
    result = run(tmp_path, url, options)
    assert result.exit_code == 0, result.message
    assert paths(result) == ["/", *(f"/news/{n}" for n in range(1, 6))]
    assert {n for path, n in Site.hits.items() if path.startswith("/news/")} == {1}


@pytest.mark.parametrize("earlier", [True, False])
def test_fr_crw_21_resumed_capture_of_a_section(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch, earlier: bool
) -> None:
    """A capture that a version before 0.6 started may have stopped at the wrong sitemap: it
    reads them again. One of this version does not."""
    sections(url, ("other", 6), ("news", 3))
    with monkeypatch.context() as patch:
        stop_at(patch, "/news/1")
        with pytest.raises(Stop):
            run(tmp_path, url, NEWS)
    with queue_of(tmp_path) as db:
        assert db.execute("SELECT COUNT(*) FROM offsite").fetchone() == (0,)
        if earlier:  # it never came to the sitemap of the section
            db.execute("DELETE FROM meta WHERE key = ?", (web_site_http.OTHERS,))
            db.execute("DELETE FROM urls WHERE url LIKE '%/news/%'")
    db.close()
    result = run(tmp_path, url, NEWS)
    assert result.exit_code == 0, result.message
    assert paths(result) == ["/", "/news/1", "/news/2", "/news/3"]
    assert Site.hits["/s2.xml"] == (2 if earlier else 1)


def test_fr_crw_21_interrupted_reading_counts_once(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run killed while it reads the sitemaps begins to read them again."""
    monkeypatch.setattr(web_site_http, "OTHERS_LISTED", 2)
    sections(url, ("other", 6), ("old", 4), ("news", 2))
    fetch = Crawl._fetch_sitemap

    async def stopping(self: Crawl, address: str, seen: set[str]) -> bytes | None:
        if address.endswith("/s3.xml"):
            raise Stop
        return await fetch(self, address, seen)

    options = "    scope: prefix\n    max_pages: 5\n"
    with monkeypatch.context() as patch:
        patch.setattr(Crawl, "_fetch_sitemap", stopping)
        with pytest.raises(Stop):
            run(tmp_path, url, options, "/news/")
    result = run(tmp_path, url, options, "/news/")
    assert result.exit_code == 0 and paths(result) == ["/news/", "/news/1", "/news/2"]
    assert coverage(result)["skipped"] == [{"reason": "out_of_scope", "count": 10}]
    assert len(left_out(result)) == 2


def test_fr_crw_21_new_link_rules_judge_the_counted_addresses_too(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rules of a later version may keep an address that is only counted: a resumed capture
    reads the sitemaps again."""
    monkeypatch.setattr(web_site_http, "OTHERS_LISTED", 1)
    sections(url, ("other", 3), ("news", 2))
    options = "    scope: prefix\n"
    with monkeypatch.context() as patch:
        patch.setattr(web_site_http, "LINK_RULES", web_site_http.LINK_RULES - 1)
        in_area = Crawl.in_area
        patch.setattr(
            Crawl, "in_area", lambda self, u: in_area(self, u) and not u.endswith("/news/2")
        )
        stop_at(patch, "/news/1")
        with pytest.raises(Stop):
            run(tmp_path, url, options, "/news/")
    result = run(tmp_path, url, options, "/news/")
    assert result.exit_code == 0 and paths(result) == ["/news/", "/news/1", "/news/2"]
    assert coverage(result)["skipped"] == [{"reason": "out_of_scope", "count": 3}]


def test_fr_crw_22_dry_run_counts_the_pages_of_a_section(tmp_path: Path, url: str) -> None:
    """The sitemaps are those of the whole site: only what the project keeps is counted."""
    paths = ["/owner/project/1", "/owner/project/2", "/owner/project-two", "/owner/other", "/about"]
    items = "".join(f"<url><loc>{url}{path}</loc></url>" for path in paths)
    sitemap = MAP.format(kind="urlset", items=items).encode()
    Site.answers = staticmethod(lambda path: sitemap if path == "/sitemap.xml" else page(path))

    def pages(options: str) -> tuple[int | None, list[str]]:
        result = run(tmp_path, url, options, dry_run=True)
        assert result.exit_code == 0 and result.plan, result.message
        return result.plan["estimate"]["pages"], result.plan["warnings"]

    assert pages("    max_pages: 100\n") == (5, [])
    assert pages("    include: ['/owner/project([/?]|$)']\n") == (2, [])
    assert pages("    exclude: ['/owner/']\n") == (1, [])
    count, [warning] = pages("    include: ['/news/']\n")
    assert count is None and "no pages inside the scope" in warning


def test_packed_sitemap(monkeypatch: pytest.MonkeyPatch) -> None:
    urls = [f"https://example.org/{n}" for n in range(50)]
    packed = gzip.compress(sitemap(*urls))
    assert parse_sitemap(packed) == (urls, [])
    pages, _ = parse_sitemap(packed[:-20])  # cut short: what is whole counts
    assert pages and pages == urls[: len(pages)]
    with pytest.raises(ValueError):
        parse_sitemap(b"\x1f\x8b no gzip")
    # a small file that unpacks into a very large one is not unpacked to its end
    monkeypatch.setattr(htmlparse, "MAX_SITEMAP_BYTES", 1000)
    pages, _ = parse_sitemap(packed)
    assert 0 < len(pages) < 25 and pages == urls[: len(pages)]
