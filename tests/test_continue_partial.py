"""``continue_partial`` of ``web.site.http``: a capture that a limit stopped is continued
by the next one from its WARC files, without downloading them again (FR-JOB-08)."""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import bagit
import pytest
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from http_server import Handler, serve
from maruvan_core.exitcodes import ExitCode
from maruvan_core.package import sha256_file
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.warcread import saved_at, saved_responses, warc_capture_id
from maruvan_strategies import web_site_http
from maruvan_strategies.web_site_http import Crawl

FAST = "network:\n  per_host_rps: 1000\n  per_host_connections: 4\n"
# one worker and no fingerprint check: the order of the crawl is the same in every run
SITE = "    max_query_variants: 3\n    concurrency: 1\n    dupe_detection: false\n"
CONTINUE = "    continue_partial: true\n"


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def project(tmp_path: Path, url: str, options: str) -> Path:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: test-site\ntitle: Test site\n'
        f"description: Continue test.\ntarget:\n  url: {url}\n{FAST}"
        f"strategy:\n  id: web.site.http\n  options:\n{options}",
        encoding="utf-8",
    )
    return path


def run(path: Path, storage: Path, **kwargs: Any) -> RunResult:
    return run_project(RunRequest(path=path, storage_root=storage, http_backoff=0, **kwargs))


def cdxj(capture: Path) -> list[dict[str, Any]]:
    lines = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    return [json.loads(line.split(" ", 2)[2]) for line in lines]


def site_urls(capture: Path, base_url: str) -> set[str]:
    """URLs of the test site in the index, without robots.txt and sitemaps: a capture that
    continues another asks for those again."""
    aux = (f"{base_url}/robots.txt", f"{base_url}/sitemap.xml")
    return {entry["url"] for entry in cdxj(capture) if entry["url"] not in aux}


