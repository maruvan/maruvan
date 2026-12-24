"""A crawl that is killed and started again saves the same URLs as one that is not (AC-04).

The reference is the site itself (``crawl_site.py``). The first test kills the real command
with ``kill -9`` again and again, from the first request to the checksums of the finished
package. The others stop it between two steps of the code, where a kill hits rarely.
"""

from __future__ import annotations

import gzip
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import bagit
import pytest
from warcio.archiveiterator import ArchiveIterator

from capture_contract import check_capture
from crawl_site import QUERY_VARIANTS, CrawlSite
from maruvan_core.export import capture_dirs, capture_summary
from maruvan_core.package import RESUME_FILE, TMP_DIR
from maruvan_core.storage import Storage
from maruvan_core.verify import all_captures

REPEATED_AT_MOST = 500
"""AC-04: how many URLs a resumed crawl may download again."""
CONCURRENCY = 8
RESTART = {"/robots.txt", "/sitemaps.xml", "/sitemap-0.xml", "/sitemap-1.xml", "/sitemap.xml"}
"""Asked outside the queue: again when a crawl starts, robots.txt in every run."""

KILLED = """
import importlib, os, sys
place, number, *arguments = sys.argv[1:]
module, _, name = place.partition(":")
owner = importlib.import_module(module)
*parents, name = name.split(".")
for parent in parents:
    owner = getattr(owner, parent)
original, calls = getattr(owner, name), 0

def call(*args, **kwargs):
    global calls
    calls += 1
    if calls == int(number):
        os._exit(137)  # nothing is cleaned up and no buffer is written, as after kill -9
    return original(*args, **kwargs)

setattr(owner, name, call)
sys.argv = ["maruvan", *arguments]
from maruvan_cli.app import main
main()
"""
"""``maruvan`` that dies right before the call NUMBER of the function ``module:name``."""


class Crawl:
    """``maruvan run`` of one project, each time as a process of its own."""

    def __init__(self, tmp_path: Path, site: CrawlSite) -> None:
        self.site = site
        self.storage = tmp_path / "storage"
        self.project = tmp_path / "site.yaml"
        self.write_project()
        self.arguments = ["run", str(self.project), "--storage", str(self.storage)]
        self.captures = Storage(self.storage).project_dir("default", "killed") / "captures"

    def write_project(self, more: str = "") -> None:
        site = self.site
        self.project.write_text(
            'maruvan: "1.0"\nkind: project\nname: killed\ntitle: Killed\n'
            f"description: A crawl that is killed.\ntarget:\n  url: {site.url}/\n"
            f"network:\n  per_host_rps: 1000\n  per_host_connections: {CONCURRENCY}\n"
            f"strategy:\n  id: web.site.http\n  options:\n    concurrency: {CONCURRENCY}\n"
            f"    max_query_variants: {QUERY_VARIANTS}\n{more}",
            encoding="utf-8",
        )

    def _start(self, *command: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, *command, *self.arguments],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )

    def kill_at_request(self, number: int) -> None:
        """Kill the command while the site has not answered this request yet."""
        self.site.hold(number)
        process = self._start("-m", "maruvan_cli")
        reached = self.site.reached.wait(60)
        process.kill()
        _, said = process.communicate(timeout=30)
        self.site.release.set()
        assert reached, said

    def kill_before(self, place: str, number: int) -> None:
        process = self._start("-c", KILLED, place, str(number))
        _, said = process.communicate(timeout=60)
        assert process.returncode == 137, f"{place} was not called {number} times: {said}"

    def finish(self) -> Path:
        process = self._start("-m", "maruvan_cli")
        _, said = process.communicate(timeout=120)
        assert process.returncode == 0, said
        [capture] = self.captures.iterdir()  # no folder of a crawl that was given up
        assert not capture.suffix, capture.name
        return capture


