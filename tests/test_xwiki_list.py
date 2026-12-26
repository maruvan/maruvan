"""How ``wiki.xwiki.api`` reads a list that leaves closed pages out without a word: XWiki cuts the
window first and checks the rights afterwards, so an empty window is no end of the list."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from maruvan_core.errors import Blocked, MaruvanError
from maruvan_strategies.wiki.xwiki import XWikiCapture
from maruvan_strategies.wiki.xwiki_list import LARGE_WINDOW, STEPS, WINDOW, PageList
from wikis_fixture import XWiki

SMALL = 2 + len(STEPS)
"""Requests for a list of up to 100 pages: its window, an empty one and the look ahead."""


class Rows:
    """A list of runs of rows: 5 open pages are ``5``, 300 closed ones ``-300``."""

    def __init__(self, *runs: int, most: int = LARGE_WINDOW) -> None:
        self.rows = [run > 0 for run in runs for _ in range(abs(run))]
        self.most = most
        self.asked: list[tuple[int, int]] = []

    async def read(self, start: int, number: int) -> list[dict[str, Any]]:
        self.asked.append((start, number))
        if number > self.most:
            raise MaruvanError("HTTP 400: Invalid limit value")
        window = range(start, min(start + number, len(self.rows)))
        return [{"id": f"xwiki:P{row}"} for row in window if self.rows[row]]

    @property
    def open(self) -> list[str]:
        return [f"xwiki:P{row}" for row, is_open in enumerate(self.rows) if is_open]


def read_all(rows: Rows, most: int | None = None) -> tuple[list[str], PageList]:
    """The pages that are found, up to ``most``."""
    pages = PageList(rows.read)

    async def collect() -> list[str]:
        found: list[str] = []
        async for row in pages.rows():
            found.append(row["id"])
            if len(found) == most:
                break
        return found

    return asyncio.run(collect()), pages


@pytest.mark.parametrize(
    ("runs", "gaps"),
    [
        ((60,), False),
        ((100,), False),
        ((950,), False),
        ((60, -90, 60), False),  # no window is empty
        ((-250, 5), True),  # closed at the start
        ((-3000, 5), True),
        ((-99, 1, -66, 34, -250, 5000), True),  # as on myxwiki.org in December 2026
        ((35, -365, 5, -900, 5, -2500, 5), True),  # several runs, each longer than two windows
        ((400, -5000, 300), True),
        ((60, -20_000, 20_000), True),
        ((500, -20_000), False),  # closed at the end: nothing tells that it is not the end
        ((-30_000,), False),
        ((), False),
    ],
)
def test_all_pages_between_closed_ones_are_found(runs: tuple[int, ...], gaps: bool) -> None:
    rows = Rows(*runs)
    found, pages = read_all(rows)
    assert found == rows.open and pages.has_gaps == gaps
    read = [row for start, number in rows.asked for row in range(start, start + number)]
    assert len(read) == len(set(read)), "no row is asked for twice"


def test_the_look_ahead_costs_a_small_wiki_little() -> None:
    for size in (1, 60, 99):
        rows = Rows(size)
        read_all(rows)
        assert len(rows.asked) == SMALL == 10


def test_a_large_wiki_is_worth_a_longer_look() -> None:
    """The profiles of the users are closed and stand near the end, a few pages come after them."""
    found, _ = read_all(large := Rows(4000, -20_000, 500))
    assert found == large.open
    at_the_end = Rows(4000)
    read_all(at_the_end)
    assert len(at_the_end.asked) == 41 + 41  # its windows, and one more for each 100 pages
    found, _ = read_all(Rows(60, -20_000, 500))
    assert len(found) == 60  # the end is never proven


def test_a_server_that_gives_no_large_windows() -> None:
    rows = Rows(60, -500, 5, -400, 60, most=WINDOW)
    found, _ = read_all(rows)
    assert found == rows.open
    assert [number for _, number in rows.asked].count(LARGE_WINDOW) == 1


def test_a_large_window_that_fails_in_the_middle_is_read_in_small_ones() -> None:
    rows = Rows(60, -4500, 100, -1000, 700)
    real = rows.read

    async def slow(start: int, number: int) -> list[dict[str, Any]]:
        found = await real(start, number)
        if len(found) > WINDOW:
            raise MaruvanError("timed out")
        return found

    rows.read = slow  # type: ignore[method-assign]
    assert read_all(rows)[0] == rows.open


def test_a_refusal_is_not_taken_for_a_lower_limit() -> None:
    rows = Rows(60)

    async def refuse(start: int, number: int) -> list[dict[str, Any]]:
        if number > WINDOW:
            raise Blocked("HTTP 429")
        return await Rows.read(rows, start, number)

    rows.read = refuse  # type: ignore[method-assign]
    with pytest.raises(Blocked):
        read_all(rows)


def test_a_window_with_a_known_page_only_is_no_end() -> None:
    """A page and its translation are two rows with one id, and a window may cut between them."""

    async def read(start: int, number: int) -> list[dict[str, Any]]:
        ids = ["P0", *[None] * 98, "Home", "Home", *[None] * 99, "P200", "P201"]
        return [{"id": one} for one in ids[start : start + number] if one]

    async def collect() -> list[str]:
        return [row["id"] async for row in PageList(read).rows()]

    assert asyncio.run(collect()) == ["P0", "Home", "Home", "P200", "P201"]


def test_a_server_that_ignores_the_start_does_not_hold_the_capture() -> None:
    asked = 0

    async def read(start: int, number: int) -> list[dict[str, Any]]:
        nonlocal asked
        asked += 1
        return [{"id": "A"}, {"id": "B"}]

    async def collect() -> set[str]:
        return {row["id"] async for row in PageList(read).rows()}

    assert asyncio.run(collect()) == {"A", "B"} and asked < 6


def test_nothing_is_read_after_the_last_wanted_page() -> None:
    rows = Rows(60, -300, 200, -300, 60)
    assert read_all(rows, most=60)[0] == rows.open[:60] and rows.asked == [(0, WINDOW)]


# --- a capture ------------------------------------------------------------------------------

LIST = "/rest/wikis/xwiki/pages"
PAGES = {f"main/{name}": name for name in "abcde"}


@pytest.fixture
def wiki(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[XWiki]:
    source = XWiki(tmp_path)
    with source.serve(monkeypatch):
        source.put(PAGES, {"main/e/e.png": b"e"})
        yield source


def lists(wiki: XWiki) -> list[int]:
    """Where the windows of the list of pages that were asked for begin."""
    asked = [urlsplit(address) for _, address, _ in wiki.log]
    return [int(parse_qs(one.query)["start"][0]) for one in asked if one.path.endswith(LIST)]


def warnings(wiki: XWiki) -> str:
    lines = (wiki.capture_dir / "data/logs/maruvan.jsonl").read_text("utf-8").splitlines()
    found = [json.loads(line) for line in lines]
    return "\n".join(str(one["message"]) for one in found if one.get("level") == "warning")


@pytest.mark.parametrize("place", [0, 2, 99], ids=["start", "middle", "end"])
@pytest.mark.parametrize("closed", [1, 250, 3000])
def test_a_first_capture_gets_the_pages_after_closed_ones(
    wiki: XWiki, place: int, closed: int
) -> None:
    wiki.fake.closed_at, wiki.fake.closed_rows = place, closed
    assert wiki.run().exit_code == 0 and wiki.there() == wiki.there_now()
    assert ("out of its list without a word" in warnings(wiki)) == (closed > 1 and place != 99)
    assert 0 < len(lists(wiki)) == len(set(lists(wiki)))


def test_an_administrator_allows_only_small_windows(wiki: XWiki) -> None:
    """XWiki answers 400 to a larger ``number``."""
    wiki.fake.closed_at, wiki.fake.closed_rows, wiki.fake.most_rows = 2, 300, 100
    assert wiki.run().exit_code == 0 and wiki.there() == wiki.there_now()


def test_a_first_capture_of_a_small_wiki_needs_few_requests(wiki: XWiki) -> None:
    wiki.run()
    assert len(lists(wiki)) == SMALL and warnings(wiki) == ""
    asked = [address for _, address, _ in wiki.log if "/history?" in address]
    assert len(asked) == len(PAGES)  # a short list of versions ends with its first window


def test_the_page_limit_counts_the_pages_after_closed_ones(wiki: XWiki) -> None:
    wiki.fake.closed_at, wiki.fake.closed_rows = 2, 1500
    result = wiki.run(max_pages=3)
    assert result.exit_code == 3 and wiki.manifest["coverage"]["stopped_by"] == "max_pages"
    assert wiki.there() == {"main/a", "main/b", "main/c"}
    assert wiki.run(max_pages=5).exit_code == 0 and wiki.there() == wiki.there_now()


@pytest.mark.parametrize(
    ("method", "call"),
    [("page_window", 1), ("page_window", 4), ("_page", 3)],
    ids=["first window", "look ahead", "pages"],
)
def test_fr_job_06_a_capture_that_was_killed_gets_the_rest(
    wiki: XWiki, monkeypatch: pytest.MonkeyPatch, method: str, call: int
) -> None:
    wiki.fake.closed_at, wiki.fake.closed_rows = 2, 2500
    real: Callable[..., Any] = getattr(XWikiCapture, method)
    calls = 0

    async def killed(*args: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == call:
            raise KeyboardInterrupt
        return await real(*args)

    with monkeypatch.context() as patch:
        patch.setattr(XWikiCapture, method, killed)
        with pytest.raises(KeyboardInterrupt):
            wiki.run()
    wiki.log.clear()
    assert wiki.run().exit_code == 0 and wiki.there() == wiki.there_now()
    assert bool(lists(wiki)) == (method == "page_window")  # a whole list is not read again
