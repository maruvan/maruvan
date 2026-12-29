"""A source that answers 4xx in the middle, or when a capture is resumed, does not make Maruvan
delete what is saved (FR-JOB-06, FR-JOB-07)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from http_server import RANGE_BODY, Handler, RangeRule, serve
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.runner import RunRequest, RunResult, run_project
from refusing import FILES, PAGES, STATUSES, Gate, captures, gate_for, goes_on
from wikis_fixture import Confluence, DokuWiki, MediaWiki, Wiki, WikiJs, XWiki

WIKIS = (MediaWiki, DokuWiki, Confluence, XWiki, WikiJs)


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> Gate:
    return gate_for(monkeypatch)


# --- wikis --------------------------------------------------------------------------------


@pytest.fixture(params=WIKIS, ids=lambda one: one.__name__)
def wiki(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate: Gate
) -> Iterator[Wiki]:
    source: Wiki = request.param(tmp_path)
    with source.serve(monkeypatch):
        source.put(PAGES, FILES)
        yield source


def pages_begin(wiki: Wiki, gate: Gate, tmp_path: Path) -> int:
    """The request that names the first page."""
    storage, wiki.storage = wiki.storage, tmp_path / "another"
    assert wiki.run().exit_code == 0
    wiki.storage = storage
    assert 1 < gate.found < gate.count
    return gate.found


@pytest.mark.parametrize("status", STATUSES)
def test_fr_job_07_a_wiki_that_refuses_in_the_middle(
    tmp_path: Path, wiki: Wiki, gate: Gate, status: int
) -> None:
    """A list ends the run, and the pages that were found stay. Wiki.js has all pages in one list:
    each of them is refused first, and the next run asks for them again."""
    gate.status, first = status, pages_begin(wiki, gate, tmp_path)
    gate.open(refuse=first + 1)
    result = wiki.run()
    assert result.exit_code in STATUSES[status], result.message
    [kept] = captures(wiki.storage)
    if isinstance(wiki, WikiJs) and status in (401, 403):  # a guest may read no page: that is all
        assert result.capture_dir == kept
        return
    assert kept.name.endswith(".partial")
    goes_on(wiki, gate, kept)


def test_fr_job_07_a_wiki_that_refuses_before_its_first_page(
    tmp_path: Path, wiki: Wiki, gate: Gate
) -> None:
    """There is nothing to continue: no capture is left."""
    first = pages_begin(wiki, gate, tmp_path)
    for number in range(1, first + 1):
        gate.open(refuse=number)
        assert wiki.run().exit_code in (ExitCode.UNAVAILABLE, ExitCode.USAGE)
        assert not captures(wiki.storage), number


def test_fr_job_06_a_wiki_that_is_gone_at_a_resume(tmp_path: Path, wiki: Wiki, gate: Gate) -> None:
    """The capture may be the only copy, so no number of runs deletes it."""
    first = pages_begin(wiki, gate, tmp_path)
    gate.open(stop=first + 1)
    with pytest.raises(KeyboardInterrupt):
        wiki.run()
    [kept] = captures(wiki.storage)
    for _ in range(2):
        gate.open(refuse=1)
        assert wiki.run().exit_code == ExitCode.UNAVAILABLE
        assert captures(wiki.storage) == [kept]
    goes_on(wiki, gate, kept)


# --- one file -----------------------------------------------------------------------------


@pytest.fixture
def download(tmp_path: Path) -> Iterator[tuple[RangeRule, Callable[[], RunResult]]]:
    """A file whose connection breaks off at byte 1,000,000, and the run that saves it."""
    rule = Handler.range_rules["refused"] = RangeRule(drop_at=1_000_000)
    project = tmp_path / "file.yaml"

    def run() -> RunResult:
        return run_project(
            RunRequest(
                path=project,
                storage_root=tmp_path / "storage",
                events=Emitter(None),
                http_backoff=0.0,
                http_retries=1,
            )
        )

    with serve() as url:
        project.write_text(
            'maruvan: "1.0"\nkind: project\nname: file\ntitle: File\ndescription: A file.\n'
            f"target:\n  url: {url}/range/refused/data.bin\n  type: file\n"
            "strategy:\n  id: file.http\n",
            encoding="utf-8",
        )
        yield rule, run


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("resumed", [False, True], ids=["in_the_run", "at_a_resume"])
def test_fr_job_06_a_download_that_is_refused_keeps_its_part(
    tmp_path: Path,
    gate: Gate,
    download: tuple[RangeRule, Callable[[], RunResult]],
    status: int,
    resumed: bool,
) -> None:
    """Whether the server refuses the rest at once or when the next run asks for it."""
    rule, run = download
    gate.status = status
    if resumed:
        assert run().exit_code == ExitCode.ERROR
    gate.open(refuse=1 if resumed else 2)
    result = run()
    assert result.exit_code in STATUSES[status], result.message
    [kept] = captures(tmp_path / "storage")
    assert (kept / ".tmp" / "file.http" / "body.part").stat().st_size == 1_000_000

    rule.drop_at = None
    rule.seen.clear()
    gate.open()
    result = run()
    assert result.exit_code == 0, result.message
    assert result.capture_dir == kept.with_suffix("")
    assert (result.capture_dir / "data" / "files" / "data.bin").read_bytes() == RANGE_BODY
    assert [seen["range"] for seen in rule.seen] == ["bytes=1000000-"]
