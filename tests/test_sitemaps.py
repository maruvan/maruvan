"""The sitemaps of a large site (FR-CRW-21): all parts of an index are read, also packed ones,
an index without an end is not, and what is left unread is named. In a crawl of one part of a
site only the pages of that part count for ``max_pages``. When the start URL redirects to another
host, the sitemaps of that host are read, with the scope that the redirect gives."""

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
from maruvan_strategies.web_site_http import GROWN, STARTED, Crawl, Frontier, HostLimiter

NAMES = ("old.test", "hop.test", "new.test")  # hosts of other names, on this computer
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
        "network:\n  per_host_rps: 1000\n  host_overrides:\n"
        + "".join(f"    {host}: 127.0.0.1\n" for host in NAMES)
        + f"strategy:\n  id: web.site.http\n  options:\n    concurrency: 1\n{options}",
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
    assert len(turns) == 32  # the start URL, which may lead to another host, and the sitemaps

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

    def stopping(self: Crawl, frontier: Frontier, item: Any, *args: Any) -> None:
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


# --- the start URL redirects to another host ------------------------------------------------


class Old(BaseHTTPRequestHandler):
    """The address before a site moved: what ``leads`` says for a path, else 404.

    ``busy`` is how many times it cannot answer for a page at first."""

    leads: Callable[[str], str | None]
    hits: Counter[str]
    busy: int

    def do_GET(self) -> None:
        self.hits[self.path] += 1
        target = type(self).leads(self.path)
        if type(self).busy and not self.path.endswith((".txt", ".xml")):
            type(self).busy -= 1
            self.send_response(503)
            target = None
        else:
            self.send_response(404 if target is None else 301)
        if target is not None:
            self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def old() -> Iterator[str]:
    """Another host than that of ``url``, by its name too."""
    Old.leads, Old.hits, Old.busy = staticmethod(lambda path: None), Counter(), 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), Old)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://old.test:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def moved(url: str, start: str = "/", *, all_paths: bool = False) -> None:
    Old.leads = staticmethod(lambda path: url + path if all_paths or path == start else None)


def answer(files: dict[str, bytes]) -> None:
    Site.answers = staticmethod(files.get)


def pages_asked() -> dict[str, int]:
    """How often each page of the site was asked for."""
    aside = ("/robots.txt", ".xml")
    return {path: count for path, count in Site.hits.items() if not path.endswith(aside)}


@pytest.mark.parametrize("all_paths", [True, False], ids=["whole-site", "start-only"])
@pytest.mark.parametrize("scope", ["host", "prefix", "domain"])
def test_fr_crw_21_start_url_redirects_to_another_host(
    tmp_path: Path, url: str, old: str, scope: str, all_paths: bool
) -> None:
    """Also when the old host leads only the visitors of the start URL to the new one."""
    moved(url, "/docs/", all_paths=all_paths)
    listed = sitemap(f"{url}/docs/only", f"{url}/news", "http://other.test/")
    files = {"/docs/": page("docs"), "/docs/only": page("only"), "/news": page("news")}
    answer({"/sitemap.xml": listed, **files})
    wanted = {"/docs/", "/docs/only"} | (set() if scope == "prefix" else {"/news"})

    dry = run(tmp_path, f"{old}/docs", f"    scope: {scope}\n", dry_run=True)
    assert dry.exit_code == 0 and dry.plan, dry.message
    assert dry.plan["estimate"]["pages"] == len(wanted) - 1  # the sitemap has no start page
    assert url.partition("://")[2] in dry.plan["rules"]["hosts"]
    assert pages_asked() == {"/docs/": 1}  # its headers say that it is no redirect

    Site.hits.clear()
    Old.hits.clear()
    result = run(tmp_path, f"{old}/docs", f"    scope: {scope}\n")
    assert result.exit_code == 0, result.message
    assert pages_asked() == dict.fromkeys(wanted, 1)
    assert Old.hits["/docs/"] == 1 and Site.hits["/sitemap.xml"] == 1
    assert coverage(result)["complete"]
    outside = {"http://other.test/"} | ({f"{url}/news"} if scope == "prefix" else set())
    assert left_out(result) == {name: ("sitemap", "out_of_scope") for name in outside}
    assert warnings(result) == []