def entities(capture: Path) -> list[dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def pages(capture: Path) -> list[dict[str, Any]]:
    lines = (capture / "data/web/pages/pages.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines[1:]]


def warcs(capture: Path) -> list[Path]:
    return sorted((capture / "data/web/archive").glob("*.warc.gz"))


def hits(base_url: str, urls: set[str]) -> dict[str, int]:
    """Requests the test server got for each of the URLs."""
    return {url: Handler.hits[url.removeprefix(base_url)] for url in urls}


def check_index(capture: Path) -> None:
    """Every index entry points to the record of its URL, and no record is listed twice."""
    archive = capture / "data/web/archive"
    places = set()
    for entry in cdxj(capture):
        place = (entry["filename"], entry["offset"])
        assert place not in places, entry
        places.add(place)
        with (archive / entry["filename"]).open("rb") as fh:
            fh.seek(int(entry["offset"]))
            record = next(iter(ArchiveIterator(fh)))
            assert record.rec_headers.get_header("WARC-Target-URI") == entry["url"]
            assert record.rec_type in ("response", "revisit")


def test_fr_job_08_continue_partial_takes_saved_responses(tmp_path: Path, base_url: str) -> None:
    whole = run(project(tmp_path, f"{base_url}/site/", SITE), tmp_path / "whole")
    assert whole.exit_code == 0 and whole.capture_dir, whole.message

    storage = tmp_path / "storage"
    first = run(project(tmp_path, f"{base_url}/site/", SITE + "    max_pages: 4\n"), storage)
    assert first.exit_code == ExitCode.PARTIAL and first.capture_dir and first.manifest
    assert first.message and "continue_partial: true" in first.message
    saved = site_urls(first.capture_dir, base_url)
    assert f"{base_url}/site/from-sitemap" in saved  # known from the sitemap only
    before = hits(base_url, saved)

    result = run(project(tmp_path, f"{base_url}/site/", SITE + CONTINUE), storage)
    assert result.exit_code == 0, result.message
    capture, manifest = result.capture_dir, result.manifest
    assert capture and manifest and capture != first.capture_dir
    # nothing that was saved is asked for again
    assert hits(base_url, saved) == before
    # and the capture holds what a crawl without the stop holds
    assert site_urls(capture, base_url) == site_urls(whole.capture_dir, base_url)
    assert {p["url"] for p in pages(capture)} == {p["url"] for p in pages(whole.capture_dir)}
    assert {e["url"] for e in entities(capture)} == {e["url"] for e in entities(whole.capture_dir)}
    assert manifest["status"] == "complete"
    assert manifest["stats"]["pages"] == whole.manifest["stats"]["pages"]  # type: ignore[index]
    assert manifest["parent_capture_id"] == first.manifest["capture_id"]
    assert manifest["coverage"]["continues"]["capture_id"] == first.manifest["capture_id"]
    assert manifest["coverage"]["continues"]["responses"] == len(cdxj(first.capture_dir))
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    bagit.Bag(str(capture)).validate()

    # the WARC file of the earlier capture is in this one as it was, and that capture is whole
    [earlier] = warcs(first.capture_dir)
    copied = capture / "data/web/archive" / earlier.name
    assert sha256_file(copied) == sha256_file(earlier)
    assert len(warcs(capture)) == 2
    bagit.Bag(str(first.capture_dir)).validate()
    artifacts = {a["path"]: a for a in manifest["artifacts"]}
    assert artifacts[f"data/web/archive/{earlier.name}"]["role"] == "warc"
    check_index(capture)

    # pages read back are entities of this capture, first seen in the earlier one
    by_url = {e["url"]: e for e in entities(capture)}
    old, new = by_url[f"{base_url}/site/from-sitemap"], by_url[f"{base_url}/site/page5"]
    assert old["first_seen_capture_id"] == first.manifest["capture_id"]
    assert old["raw_ref"]["capture_id"] == manifest["capture_id"]
    assert old["raw_ref"]["artifact"] == f"data/web/archive/{earlier.name}"
    assert new["first_seen_capture_id"] == manifest["capture_id"]
    assert not list(capture.parent.glob("*.partial"))


def test_fr_job_08_continue_partial_follows_links_of_a_revisit(
    tmp_path: Path, base_url: str
) -> None:
    # /cont/x/twin and /cont/y/twin have one body: the second is a revisit record without
    # a payload, and its relative link is read from the record it refers to
    options = "    scope: prefix\n    use_sitemaps: false\n    concurrency: 1\n"
    options += "    dupe_detection: false\n"
    storage = tmp_path / "storage"
    first = run(project(tmp_path, f"{base_url}/cont/", options + "    max_pages: 3\n"), storage)
    assert first.exit_code == ExitCode.PARTIAL and first.capture_dir
    kinds = {e["url"]: e["mime"] for e in cdxj(first.capture_dir)}
    assert kinds[f"{base_url}/cont/y/twin"] == "warc/revisit"
    twins = {f"{base_url}/cont/", f"{base_url}/cont/x/twin", f"{base_url}/cont/y/twin"}
    before = hits(base_url, twins)

    result = run(project(tmp_path, f"{base_url}/cont/", options + CONTINUE), storage)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert hits(base_url, twins) == before
    found = site_urls(result.capture_dir, base_url)
    assert {f"{base_url}/cont/x/leaf", f"{base_url}/cont/y/leaf"} <= found
    assert {e["url"]: e["mime"] for e in cdxj(result.capture_dir)}[
        f"{base_url}/cont/y/twin"
    ] == "warc/revisit"
    # the revisit read back counts the bytes of its payload, as when it was fetched
    twin = next(e for e in entities(result.capture_dir) if e["url"].endswith("/cont/y/twin"))
    assert twin["title"] == "Twin"
    check_index(result.capture_dir)


def test_fr_job_08_continue_partial_chain(tmp_path: Path, base_url: str) -> None:
    whole = run(project(tmp_path, f"{base_url}/site/", SITE), tmp_path / "whole")
    assert whole.capture_dir
    storage = tmp_path / "storage"
    first = run(project(tmp_path, f"{base_url}/site/", SITE + "    max_pages: 2\n"), storage)
    assert first.exit_code == ExitCode.PARTIAL and first.capture_dir and first.manifest

    options = SITE + CONTINUE + "    max_pages: 5\n"
    second = run(project(tmp_path, f"{base_url}/site/", options), storage)
    assert second.exit_code == ExitCode.PARTIAL and second.capture_dir and second.manifest
    assert second.manifest["stats"]["pages"] == 5
    assert second.manifest["parent_capture_id"] == first.manifest["capture_id"]
    assert second.message and "the next run goes on from this capture" in second.message
    saved = site_urls(second.capture_dir, base_url)
    before = hits(base_url, saved)

    third = run(project(tmp_path, f"{base_url}/site/", SITE + CONTINUE), storage)
    assert third.exit_code == 0 and third.capture_dir and third.manifest, third.message
    assert third.manifest["parent_capture_id"] == second.manifest["capture_id"]
    assert hits(base_url, saved) == before
    assert site_urls(third.capture_dir, base_url) == site_urls(whole.capture_dir, base_url)
    assert len(warcs(third.capture_dir)) == 3
    check_index(third.capture_dir)
    # the first file was written by the first capture, whichever capture holds it now
    assert warc_capture_id(warcs(third.capture_dir)[0]) == first.manifest["capture_id"]


def test_fr_job_08_continue_partial_without_a_capture_to_continue(
    tmp_path: Path, base_url: str
) -> None:
    storage = tmp_path / "storage"
    options = "    scope: prefix\n    use_sitemaps: false\n" + CONTINUE
    first = run(project(tmp_path, f"{base_url}/cont/", options), storage)
    assert first.exit_code == 0 and first.manifest, first.message
    assert first.manifest["parent_capture_id"] is None
    assert "continues" not in first.manifest["coverage"]
    # a complete capture is not continued: the next run is a new capture of the site
    asked = Handler.hits["/cont/"]
    second = run(project(tmp_path, f"{base_url}/cont/", options), storage)
    assert second.exit_code == 0 and second.manifest and second.capture_dir
    assert second.manifest["parent_capture_id"] is None
    assert Handler.hits["/cont/"] == asked + 1
    assert len(warcs(second.capture_dir)) == 1


def test_fr_job_08_continue_partial_needs_a_higher_limit(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    options = SITE + "    max_pages: 3\n"
    first = run(project(tmp_path, f"{base_url}/site/", options), storage)
    assert first.exit_code == ExitCode.PARTIAL and first.capture_dir
    result = run(project(tmp_path, f"{base_url}/site/", options + CONTINUE), storage)
    assert result.exit_code == ExitCode.USAGE
    assert result.message and "raise max_pages" in result.message
    # nothing is left of the run that could not go on
    assert [p.name for p in first.capture_dir.parent.iterdir()] == [first.capture_dir.name]


def test_fr_job_08_continue_partial_another_start_url(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    first = run(project(tmp_path, f"{base_url}/site/", SITE + "    max_pages: 2\n"), storage)
    assert first.exit_code == ExitCode.PARTIAL
    options = "    scope: prefix\n    use_sitemaps: false\n" + CONTINUE
    result = run(project(tmp_path, f"{base_url}/cont/", options), storage, force=True)
    assert result.exit_code == 0 and result.manifest and result.capture_dir, result.message
    assert result.manifest["parent_capture_id"] is None
    assert len(warcs(result.capture_dir)) == 1


def test_fr_job_08_dry_run_names_the_capture_to_continue(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    first = run(project(tmp_path, f"{base_url}/site/", SITE + "    max_pages: 3\n"), storage)
    assert first.exit_code == ExitCode.PARTIAL and first.capture_dir and first.manifest
    plan = run(project(tmp_path, f"{base_url}/site/", SITE + CONTINUE), storage, dry_run=True).plan
    assert plan and plan["continues"] == {
        "capture_id": first.manifest["capture_id"],
        "pages": 3,
        "bytes": first.manifest["stats"]["bytes"],
        "stopped_by": "max_pages",
        "queued_left": first.manifest["coverage"]["queued_left"],
    }
    assert not [w for w in plan["warnings"] if "continue_partial" in w]
    # the limit that stopped the capture has to be raised: the dry run says so
    same = SITE + CONTINUE + "    max_pages: 3\n"
    plan = run(project(tmp_path, f"{base_url}/site/", same), storage, dry_run=True).plan
    assert plan and [w for w in plan["warnings"] if "raise max_pages" in w]
    plan = run(project(tmp_path, f"{base_url}/site/", SITE), storage, dry_run=True).plan
    assert plan and "continues" not in plan
    assert [p.name for p in first.capture_dir.parent.iterdir()] == [first.capture_dir.name]


class Stop(BaseException):
    """Stands for Ctrl+C in the middle of reading the earlier capture back."""


def test_fr_job_08_interrupted_reading_goes_on(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = run(project(tmp_path, f"{base_url}/site/", SITE), tmp_path / "whole")
    assert whole.capture_dir
    storage = tmp_path / "storage"
    first = run(project(tmp_path, f"{base_url}/site/", SITE + "    max_pages: 6\n"), storage)
    assert first.exit_code == ExitCode.PARTIAL and first.capture_dir and first.manifest
    saved = site_urls(first.capture_dir, base_url)
    before = hits(base_url, saved)

    monkeypatch.setattr(web_site_http, "REPLAY_BATCH", 3)
    take, taken = Crawl._take, [0]

    def stop_after_a_while(self: Crawl, *args: Any) -> None:
        taken[0] += 1
        if taken[0] == 8:  # two batches are on the disk, the third is not
            raise Stop
        take(self, *args)

    monkeypatch.setattr(Crawl, "_take", stop_after_a_while)
    path = project(tmp_path, f"{base_url}/site/", SITE + CONTINUE)
    with pytest.raises(Stop):
        run(path, storage)
    [partial] = first.capture_dir.parent.glob("*.partial")
    assert (partial / "data/web/archive" / warcs(first.capture_dir)[0].name).exists()

    monkeypatch.setattr(Crawl, "_take", take)
    result = run(path, storage)
    assert result.exit_code == 0 and result.capture_dir and result.manifest, result.message
    assert result.capture_dir.name == partial.name.removesuffix(".partial")
    assert hits(base_url, saved) == before

    def no_trap(urls: set[str]) -> set[str]:
        # the guard against query traps counts in memory: as after any resume, the run
        # that goes on lets another /site/calendar?day=N through
        return {url for url in urls if "/site/calendar" not in url}

    found = site_urls(result.capture_dir, base_url)
    assert no_trap(found) == no_trap(site_urls(whole.capture_dir, base_url))
    assert no_trap({p["url"] for p in pages(result.capture_dir)}) == no_trap(
        {p["url"] for p in pages(whole.capture_dir)}
    )
    assert result.manifest["parent_capture_id"] == first.manifest["capture_id"]
    assert result.manifest["coverage"]["continues"]["responses"] == len(cdxj(first.capture_dir))
    check_index(result.capture_dir)


def test_saved_responses_reads_records_back(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/site/", SITE), tmp_path / "storage")
    assert result.capture_dir and result.manifest
    [warc] = warcs(result.capture_dir)
    index = {(e["filename"], int(e["offset"])): e for e in cdxj(result.capture_dir)}
    tmp = tmp_path / "bodies"
    tmp.mkdir()
    read = list(saved_responses(warc, tmp))
    assert {(s.file, s.offset) for s in read} == set(index)
    for saved in read:
        entry = index[(saved.file, saved.offset)]
        assert saved.captured.url == entry["url"]
        assert str(saved.captured.status) == entry["status"]
        assert str(saved.length) == entry["length"]
        assert saved.digest == entry["digest"]
        assert saved.capture_id == result.manifest["capture_id"]
        assert saved.captured.size == saved.captured.body_path.stat().st_size
    home = next(s for s in read if s.captured.url == f"{base_url}/site/")
    assert "Главная страница" in home.captured.body_path.read_text(encoding="utf-8")
    assert home.captured.mime == "text/html" and home.captured.ip == "127.0.0.1"
    revisit = next(s for s in read if s.record_type == "revisit")
    assert revisit.captured.size == 0

    # reading goes on from the end of a record, and one record is read by its offset
    middle = read[len(read) // 2]
    rest = list(saved_responses(warc, tmp, start=middle.end))
    assert [s.offset for s in rest] == [s.offset for s in read[len(read) // 2 + 1 :]]
    assert rest[0].capture_id == result.manifest["capture_id"]
    again = saved_at(warc, middle.offset, tmp)
    assert again is not None and again.captured.sha256 == middle.captured.sha256
    assert saved_at(warc, middle.offset + 1, tmp) is None
    for saved in [*read, *rest, again]:
        saved.captured.body_path.unlink()
    assert not list(tmp.iterdir())
