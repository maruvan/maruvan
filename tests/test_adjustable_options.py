"""Options an interrupted capture takes a new value of (FR-JOB-17), and the trap guard of
``web.site.http``: it counts the URLs of a path, not the links to them, and a resumed
capture queues the URLs it skipped when ``max_query_variants`` has room for them."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import BaseModel

from databases import database
from http_server import Handler, serve
from maruvan_core.context import JobContext
from maruvan_core.describe import describe
from maruvan_core.events import Emitter
from maruvan_core.http import HttpSession
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import ResourceCandidate, adjustable_options_of
from maruvan_core.registry import discover_strategies
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies.web_site_http import (
    QUERY_TRAP,
    Crawl,
    Frontier,
    WebSiteHttp,
    WebSiteHttpOptions,
)

FAST = "network:\n  per_host_rps: 1000\n  per_host_connections: 4\n"
# one worker, pages in the order they were found: every run crawls in the same order;
# the sitemap of the test server lists the pages of another test site
ONE = "    concurrency: 1\n    priority: [page]\n    use_sitemaps: false\n"
LOW = ONE + "    max_query_variants: 2\n"


class Stop(BaseException):
    """Ends a run in the middle, as a kill does."""


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def project(tmp_path: Path, url: str, options: str = LOW) -> Path:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: one-script\ntitle: One script\n'
        f"description: Pages of one script.\ntarget:\n  url: {url}/var/\n{FAST}"
        f"strategy:\n  id: web.site.http\n  options:\n{options}",
        encoding="utf-8",
    )
    return path


def run(path: Path, storage: Path, **kwargs: Any) -> RunResult:
    return run_project(RunRequest(path=path, storage_root=storage, http_backoff=0, **kwargs))


def messages(events: list[dict[str, Any]]) -> list[str]:
    return [str(event.get("message")) for event in events if event["event"] == "log"]


def items(capture: Path) -> list[int]:
    """The ``item?id=N`` pages a capture has saved."""
    lines = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    urls = {json.loads(line.split(" ", 2)[2])["url"] for line in lines}
    return sorted(int(url.rsplit("=", 1)[1]) for url in urls if "/var/item?id=" in url)


def trapped(capture: Path) -> list[int]:
    """The ``item?id=N`` pages the trap guard skipped, from ``logs/skipped.tsv``."""
    rows = (capture / "data/web/logs/skipped.tsv").read_text(encoding="utf-8").splitlines()
    cells = [row.split("\t") for row in rows]
    return sorted(int(row[1].rsplit("=", 1)[1]) for row in cells if row[-1] == QUERY_TRAP)


def skipped_in_queue(partial: Path) -> list[int]:
    with database(partial / ".tmp/frontier.sqlite") as db:
        rows = db.execute(
            "SELECT url FROM urls WHERE state = 'skipped' AND reason = ?", (QUERY_TRAP,)
        ).fetchall()
    return sorted(int(str(row[0]).rsplit("=", 1)[1]) for row in rows)


def partials(storage: Path, suffix: str = "partial") -> list[Path]:
    return sorted(storage.glob(f"collections/*/projects/*/captures/*.{suffix}"))


def stop_at_the_last_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """The run ends when the response of /var/c.htm is in the WARC file, before its links
    are looked at: the pages found before it are finished."""
    follow = Crawl._follow

    def stopping(self: Crawl, frontier: Any, item: Any, *args: Any) -> None:
        if item.url.endswith("/var/c.htm"):
            raise Stop
        follow(self, frontier, item, *args)

    monkeypatch.setattr(Crawl, "_follow", stopping)


def interrupted(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch, options: str = LOW
) -> tuple[Path, Path, Path]:
    """A capture of /var/ that stopped at its last page: the project file, the storage
    and the folder of the capture."""
    Handler.hits.clear()
    path, storage = project(tmp_path, base_url, options), tmp_path / "storage"
    with monkeypatch.context() as patch:
        stop_at_the_last_page(patch)
        with pytest.raises(Stop):
            run(path, storage)
    [partial] = partials(storage)
    return path, storage, partial


def test_trap_guard_counts_urls_not_links(tmp_path: Path, base_url: str) -> None:
    Handler.hits.clear()
    events: list[dict[str, Any]] = []
    path = project(tmp_path, base_url, ONE + "    max_query_variants: 3\n")
    result = run(path, tmp_path / "storage", events=Emitter(events.append))
    assert result.capture_dir, result.message
    # the start page links to item 1 six times: that is one URL of the three
    assert items(result.capture_dir) == [1, 2, 3]
    assert trapped(result.capture_dir) == [4, 5, 6, 7, 8]
    notes = [text for text in messages(events) if text.startswith("trap guard:")]
    assert len(notes) == 1, notes
    assert f"3 URLs of {base_url}/var/item with different queries are taken" in notes[0]
    assert "raise max_query_variants" in notes[0]


@pytest.mark.parametrize("earlier_version", [False, True])
def test_fr_job_17_resume_takes_a_higher_trap_limit(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch, earlier_version: bool
) -> None:
    path, storage, partial = interrupted(tmp_path, base_url, monkeypatch)
    assert skipped_in_queue(partial) == [3, 4, 5, 6, 7]
    if earlier_version:
        # a resume of an earlier version gave a class to the URLs it had skipped
        with database(partial / ".tmp/frontier.sqlite") as db:
            db.execute("UPDATE urls SET cls = 'page' WHERE state = 'skipped'")

    project(tmp_path, base_url, ONE + "    max_query_variants: 6\n")
    events: list[dict[str, Any]] = []
    result = run(path, storage, events=Emitter(events.append))
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.name.removesuffix(".partial")
    assert not partials(storage, "abandoned")
    texts = messages(events)
    changed = "options changed since the capture was interrupted: max_query_variants 2 -> 6"
    assert changed in texts
    queued = "trap guard: 4 URLs skipped as query variants are queued now (max_query_variants 6)"
    assert queued in texts
    # as a crawl with the limit 6 from its start: item 7 is the seventh URL, item 8 the next
    assert items(result.capture_dir) == [1, 2, 3, 4, 5, 6]
    assert trapped(result.capture_dir) == [7, 8]
    for n in range(1, 7):
        assert Handler.hits[f"/var/item?id={n}"] == 1, n
    assert Handler.hits["/var/"] == 1 and Handler.hits["/var/b.htm"] == 1
    assert result.manifest is not None
    assert result.manifest["strategy"]["options"]["max_query_variants"] == 6


def test_fr_job_17_uninterrupted_crawl_with_the_limit_saves_the_same(
    tmp_path: Path, base_url: str
) -> None:
    path = project(tmp_path, base_url, ONE + "    max_query_variants: 6\n")
    result = run(path, tmp_path / "storage")
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert items(result.capture_dir) == [1, 2, 3, 4, 5, 6]
    assert trapped(result.capture_dir) == [7, 8]


def test_fr_job_17_resume_under_the_same_limit_takes_no_more(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, storage, partial = interrupted(tmp_path, base_url, monkeypatch)
    events: list[dict[str, Any]] = []
    result = run(path, storage, events=Emitter(events.append))
    assert result.capture_dir, result.message
    assert result.capture_dir.name == partial.name.removesuffix(".partial")
    # the count is of the queue, so a new run does not start it again: item 8, found
    # after the restart, is skipped as the others are
    assert items(result.capture_dir) == [1, 2]
    assert trapped(result.capture_dir) == [3, 4, 5, 6, 7, 8]
    texts = messages(events)
    assert not any("queued now" in text or "options changed" in text for text in texts)


def test_fr_job_17_new_values_are_kept_for_the_next_resume(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, storage, partial = interrupted(tmp_path, base_url, monkeypatch)
    higher = ONE + "    max_query_variants: 6\n    max_duration: 2h\n    max_bytes: 1GB\n"
    project(tmp_path, base_url, higher.replace("concurrency: 1", "concurrency: 2"))
    events: list[dict[str, Any]] = []
    with monkeypatch.context() as patch:
        stop_at_the_last_page(patch)
        with pytest.raises(Stop):
            run(path, storage, events=Emitter(events.append))
    assert partials(storage) == [partial] and not partials(storage, "abandoned")
    [changed] = [text for text in messages(events) if text.startswith("options changed")]
    for part in (
        "concurrency 1 -> 2",
        'max_duration "12h" -> "2h"',
        "max_bytes 5000000000 -> 1000000000",
        "max_query_variants 2 -> 6",
    ):
        assert part in changed, changed
    state = json.loads((partial / "maruvan-resume.json").read_text(encoding="utf-8"))
    assert state["options"]["max_query_variants"] == 6
    assert state["options"]["concurrency"] == 2

    events.clear()
    result = run(path, storage, events=Emitter(events.append))
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.name.removesuffix(".partial")
    assert not any(text.startswith("options changed") for text in messages(events))
    assert items(result.capture_dir) == [1, 2, 3, 4, 5, 6]
    assert result.manifest is not None
    options = result.manifest["strategy"]["options"]
    assert (options["concurrency"], options["max_duration"]) == (2, "2h")


def test_fr_job_17_another_option_starts_a_new_capture(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, storage, partial = interrupted(tmp_path, base_url, monkeypatch)
    project(tmp_path, base_url, LOW + "    max_depth: 3\n")
    result = run(path, storage)
    assert result.capture_dir, result.message
    assert result.capture_dir.name != partial.name.removesuffix(".partial")
    [abandoned] = partials(storage, "abandoned")
    assert abandoned.name == partial.name.removesuffix(".partial") + ".abandoned"


def offline(tmp_path: Path, limit: int) -> tuple[Crawl, Frontier]:
    """A crawl of http://site.test/ that requests nothing, and its queue."""
    package = PackageWriter(tmp_path / "captures" / "20260101T000000Z-cap_TEST")
    ctx = JobContext("prj", "cap", HttpSession(user_agent="t"), Emitter(), package=package)
    candidate = ResourceCandidate(
        candidate_id="cnd",
        resource_type="website",
        scope="site",
        canonical_url="http://site.test/",
        confidence=1.0,
        attributes={},
    )
    crawl = Crawl(ctx, candidate, WebSiteHttpOptions(max_query_variants=limit))
    return crawl, Frontier(package.tmp / "frontier.sqlite")