def test_fr_crw_21_robots_txt_of_the_new_host(tmp_path: Path, url: str, old: str) -> None:
    """It names the sitemap, and its rules apply to the pages there."""
    moved(url)
    answer(
        {
            "/robots.txt": f"User-agent: *\nDisallow: /closed\nSitemap: {url}/map.xml\n".encode(),
            "/map.xml": sitemap(f"{url}/open", f"{url}/closed"),
            **{f"/{name}": page(name) for name in ("open", "closed")},
        }
    )
    result = run(tmp_path, old)
    assert result.exit_code == 0, result.message
    assert pages_asked() == {"/": 1, "/open": 1}
    assert left_out(result) == {f"{url}/closed": ("sitemap", "robots.txt")}
    assert warnings(result) == []


def test_fr_crw_21_hosts_on_the_way_have_no_say(tmp_path: Path, url: str, old: str) -> None:
    """The sitemaps are those of the first and of the last address, not of a host between."""
    between = old.replace("old.test", "hop.test")
    leads = {"/": f"{between}/hop", "/hop": f"{url}/"}
    Old.leads = staticmethod(leads.get)
    in_parts(url, 2)
    result = run(tmp_path, old)
    assert result.exit_code == 0, result.message
    assert saved(result) == numbers(2)
    assert Old.hits["/sitemap.xml"] == 1  # the first host was asked, by its name
    result = run(tmp_path, old, dry_run=True)
    assert result.plan and result.plan["estimate"]["pages"] == 2


@pytest.mark.parametrize(("host", "times"), [("new.test", 2), ("127.0.0.1", 1)])
def test_fr_crw_21_another_start_url_redirects(
    tmp_path: Path, url: str, old: str, host: str, times: int
) -> None:
    """The sitemap of the first start URL names a page at the host where the second one leads.
    It is read again only when that host was not in the scope."""
    there = url.replace("127.0.0.1", host)
    moved(there, "/second")
    files = {"/second": page("second"), "/only": page("only")}
    answer({"/sitemap.xml": sitemap(f"{there}/only"), **files})
    result = run(tmp_path, url, f"    seeds: ['{old}/second']\n")
    assert result.exit_code == 0, result.message
    assert pages_asked() == {"/": 1, "/second": 1, "/only": 1}
    assert coverage(result)["skipped"] == [] and Site.hits["/sitemap.xml"] == times