def rows(path: Path) -> list[dict[str, Any]]:
    data = path.read_bytes()
    text = (gzip.decompress(data) if path.suffix == ".gz" else data).decode("utf-8")
    return [json.loads(line) for line in text.split("\n") if line]


def check_saved(capture: Path, site: CrawlSite) -> None:
    """The capture has the URLs of the site: in the index, in the WARC files, in the list of
    pages, among the entities and in the logs."""
    bagit.Bag(str(capture)).validate()
    check_capture(capture)
    web = capture / "data/web"
    records: dict[tuple[str, int], str] = {}
    for warc in sorted((web / "archive").glob("*.warc.gz")):
        with warc.open("rb") as fh:
            iterator = ArchiveIterator(fh)
            for record in iterator:
                record.content_stream().read()
                if record.rec_type in ("response", "revisit"):
                    place = (warc.name, iterator.get_record_offset())
                    records[place] = record.rec_headers.get_header("WARC-Target-URI")

    lines = (web / "indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    index = [json.loads(line.split(" ", 2)[2]) for line in lines]
    for entry in index:
        assert records[entry["filename"], int(entry["offset"])] == entry["url"]
    origin = site.url
    assert {e["url"].removeprefix(origin): int(e["status"]) for e in index} == site.saved
    # what the queue gave is saved once, however often the crawl was killed
    times = Counter(e["url"].removeprefix(origin) for e in index)
    assert {path for path, count in times.items() if count > 1} <= RESTART

    pages = [row["url"].removeprefix(origin) for row in rows(web / "pages/pages.jsonl")[1:]]
    assert sorted(pages) == sorted(site.pages)
    entities = rows(capture / "data/normalized/entities.jsonl.gz")
    for kind, expected in (("page", site.pages), ("file", site.documents)):
        saved = [e["url"].removeprefix(origin) for e in entities if e["kind"] == kind]
        assert sorted(saved) == sorted(expected)
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "complete"
    counts = {"page": len(site.pages), "file": len(site.documents)}
    assert manifest["stats"]["entities"] == counts

    log = (web / "logs/skipped.tsv").read_text(encoding="utf-8").splitlines()
    skipped = [line.split("\t") for line in log]
    names = skipped[0]
    found = {row[names.index("url")]: row[names.index("reason")] for row in skipped[1:]}
    assert {url.removeprefix(origin): reason for url, reason in found.items()} == site.skipped


def test_ac_04_a_crawl_killed_again_and_again_saves_every_url(tmp_path: Path) -> None:
    with CrawlSite(sections=12, articles=40, listed=60) as site:
        crawl = Crawl(tmp_path, site)
        total = len(site.saved)
        assert total > 2 * REPEATED_AT_MOST  # starting over would not pass
        # the first request, a sitemap, then all over the crawl, up to its last URLs
        kills = [1, 6, 30, total // 4, total // 2, total - 40]
        for number in kills:
            crawl.kill_at_request(number)
        # the crawl is over: only the package is not finished
        crawl.kill_before("maruvan_core.package:Artifact", 2)
        saved = site.requests.total()
        capture = crawl.finish()
        assert site.requests.total() == saved, "the site was asked again after the crawl"
        check_saved(capture, site)
        repeated = site.repeated()
        assert sum(repeated.values()) <= REPEATED_AT_MOST
        # only what was on its way when the process died, and what a start asks for
        again = sum(count for path, count in repeated.items() if path not in RESTART)
        assert again <= CONCURRENCY * len(kills), repeated


CRAWL, CORE = "maruvan_strategies.web_site_http", "maruvan_core"


@pytest.mark.parametrize(
    ("place", "number"),
    [
        (f"{CORE}.warc:WarcRecorder._write_request", 12),  # a response without its request
        (f"{CRAWL}:Frontier.add_cdx", 12),  # in the WARC file, not in the index
        (f"{CRAWL}:Frontier.add_result", 12),
        (f"{CRAWL}:Frontier.add_page", 5),
        (f"{CRAWL}:Frontier.add_entity", 5),
        (f"{CRAWL}:Frontier.add_document", 2),
        (f"{CRAWL}:Frontier.add", 30),  # among the links of a page
        (f"{CRAWL}:Frontier.done", 12),
        (f"{CRAWL}:write_logs", 1),
        (f"{CORE}.web:WebIndex.write", 1),
        (f"{CORE}.runner:_write_entities", 1),
        (f"{CORE}.package:PackageWriter.finalize", 1),
        (f"{CORE}.package:Artifact", 3),  # among the checksums
        (f"{CORE}.package:sync_tree", 1),
    ],
)
def test_fr_job_06_a_kill_between_two_steps_loses_and_doubles_nothing(
    tmp_path: Path, place: str, number: int
) -> None:
    with CrawlSite(sections=2, articles=4, listed=4) as site:
        crawl = Crawl(tmp_path, site)
        crawl.kill_before(place, number)
        check_saved(crawl.finish(), site)


def test_ac_04_the_reference_is_what_an_undisturbed_crawl_saves(tmp_path: Path) -> None:
    with CrawlSite(sections=3, articles=12, listed=10) as site:
        check_saved(Crawl(tmp_path, site).finish(), site)
        assert not site.repeated()


def test_ac_04_a_capture_that_was_not_closed_is_not_taken_for_a_finished_one(
    tmp_path: Path,
) -> None:
    with CrawlSite(sections=1, articles=2, listed=2) as site:
        crawl = Crawl(tmp_path, site)
        crawl.kill_before(f"{CORE}.package:sync_tree", 1)  # its manifest is written already
        [partial] = crawl.captures.iterdir()
        assert (partial / "maruvan.json").is_file()
        assert capture_summary(partial)["status"] == "interrupted"
        assert capture_dirs(crawl.captures.parent) == []
        assert list(all_captures(Storage(crawl.storage))) == []
        capture = crawl.finish()
        assert capture_dirs(crawl.captures.parent) == [capture]


def test_ac_04_the_next_run_clears_what_a_kill_left_in_a_finished_capture(tmp_path: Path) -> None:
    with CrawlSite(sections=1, articles=2, listed=2) as site:
        crawl = Crawl(tmp_path, site)
        crawl.kill_before(f"{CORE}.package:clear_state", 1)
        [first] = crawl.captures.iterdir()
        assert not first.suffix
        check_saved(first, site)  # complete, only the state of the crawl is still there
        assert (first / RESUME_FILE).exists() and (first / TMP_DIR).exists()
        subprocess.run([sys.executable, "-m", "maruvan_cli", *crawl.arguments], check=True)
        again, second = sorted(crawl.captures.iterdir())
        assert again == first and second != first
        for capture in (first, second):
            assert not (capture / RESUME_FILE).exists() and not (capture / TMP_DIR).exists()


def test_fr_job_17_a_higher_limit_goes_on_with_a_crawl_that_was_not_closed(tmp_path: Path) -> None:
    with CrawlSite(sections=2, articles=4, listed=4) as site:
        crawl = Crawl(tmp_path, site)
        crawl.write_project("    max_bytes: 5000\n")
        crawl.kill_before(f"{CORE}.package:Artifact", 1)
        assert site.requests.total() < len(site.saved)
        crawl.write_project("    max_bytes: 50MB\n")
        check_saved(crawl.finish(), site)


def test_fr_job_06_an_unregistered_run_keeps_its_project_id(tmp_path: Path) -> None:
    with CrawlSite(sections=1, articles=2, listed=2) as site:
        crawl = Crawl(tmp_path, site)
        crawl.captures = tmp_path / "out"
        crawl.arguments = ["run", str(crawl.project), "--no-register", "--output"]
        crawl.arguments.append(str(crawl.captures))
        crawl.kill_before(f"{CRAWL}:Frontier.done", 5)
        check_saved(crawl.finish(), site)  # entities and manifest name one project