def test_trap_guard_counts_what_an_outage_leaves_for_the_next_run(tmp_path: Path) -> None:
    crawl, frontier = offline(tmp_path, 2)
    crawl._enqueue(frontier, "http://site.test/item?id=1", "page", 1, None)
    crawl.dead_hosts.add("site.test")  # FR-CRW-09: the host stopped answering
    for n in (1, 2, 3, 4):
        crawl._enqueue(frontier, f"http://site.test/item?id={n}", "page", 1, None)
    crawl._enqueue(frontier, "http://site.test/page", "page", 1, None)
    assert frontier.skipped() == {"host_unreachable": 2, QUERY_TRAP: 2}
    frontier.close()

    # the next run queues what the outage left: with item 1 that is the two URLs of the limit
    crawl, frontier = offline(tmp_path, 2)
    frontier.rerank(None)
    crawl._retake(frontier)
    assert frontier.skipped() == {QUERY_TRAP: 2}
    frontier.close()

    crawl, frontier = offline(tmp_path, 3)
    frontier.rerank(None)
    crawl._retake(frontier)
    assert list(frontier.skipped_for(QUERY_TRAP)) == [("http://site.test/item?id=4", "page")]
    item = frontier.find("http://site.test/item?id=3")
    assert item is not None and item[1] == "queued"
    frontier.close()