def test_fr_crw_21_second_reading_counts_the_addresses_left_out_once(
    tmp_path: Path, url: str, old: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scope grows after the sitemaps were read: what the first reading left out is judged
    again, and the counts are those of the second one."""
    monkeypatch.setattr(web_site_http, "OTHERS_LISTED", 2)
    there = url.replace("127.0.0.1", "new.test")
    moved(there, "/second")
    kept = [f"{there}/{n}" for n in range(4)]
    others = [f"http://other.test/{n}" for n in range(5)]
    files = {f"/{n}": page(str(n)) for n in range(4)}
    answer({"/sitemap.xml": sitemap(*kept, *others), "/second": page("second"), **files})
    result = run(tmp_path, url, f"    seeds: ['{old}/second']\n")
    assert result.exit_code == 0, result.message
    assert Site.hits["/sitemap.xml"] == 2
    assert paths(result) == ["/", "/0", "/1", "/2", "/3", "/second"]
    assert coverage(result)["skipped"] == [{"reason": "out_of_scope", "count": 5}]
    assert left_out(result) == {name: ("sitemap", "out_of_scope") for name in others[:2]}


def test_fr_crw_21_limit_of_the_first_reading_does_not_end_the_second(
    tmp_path: Path, url: str, old: str
) -> None:
    """Pages that robots.txt closes count for ``max_pages`` too, so they end the first reading,
    but not the crawl: the page at the new host is found by the second one."""
    there = url.replace("127.0.0.1", "new.test")
    moved(there, "/second")
    closed = [f"{url}/closed/{n}" for n in range(9)]
    answer(
        {
            "/robots.txt": f"User-agent: *\nDisallow: /closed/\nSitemap: {url}/a.xml\n".encode(),
            "/a.xml": sitemap(f"{there}/only", *closed),
            **{f"/{name}": page(name) for name in ("second", "only")},
        }
    )
    result = run(tmp_path, url, f"    seeds: ['{old}/second']\n    max_pages: 9\n")
    assert result.exit_code == 0, result.message
    assert Site.hits["/a.xml"] == 2
    assert paths(result) == ["/", "/only", "/second"]


def test_fr_crw_21_start_url_that_redirects_at_the_second_try(
    tmp_path: Path, url: str, old: str
) -> None:
    """The sitemaps are read without waiting for it, and again when it has answered."""
    moved(url)
    Old.busy = 1
    in_parts(url, 2)
    result = run(tmp_path, old)
    assert result.exit_code == 0, result.message
    assert saved(result) == numbers(2) and Old.hits["/"] == 2
    assert coverage(result)["complete"] and coverage(result)["skipped"] == []


def test_fr_crw_21_limits_hold_on_the_way(tmp_path: Path, url: str, old: str) -> None:
    moved(url)
    in_parts(url, 2)
    result = run(tmp_path, old, "    max_pages: 1\n")
    assert result.exit_code == 3 and coverage(result)["stopped_by"] == "max_pages"
    assert result.manifest and result.manifest["stats"]["pages"] == 1
    assert pages_asked() == {}


def test_fr_crw_21_the_start_page_has_the_date_of_its_answer(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is recorded after the sitemaps, which may take hours on a slow site."""
    in_parts(url, 2)
    monkeypatch.setattr(web_site_http, "utc_now", lambda: "2026-01-02T03:04:05Z")
    result = run(tmp_path, url)
    assert result.capture_dir, result.message
    lines = (result.capture_dir / "data/web/indexes/index.cdxj").read_text(encoding="utf-8")
    dates = {
        json.loads(row[2])["url"]: row[1] for row in (x.split(" ", 2) for x in lines.splitlines())
    }
    assert dates.pop(f"{url}/") == "20260102030405"
    assert dates and "20260102030405" not in dates.values()


@pytest.mark.parametrize("place", ["/", "/only-in-part-1"])
def test_fr_crw_21_interrupted_after_the_redirect(
    tmp_path: Path, url: str, old: str, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """Before the sitemaps are read, and while their pages are fetched."""
    moved(url)
    in_parts(url, 4)
    with monkeypatch.context() as patch:
        stop_at(patch, url + place)
        with pytest.raises(Stop):
            run(tmp_path, old)
    result = run(tmp_path, old)
    assert result.exit_code == 0, result.message
    assert saved(result) == numbers(4)
    asked = pages_asked()
    assert asked.pop(place) == 2  # its answer was lost with the first run
    assert set(asked.values()) == {1} and Old.hits["/"] == 1
    assert Site.hits["/sitemap.xml"] == 1


@pytest.mark.parametrize("all_paths", [True, False], ids=["whole-site", "start-only"])
def test_fr_crw_21_interrupted_capture_of_an_earlier_version(
    tmp_path: Path, url: str, old: str, monkeypatch: pytest.MonkeyPatch, all_paths: bool
) -> None:
    """It read the sitemaps before the start URL: the resumed capture reads them again, once."""
    moved(url, all_paths=all_paths)
    in_parts(url, 3)
    home, last = Site.answers, page("last")
    Site.answers = staticmethod(lambda path: last if path == "/last" else home(path))
    options = f"    seeds: ['{url}/last']\n    scope: prefix\n"

    async def not_first(*args: Any) -> None:
        return None

    with monkeypatch.context() as patch:
        patch.setattr(Crawl, "_open_start", not_first)
        stop_at(patch, "/last")
        with pytest.raises(Stop):
            run(tmp_path, old, options)
    [partial] = (tmp_path / "storage").glob("collections/*/projects/*/captures/*.partial")
    with sqlite3.connect(partial / ".tmp/frontier.sqlite") as db:
        db.execute("ALTER TABLE seeds DROP COLUMN target")
        db.execute("UPDATE meta SET value = 'true' WHERE key = ?", (STARTED,))

    result = run(tmp_path, old, options)
    assert result.exit_code == 0, result.message
    assert saved(result) == numbers(3)
    asked = pages_asked()
    assert asked.pop("/last") == 2 and set(asked.values()) == {1}
    assert Old.hits["/"] == 1


@pytest.mark.parametrize("all_paths", [True, False], ids=["whole-site", "start-only"])
def test_fr_crw_21_continued_capture_after_a_redirect(
    tmp_path: Path, url: str, old: str, all_paths: bool
) -> None:
    """The pages that only the sitemap of the new host names are taken from the capture that
    is continued, not downloaded again."""
    moved(url, all_paths=all_paths)
    in_parts(url, 8)
    first = run(tmp_path, old, "    max_pages: 5\n")
    assert first.exit_code == 3 and len(saved(first)) == 3  # and the start URL with its target

    result = run(tmp_path, old, "    continue_partial: true\n")
    assert result.exit_code == 0, result.message
    assert saved(result) == numbers(8)
    assert set(pages_asked().values()) == {1} and Old.hits["/"] == 1
    assert coverage(result)["complete"] and coverage(result)["skipped"] == []


# --- a later start URL redirects to a host that links were left out of (FR-CRW-01) ----------


def links(title: str, *urls: str) -> bytes:
    named = "".join(f'<a href="{url}">{url}</a>' for url in urls)
    return page(title).replace(b"</body>", f"{named}</body>".encode())


@pytest.fixture
def there(url: str, old: str) -> str:
    """The site by another name, where the start URL ``old`` leads."""
    there = url.replace("127.0.0.1", "new.test")
    moved(there, "/docs/")
    return there


def later(old: str, options: str = "", *, sitemaps: bool = False) -> str:
    """The options of a project whose second start URL redirects."""
    use = "" if sitemaps else "    use_sitemaps: false\n"
    return f"    seeds: ['{old}/docs/']\n{use}{options}"


@pytest.mark.parametrize("sitemaps", [True, False], ids=["sitemaps", "links-only"])
@pytest.mark.parametrize("scope", ["host", "prefix", "domain"])
def test_fr_crw_01_link_to_the_host_of_a_later_start_url(
    tmp_path: Path, url: str, old: str, there: str, scope: str, sitemaps: bool
) -> None:
    """The first page names a page at the host that only the redirect brings into the scope."""
    files = {
        "/docs/": page("docs"),
        "/docs/linked": links("linked", "/docs/deeper"),
        "/docs/deeper": page("deeper"),
        "/news": page("news"),
    }
    start = links("start", f"{there}/docs/linked", f"{there}/news", "http://a.test/")
    answer({"/start/": start, **files})
    options = later(old, f"    scope: {scope}\n", sitemaps=sitemaps)
    result = run(tmp_path, f"{url}/start", options)
    assert result.exit_code == 0, result.message
    if scope == "prefix":
        del files["/news"]
    assert pages_asked() == dict.fromkeys(["/start/", *files], 1)
    outside = {"http://a.test/"} | ({f"{there}/news"} if scope == "prefix" else set())
    assert left_out(result) == {name: (f"{url}/start/", "out_of_scope") for name in outside}
    assert coverage(result)["complete"] and warnings(result) == []


def test_fr_crw_01_other_rules_hold_for_links_taken_back(
    tmp_path: Path, url: str, old: str, there: str
) -> None:
    names = ("open", "closed", "excluded", "other")
    answer(
        {
            "/": links("home"),
            "/start/": links("start", *(f"{there}/docs/{name}" for name in names)),
            "/robots.txt": b"User-agent: *\nDisallow: /docs/closed\n",
            "/docs/": page("docs"),
            "/docs/open": links("open", "/docs/open/deeper"),
            **{f"/docs/{name}": page(name) for name in (*names[1:], "open/deeper")},
        }
    )
    rules = "    include: ['/start/', 'open', 'closed', 'excluded']\n    exclude: ['excluded']\n"
    result = run(tmp_path, f"{url}/start", later(old, f"{rules}    max_depth: 1\n"))
    assert result.exit_code == 0, result.message
    assert pages_asked() == {"/start/": 1, "/docs/": 1, "/docs/open": 1}
    reasons = {name.rpartition("/docs/")[2]: why for name, (_, why) in left_out(result).items()}
    assert reasons == {
        "closed": "robots.txt",
        "excluded": "exclude",
        "open/deeper": "max_depth",
    }


def test_fr_crw_01_links_are_taken_back_once_for_all_redirects(
    tmp_path: Path, url: str, old: str, there: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many start URLs may lead to new hosts, and many links may be left out."""
    second = there.replace("new.test", "hop.test")
    leads = {"/docs/": f"{there}/docs/", "/second": f"{second}/second", "/third": f"{url}/third"}
    Old.leads = staticmethod(leads.get)
    far = [f"http://a.test/{n}" for n in range(1200)]
    answer(
        {
            "/start/": links("start", *far, f"{there}/linked", f"{second}/linked-too"),
            **{path: page(path[1:]) for path in ("/second", "/third", "/linked", "/linked-too")},
            "/docs/": links("docs", "http://a.test/later"),
        }
    )
    looked: list[str] = []
    judge = Crawl._in_area_now

    def counted(self: Crawl, link: str) -> bool:
        looked.append(link)
        return judge(self, link)

    monkeypatch.setattr(Crawl, "_in_area_now", counted)
    seeds = f"    seeds: ['{old}/docs/', '{old}/second', '{old}/third']\n"
    result = run(tmp_path, f"{url}/start", seeds + "    use_sitemaps: false\n")
    assert result.exit_code == 0, result.message
    assert {"/linked", "/linked-too"} < set(pages_asked())
    assert coverage(result)["skipped"] == [{"reason": "out_of_scope", "count": len(far) + 1}]
    assert len(looked) == len(set(looked)) == len(far) + 2  # not what was judged after them


def test_fr_crw_01_first_start_url_that_redirects_leaves_nothing_to_look_at(
    tmp_path: Path, url: str, old: str, there: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The usual case: the links are judged after the redirect."""
    monkeypatch.setattr(Frontier, "take_offsite", None)
    answer({"/docs/": links("docs", "http://a.test/", "/linked"), "/linked": page("linked")})
    result = run(tmp_path, f"{old}/docs")
    assert result.exit_code == 0, result.message
    assert pages_asked() == {"/docs/": 1, "/linked": 1}


def three_pages(url: str, there: str) -> None:
    """The start page names the first of three pages in a row at the other host."""
    answer(
        {
            "/start/": links("start", f"{there}/linked"),
            "/docs/": page("docs"),
            "/linked": links("linked", "/second"),
            "/second": links("second", "/third"),
            "/third": page("third"),
        }
    )


ALL_THREE = dict.fromkeys(["/start/", "/docs/", "/linked", "/second", "/third"], 1)


@pytest.mark.parametrize("sitemaps", [True, False], ids=["sitemaps", "links-only"])
@pytest.mark.parametrize("place", ["/docs/", "/linked", "/second", None])
def test_fr_crw_01_interrupted_before_or_after_links_are_taken_back(
    tmp_path: Path,
    url: str,
    old: str,
    there: str,
    monkeypatch: pytest.MonkeyPatch,
    place: str | None,
    sitemaps: bool,
) -> None:
    """``None``: while they are taken back."""
    three_pages(url, there)
    options = later(old, sitemaps=sitemaps)
    with monkeypatch.context() as patch:
        if place is not None:
            stop_at(patch, there + place)
        else:
            enqueue = Crawl._enqueue

            def stopping(
                self: Crawl, frontier: Frontier, raw: str, *args: Any, **more: Any
            ) -> None:
                enqueue(self, frontier, raw, *args, **more)
                if raw == f"{there}/linked" and frontier.knows(raw):
                    raise Stop

            patch.setattr(Crawl, "_enqueue", stopping)
        with pytest.raises(Stop):
            run(tmp_path, f"{url}/start", options)
    result = run(tmp_path, f"{url}/start", options)
    assert result.exit_code == 0, result.message
    # the answer that came last was lost with the first run
    assert pages_asked() == ALL_THREE | ({place: 2} if place else {})
    assert Old.hits["/docs/"] == 1 and coverage(result)["skipped"] == []


def test_fr_crw_01_links_that_an_earlier_version_left_out(
    tmp_path: Path, url: str, old: str, there: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its interrupted capture has no mark that they are due."""
    three_pages(url, there)
    with monkeypatch.context() as patch:
        stop_at(patch, f"{there}/docs/")
        with pytest.raises(Stop):
            run(tmp_path, f"{url}/start", later(old))
    [partial] = (tmp_path / "storage").glob("collections/*/projects/*/captures/*.partial")
    with sqlite3.connect(partial / ".tmp/frontier.sqlite") as db:
        db.execute("ALTER TABLE seeds DROP COLUMN target")
        db.execute("DELETE FROM meta WHERE key = ?", (GROWN,))
    result = run(tmp_path, f"{url}/start", later(old))
    assert result.exit_code == 0, result.message
    assert pages_asked() == ALL_THREE | {"/docs/": 2}


@pytest.mark.parametrize("www", [False, True], ids=["as-linked", "www"])
@pytest.mark.parametrize("limit", [3, 4, 5])
def test_fr_crw_01_continued_capture_does_not_ask_for_linked_pages_again(
    tmp_path: Path, url: str, old: str, there: str, limit: int, www: bool
) -> None:
    """The records of the pages taken back come after the redirect, their link before it."""
    three_pages(url, there.replace("new.test", "www.new.test") if www else there)
    first = run(tmp_path, f"{url}/start", later(old, f"    max_pages: {limit}\n"))
    assert first.exit_code == 3, first.message
    # the start page, the redirect and its target are the first three
    assert len(pages_asked()) == limit - 1
    assert coverage(first)["queued_left"] == 1 and coverage(first)["skipped"] == []

    result = run(tmp_path, f"{url}/start", later(old, "    continue_partial: true\n"))
    assert result.exit_code == 0, result.message
    assert pages_asked() == ALL_THREE and Old.hits["/docs/"] == 1
    assert coverage(result)["complete"] and coverage(result)["skipped"] == []
    assert result.manifest and result.manifest["stats"]["pages"] == 6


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
