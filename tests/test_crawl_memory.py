"""The memory of ``web.site.http`` does not grow with the site (NFR-PERF-06), and a crawl
stopped while it queues its start URLs and sitemaps queues the rest when it is resumed.

A million URLs do not fit in a test: here the peak of a few thousand is far below what they
take together. ``scripts/measure_crawl_memory.py`` runs the full size.
"""

from __future__ import annotations

import asyncio
import json
import tracemalloc
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from http_server import serve
from maruvan_core.context import JobContext
from maruvan_core.events import Emitter
from maruvan_core.http import HttpSession
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.previous import Previous
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.web import WebIndex, index_entry
from maruvan_core.webchain import earlier_line, whole_index
from maruvan_strategies import site_absent as absent
from maruvan_strategies import site_unchanged
from maruvan_strategies.web_site_http import (
    OTHERS,
    OTHERS_LISTED,
    Crawl,
    Frontier,
    WebSiteHttpOptions,
)

SITE = "http://site.test"
TEXT = "Text of a page that goes into its entity. " * 250  # 10 KB
MB = 1_000_000


def offline(tmp_path: Path, **options: Any) -> tuple[Crawl, Path]:
    """A crawl of http://site.test/ that has nothing to request, and the path of its queue."""
    package = PackageWriter(tmp_path / "captures" / "20260101T000000Z-cap_TEST")
    ctx = JobContext(
        "prj",
        "cap",
        HttpSession(user_agent="t"),
        Emitter(),
        package=package,
        project_dir=tmp_path,
    )
    candidate = ResourceCandidate(
        candidate_id="cnd",
        resource_type="website",
        scope="site",
        canonical_url=f"{SITE}/",
        confidence=1.0,
        attributes={},
    )
    return Crawl(ctx, candidate, WebSiteHttpOptions(**options)), package.tmp / "frontier.sqlite"


def peak_of(action: Callable[[], Any]) -> int:
    """The most memory that Python objects took during ``action``, in bytes."""
    tracemalloc.start()
    try:
        action()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def fill(path: Path, pages: int) -> None:
    """A crawl that has saved ``pages`` pages, a document for each and left as many links to
    other sites."""
    frontier = Frontier(path)
    frontier.begin()
    for n in range(pages, 0, -1):  # the index is sorted, and not by the order of the crawl
        url = f"{SITE}/article/{n:05d}/?v={n}"
        frontier.add(url, "page", 1, f"{SITE}/")
        frontier.done(url)
        frontier.offsite(f"http://other.test/{n:05d}", url, "out_of_scope")
        frontier.add_result(
            url, "page", 200, 9, "response", "2026-01-01T00:00:00Z", "text/html", None, None
        )
        frontier.add_cdx(
            index_entry(
                url=url,
                warc_date="2026-01-01T00:00:00Z",
                mime="text/html",
                status=200,
                digest="sha1:X",
                length="9",
                offset=str(n),
                filename="a.warc.gz",
            )
        )
        frontier.add_page({"id": str(n), "url": url, "ts": "2026-01-01T00:00:00Z"})
        frontier.add_entity({"id": f"ent_{n}", "url": url, "text": TEXT})
        assert frontier.add_document(f"{SITE}/{n}.pdf", f"sha1:{n}")
        frontier.add_entity({"id": f"ent_d{n}", "url": f"{SITE}/{n}.pdf", "text": None})
    frontier.commit()
    frontier.close()