def test_fr_job_17_declared_options_are_options_of_resumable_strategies() -> None:
    assert adjustable_options_of(WebSiteHttp) == {
        "concurrency",
        "max_bytes",
        "max_duration",
        "max_query_variants",
    }
    for entry in discover_strategies():
        cls = entry.strategy
        declared = set(getattr(cls, "adjustable_options", ()) or ())
        assert declared <= set(cls.Options.model_fields), cls.id
        assert not declared or "resumable" in cls.capabilities, cls.id


def test_fr_job_17_a_name_that_is_no_option_is_left_out() -> None:
    class FileOptions(BaseModel):
        max_files: int = 10

    class Declares:
        Options: ClassVar[type[BaseModel]] = FileOptions
        adjustable_options: ClassVar[frozenset[str]] = frozenset({"max_files", "max_pages"})

    class Silent:
        Options: ClassVar[type[BaseModel]] = FileOptions

    assert adjustable_options_of(Declares) == {"max_files"}
    assert adjustable_options_of(Silent) == frozenset()


def test_fr_job_17_describe_lists_the_adjustable_options() -> None:
    strategies = {s["id"]: s for s in describe()["strategies"]}
    assert strategies["web.site.http"]["adjustable_options"] == [
        "concurrency",
        "max_bytes",
        "max_duration",
        "max_query_variants",
    ]
    assert strategies["file.http"]["adjustable_options"] == []
