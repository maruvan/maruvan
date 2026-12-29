"""One list that a wiki keeps closed does not end every run: the capture has the rest of the wiki
and names the list (FR-JOB-06, FR-JOB-07)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import bagit
import pytest

from maruvan_core.exitcodes import ExitCode
from refusing import FILES, PAGES, STATUSES, Gate, captures, gate_for, goes_on
from wikis_fixture import Confluence, ConfluenceCloud, DokuWiki, MediaWiki, Wiki, WikiJs, XWiki

CLOSED = {  # the space "talk" in the address of its list, and how the capture names that list
    MediaWiki: ("apnamespace=1", ["namespace 1"]),
    DokuWiki: ("idx=talk", ["namespace talk"]),
    Confluence: ("spaceKey=talk", ["space talk: pages", "space talk: blogposts"]),
    ConfluenceCloud: ("/spaces/2/", ["space talk: pages", "space talk: blogposts"]),
}


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> Gate:
    return gate_for(monkeypatch)


@pytest.fixture(params=CLOSED, ids=lambda one: one.__name__)
def spaced(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate: Gate
) -> Iterator[Wiki]:
    """A wiki with spaces, each with a list of its own."""
    source: Wiki = request.param(tmp_path)
    with source.serve(monkeypatch):
        source.put(PAGES, FILES)
        yield source


def left_out(wiki: Wiki) -> list[str]:
    """The lists that the last capture says it did not get."""
    coverage = wiki.manifest["coverage"]
    assert coverage["complete"] is False and coverage["stopped_by"] is None
    assert all(one["reason"] for one in coverage["failed_lists"])
    return [one["list"] for one in coverage["failed_lists"]]


@pytest.mark.parametrize("status", STATUSES)
def test_fr_job_07_a_space_that_stays_closed_ends_no_run(
    spaced: Wiki, gate: Gate, status: int
) -> None:
    """The capture has the rest and says what is missing, and is not begun again and again."""
    gate.status, (gate.part, lists) = status, CLOSED[type(spaced)]
    main = {name for name in spaced.there_now() if name.startswith("main/")}
    for number in (1, 2):
        gate.open(refuse=1)
        result = spaced.run()
        assert result.exit_code == ExitCode.PARTIAL, result.message
        assert "coverage.failed_lists" in str(result.message)
        assert left_out(spaced) == lists
        assert spaced.there() == main
        found = captures(spaced.storage)
        assert len(found) == number and not [one for one in found if one.suffix == ".partial"]


@pytest.mark.parametrize("mode", ["full", "incremental"])
def test_fr_ver_05_the_pages_of_a_closed_space_are_not_gone(
    spaced: Wiki, gate: Gate, mode: Literal["full", "incremental"]
) -> None:
    assert spaced.run().exit_code == 0
    spaced.mode = mode
    gate.part, _ = CLOSED[type(spaced)]
    gate.open(refuse=1)
    assert spaced.run().exit_code == ExitCode.PARTIAL
    assert "page" not in spaced.listed
    assert "gone" not in spaced.events()
    gate.open()
    assert spaced.run().exit_code == 0
    assert spaced.there() == spaced.there_now()


def test_fr_job_06_a_resumed_capture_names_the_list_that_was_refused(
    tmp_path: Path, spaced: Wiki, gate: Gate
) -> None:
    """Also when the list was refused in the run before."""
    gate.part, lists = CLOSED[type(spaced)]
    gate.open(refuse=1)
    assert spaced.run().exit_code == ExitCode.PARTIAL
    requests, spaced.storage = gate.count, tmp_path / "another"
    gate.open(refuse=1, stop=requests)
    with pytest.raises(KeyboardInterrupt):
        spaced.run()
    gate.open()
    result = spaced.run()
    assert result.exit_code == ExitCode.PARTIAL, result.message
    assert left_out(spaced) == lists
    assert len(captures(spaced.storage)) == 1


def test_fr_job_07_no_list_has_a_page(spaced: Wiki, gate: Gate) -> None:
    """A wiki that refuses all of them gave nothing: it is the error it always was."""
    gate.part = CLOSED[type(spaced)][0]
    spaced.options |= spaced.choice("talk")
    gate.open(refuse=1)
    result = spaced.run()
    assert result.exit_code == ExitCode.UNAVAILABLE, result.message
    assert not captures(spaced.storage)


@pytest.mark.parametrize(
    ("part", "name", "options"),
    [("list=allimages", "files", {}), ("list=logevents", "log", {"logs": True})],
)
def test_fr_job_07_another_list_of_mediawiki_that_stays_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    gate: Gate,
    part: str,
    name: str,
    options: dict[str, Any],
) -> None:
    """They are asked for when all pages are saved, and the pages are kept."""
    wiki = MediaWiki(tmp_path)
    with wiki.serve(monkeypatch):
        wiki.put(PAGES, FILES)
        gate.part = part
        gate.open(refuse=1)
        result = wiki.run(**options)
        assert result.exit_code == ExitCode.PARTIAL, result.message
        assert left_out(wiki) == [name]
        assert set(PAGES) <= wiki.there()
        bagit.Bag(str(result.capture_dir)).validate()


def test_fr_job_07_the_list_of_an_xwiki_that_breaks_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate: Gate
) -> None:
    """It is one list in windows: the pages of those that were read are saved."""
    wiki = XWiki(tmp_path)
    with wiki.serve(monkeypatch):
        wiki.put(PAGES, FILES)
        gate.part = "start=100"
        gate.open(refuse=1)
        result = wiki.run()
        assert result.exit_code == ExitCode.PARTIAL, result.message
        assert left_out(wiki) == ["pages"]
        assert wiki.there() == wiki.there_now()


def test_fr_job_07_a_folder_of_assets_that_stays_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate: Gate
) -> None:
    wiki = WikiJs(tmp_path)
    with wiki.serve(monkeypatch):
        wiki.put(PAGES, FILES)
        wiki.odd["files"] = lambda reply: (404, {}, b"no") if b"b.png" in reply[2] else reply
        result = wiki.run()
        assert result.exit_code == ExitCode.PARTIAL, result.message
        assert left_out(wiki) == ["assets of main/guide"]
        assert wiki.there() == wiki.there_now() - {"main/guide/b.png"}


@pytest.mark.parametrize(
    ("code", "exit_code"),
    [
        ("readapidenied", ExitCode.PARTIAL),
        ("badvalue", ExitCode.PARTIAL),
        ("ratelimited", ExitCode.ERROR),
        ("internal_api_error_DBQueryError", ExitCode.ERROR),
    ],
)
def test_fr_job_07_an_error_of_the_mediawiki_api_for_one_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate: Gate, code: str, exit_code: ExitCode
) -> None:
    """What the API refuses is left out; a failure of the server may pass, so the run ends and the
    same command goes on (FR-JOB-06)."""
    wiki = MediaWiki(tmp_path)
    error = json.dumps({"error": {"code": code, "info": "no"}}).encode()
    with wiki.serve(monkeypatch):
        wiki.put(PAGES, FILES)
        wiki.odd["pages"] = lambda reply: (200, reply[1], error) if b"talk" in reply[2] else reply
        result = wiki.run()
        assert result.exit_code == exit_code, result.message
        [kept] = captures(wiki.storage)
        if exit_code == ExitCode.PARTIAL:
            assert left_out(wiki) == ["namespace 1"]
            return
        assert kept.name.endswith(".partial")
        wiki.odd.clear()
        goes_on(wiki, gate, kept)


@pytest.mark.parametrize("status", [500, 503])
def test_fr_job_07_a_list_that_fails_for_now_ends_the_run(
    spaced: Wiki, gate: Gate, status: int
) -> None:
    gate.status, (gate.part, _) = status, CLOSED[type(spaced)]
    gate.open(refuse=1)
    result = spaced.run()
    assert result.exit_code == ExitCode.ERROR, result.message
    [kept] = captures(spaced.storage)
    assert kept.name.endswith(".partial")
    goes_on(spaced, gate, kept)
