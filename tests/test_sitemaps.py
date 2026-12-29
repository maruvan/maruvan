"""The sitemaps of a large site (FR-CRW-21): all parts of an index are read, also packed ones,
an index without an end is not, and what is left unread is named."""

from __future__ import annotations

import gzip
import json
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies import htmlparse, web_site_http
from maruvan_strategies.htmlparse import parse_sitemap
from maruvan_strategies.web_site_http import HostLimiter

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


def run(tmp_path: Path, url: str, options: str = "", **kwargs: Any) -> RunResult:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: large-site\ntitle: Site\n'
        f"description: A site with many sitemaps.\ntarget:\n  url: {url}/\n"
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