def test_nfr_perf_06_the_end_of_a_capture_does_not_hold_the_site(tmp_path: Path) -> None:
    pages = 4000  # their texts alone are 40 MB
    crawl, path = offline(tmp_path)
    fill(path, pages)
    entities = 0

    def finish() -> None:
        nonlocal entities
        output = asyncio.run(crawl.run())
        assert output.stats["entities"] == {"page": pages, "file": pages}
        entities = sum(1 for entity in output.entities if entity["text"] == TEXT)

    assert peak_of(finish) < 5 * MB
    assert entities == pages
    web = crawl.ctx.require_package().data / "web"
    index = (web / "indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    assert len(index) == pages and index == sorted(index)
    assert json.loads(index[0].split(" ", 2)[2])["url"] == f"{SITE}/article/00001/?v=1"
    listed = (web / "pages/pages.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(listed) == pages + 1 and json.loads(listed[1])["id"] == str(pages)  # as crawled
    assert len((web / "logs/crawl.log.tsv").read_text().splitlines()) == pages + 1
    assert len((web / "logs/skipped.tsv").read_text().splitlines()) == pages + 1


def test_nfr_perf_06_the_queue_is_on_the_disk(tmp_path: Path) -> None:
    crawl, path = offline(tmp_path)
    frontier = Frontier(path)

    def enqueue(first: int, last: int) -> None:
        for n in range(first, last):  # each with a path of its own, for the trap guard
            crawl._enqueue(frontier, f"{SITE}/article/{n}/?v={n}", "page", 1, f"{SITE}/")

    enqueue(0, 100)  # what is made once: compiled patterns, statements of SQLite
    assert peak_of(lambda: enqueue(100, 10_000)) < MB
    assert frontier.queued() == 10_000
    frontier.close()


def test_nfr_perf_06_the_other_pages_of_the_sitemaps_are_only_counted(tmp_path: Path) -> None:
    """FR-CRW-21: a project keeps one section of a site whose sitemaps name many more pages."""
    crawl, path = offline(tmp_path, scope="prefix", exclude=["/old/"], max_pages=5)
    frontier = crawl.frontier = Frontier(path)
    crawl.prefixes = {("site.test", "/news/")}
    others: Counter[str] = Counter()

    def read(first: int, last: int) -> None:
        for part in range(first, last):
            pages = [f"{SITE}/{'old' if n % 2 else 'other'}/{part}/{n}" for n in range(500)]
            assert crawl._kept_pages([*pages, f"{SITE}/news/{part}"], 5, others) == (
                [f"{SITE}/news/{part}"],
                True,
            )

    read(0, 2)  # what is made once, and all addresses that the log lists
    assert peak_of(lambda: read(2, 60)) < MB
    frontier.set_meta(OTHERS, others)
    assert frontier.skipped() == {"exclude": 15_000, "out_of_scope": 15_000}
    assert sum(1 for _ in frontier.skipped_log()) == OTHERS_LISTED == 1000
    frontier.close()


def test_nfr_perf_06_the_pages_of_earlier_captures_are_on_the_disk(tmp_path: Path) -> None:
    """FR-VER-04: one half has no link any more, the other answers 404."""
    count = 20_000
    crawl, path = offline(tmp_path)

    class Before(Previous):
        def known(self) -> Iterator[tuple[str, str]]:
            return (("page", f"{SITE}/article/{n}/?v={n}") for n in range(count))

    frontier = crawl.frontier = Frontier(path)
    frontier.begin()
    for n in range(0, count, 2):
        url = f"{SITE}/article/{n}/?v={n}"
        frontier.add(url, "page", 1, f"{SITE}/")
        frontier.done(url)
        frontier.add_result(url, "page", 404, 9, "response", "", "text/html", None, None)
    frontier.commit()
    crawl._enqueue(frontier, f"{SITE}/?v=0", "page", 1, f"{SITE}/")  # what is made once

    def ask() -> None:
        absent.learn(path, Before())
        assert crawl._ask_about_known(frontier)
        assert not absent.settle(frontier.db, 0, {"site.test": True})

    assert peak_of(ask) < 2 * MB
    assert frontier.queued() == count // 2 + 1
    assert sum(line["state"] == "gone" for line in absent.saved_lines(path)) == count // 2
    frontier.close()


def test_nfr_perf_06_what_did_not_change_is_on_the_disk(tmp_path: Path) -> None:
    """FR-VER-02, FR-VER-08: the entities of an earlier capture go into the queue without their
    texts, and the index of a chain is joined line by line."""
    count, ids = 4000, [f"cap_01MAVKHWPJVWHCGTQJ210A9SA{letter}" for letter in "ZY"]
    webs = [tmp_path / f"captures/20260101T000000Z-{one}/data/web" for one in ids]
    for web, capture in zip(webs, ids, strict=True):
        (web / "archive").mkdir(parents=True)
        (web / "archive/a.warc.gz").write_bytes(b"")
        mode = "full" if web == webs[0] else "incremental"
        parent = None if web == webs[0] else ids[0]
        about = {"capture_id": capture, "mode": mode, "parent_capture_id": parent}
        (web.parent.parent / "maruvan.json").write_text(json.dumps(about), encoding="utf-8")

    def lines(earlier: bool) -> Iterator[tuple[str, str, dict[str, Any]]]:
        for n in range(count):
            key, ts, data = index_entry(
                url=f"{SITE}/article/{n:05d}/",
                warc_date="2026-01-01T00:00:00Z",
                mime="text/html",
                status=200,
                digest="sha1:X",
                length="9",
                offset=str(n),
                filename="a.warc.gz",
            )
            told = {"earlier": earlier_line(ids[0], [{"timestamp": ts, **data}])}
            yield key, ts, data | (told if earlier else {})

    for web, earlier in zip(webs, (False, True), strict=True):
        WebIndex(web).write(title="", main_page=f"{SITE}/", entries=lines(earlier), pages=[])

    def join() -> None:
        whole = whole_index(webs[1])
        assert whole is not None
        with whole:
            assert whole.write_repeats(lambda _: pytest.fail("nothing repeats")) == {}
            assert sum('"2-a.warc.gz"' in line for line in whole.lines()) == count

    assert peak_of(join) < MB

    class Before(Previous):
        def saved(self, kinds: Any) -> Iterator[tuple[str, dict[str, Any], Any]]:
            for n in range(count):
                url = f"{SITE}/article/{n:05d}/"
                yield ids[0], {"kind": "page", "native_id": url, "text": TEXT + str(n)}, None

    crawl, path = offline(tmp_path)
    Frontier(path).close()
    crawl.ctx.previous = Before()
    assert peak_of(lambda: site_unchanged.load(path, crawl.ctx, None)) < MB


def test_nfr_perf_06_a_long_list_of_start_urls_is_not_kept(tmp_path: Path) -> None:
    lines = "".join(f"{SITE}/article/{n}/?v={n}\n" for n in range(20_000))
    (tmp_path / "seeds.txt").write_text(lines, encoding="utf-8")
    options = {"seeds_file": "seeds.txt", "max_pages": 30_000}
    offline(tmp_path / "warm")
    assert peak_of(lambda: offline(tmp_path, **options)) < MB
    crawl, _ = offline(tmp_path, **options)
    urls = list(crawl.start_urls())
    assert urls[:2] == [f"{SITE}/", f"{SITE}/article/0/?v=0"] and len(urls) == 20_001


def test_fr_crw_11_the_log_names_the_first_start_urls(tmp_path: Path) -> None:
    frontier = Frontier(tmp_path / "frontier.sqlite")
    for n in range(10):
        assert frontier.add_seed(f"{SITE}/{n}")
    assert not frontier.add_seed(f"{SITE}/3")
    assert frontier.seed_note() == ", ".join(f"{SITE}/{n}" for n in range(10))
    frontier.add_seed(f"{SITE}/10")
    frontier.add_seed(f"{SITE}/11")
    assert frontier.seed_note().endswith(f"{SITE}/9 and 2 more")
    frontier.close()


def test_the_index_takes_rows_as_they_come(tmp_path: Path) -> None:
    def entries() -> Iterator[tuple[str, str, dict[str, str]]]:
        yield "test,site)/", "20260101000000", {"url": f"{SITE}/"}
        yield "test,site)/a", "20260101000000", {"url": f"{SITE}/a"}

    page = {"id": "1", "url": f"{SITE}/a", "ts": "2026-01-01T00:00:00Z"}
    pages = [page, {"id": "2", "url": f"{SITE}/", "ts": "2026-01-02T00:00:00Z"}]
    WebIndex(tmp_path).write(
        title="Site", main_page=f"{SITE}/", entries=entries(), pages=iter(pages)
    )
    assert len((tmp_path / "indexes/index.cdxj").read_text().splitlines()) == 2
    package = json.loads((tmp_path / "datapackage.json").read_text(encoding="utf-8"))
    assert package["mainPageDate"] == "2026-01-02T00:00:00Z"


# --- a start that was cut short -------------------------------------------------------------


class Stop(BaseException):
    """Ends a run in the middle, as a kill does."""


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def run(tmp_path: Path, url: str) -> RunResult:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: cut-start\ntitle: Cut start\n'
        f"description: A start that was cut short.\ntarget:\n  url: {url}/var/item?id=0\n"
        "network:\n  per_host_rps: 1000\n"
        "strategy:\n  id: web.site.http\n  options:\n    max_depth: 1\n"
        f"    seeds: ['{url}/var/item?id={{1..3}}']\n",
        encoding="utf-8",
    )
    return run_project(RunRequest(path=path, storage_root=tmp_path / "storage", http_backoff=0))


def saved(result: RunResult) -> set[str]:
    assert result.capture_dir is not None, result.message
    text = (result.capture_dir / "data/web/pages/pages.jsonl").read_text(encoding="utf-8")
    pages = [json.loads(line) for line in text.splitlines()[1:]]
    return {page["url"].rsplit("/", 1)[1] for page in pages}


@pytest.mark.parametrize("place", ["seeds", "sitemaps"])
def test_fr_job_06_a_start_that_was_cut_short_is_finished(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    async def listed(self: Crawl, start: str, end: str) -> AsyncIterator[list[str]]:
        yield [f"{base_url}/var/item?id=7"]
        if cut and place == "sitemaps":
            raise Stop
        yield [f"{base_url}/var/item?id=8"]

    queue = Crawl._queue

    def queue_two(self: Crawl, frontier: Frontier, url: str, *args: Any, **kwargs: Any) -> None:
        if cut and place == "seeds" and frontier.queued() == 2:
            raise Stop
        queue(self, frontier, url, *args, **kwargs)

    cut = True
    monkeypatch.setattr(Crawl, "sitemap_urls", listed)
    monkeypatch.setattr(Crawl, "_queue", queue_two)
    with pytest.raises(Stop):
        run(tmp_path, base_url)
    cut = False
    result = run(tmp_path, base_url)
    assert {f"item?id={n}" for n in (0, 1, 2, 3, 7, 8)} <= saved(result)
