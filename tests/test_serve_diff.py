"""Two captures side by side in the API of ``maruvan serve`` (FR-DIFF-01…03, AC-27).

The rules of the comparison are in ``test_compare.py``, real sources in ``test_compare_sources.py``;
here is what the interface makes of it."""

# ruff: noqa: F811 -- the fixtures of the other file are parameters here

from __future__ import annotations

import json
import statistics
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from typer.testing import CliRunner

from history_fixture import Past, line, page
from maruvan_cli.app import app
from maruvan_cli.serve import Interface, differences
from maruvan_core.package import delete_tree
from test_compare import damage, message, photo
from test_serve import ask, listening, save, wait_for, website  # noqa: F401


@pytest.fixture
def past(tmp_path: Path) -> Past:
    return Past(tmp_path / "storage")


@pytest.fixture
def open_storage(past: Past) -> Iterator[Any]:
    """Open the interface when the captures are made."""
    opened: list[Interface] = []

    def start() -> Interface:
        interface = Interface(past.storage, verify_every=0)
        opened.append(interface)
        interface.__enter__()
        wait_for(lambda: ask(interface, "GET", "/projects")[1]["projects"], "the project")
        return interface

    yield start
    for interface in opened:
        interface.close()


def diff(interface: Interface, first: str, second: str, status: int = 200, **query: Any) -> Any:
    path = f"/captures/{first}/diff/{second}?{urlencode(query)}"
    answer = ask(interface, "GET", path)
    assert answer[0] == status, answer
    return answer[1]


def text(interface: Interface, first: str, second: str, status: int = 200, **query: Any) -> Any:
    answer = ask(interface, "GET", f"/captures/{first}/diff/{second}/text?{urlencode(query)}")
    assert answer[0] == status, answer
    return answer[1]


def test_ac_27_the_page_has_the_lists_of_the_command(past: Past, open_storage: Any) -> None:
    first = past.capture(
        [page("a", "Open from 9 to 18"), page("b"), message("m", "Hi", "p.jpg"), photo("p.jpg")],
        areas=[],
    )
    second = past.capture(
        [page("a", "Open from 10 to 18"), page("c"), message("m", "Hi", "q.jpg"), photo("q.jpg")],
        [line("page", "b", "gone"), line("media", "p.jpg", "gone")],
        [],
    )
    result = CliRunner().invoke(
        app,
        ["captures", "diff", "example", "--text", "--json", "--storage", str(past.storage)],
    )
    said = json.loads(result.stdout)
    found = diff(open_storage(), second, first)  # in any order
    assert (found["earlier"]["capture_id"], found["later"]["capture_id"]) == (first, second)
    assert found["counts"] == said["counts"] and found["kinds"] == said["kinds"]
    assert found["total"] == said["total"] == len(found["items"]) == len(said["items"])
    for ours, theirs in zip(found["items"], said["items"], strict=True):
        for name in ("change", "kind", "native_id", "title", "snippet", "before", "after"):
            assert ours[name] == theirs[name]
        assert ours["fields"] == theirs.get("fields", [])
        assert ours["attachments"] == theirs.get("attachments")
        assert ours["places"] == theirs.get("places", []) and not ours["cut"]
    assert str(past.storage) not in json.dumps(found)


def test_fr_diff_03_filters_and_pages(past: Past, open_storage: Any) -> None:
    first = past.capture([page(f"p{n}", "one") for n in range(5)], areas=[])
    second = past.capture([page(f"p{n}", "two") for n in range(5)] + [message("m")], areas=[])
    interface = open_storage()
    assert diff(interface, first, second, change="new")["total"] == 1
    assert diff(interface, first, second, kind="message")["total"] == 1
    assert diff(interface, first, second, change="gone")["items"] == []
    names, cursor = [], ""
    while cursor is not None:
        part = diff(interface, first, second, limit=2, cursor=cursor)
        names += [item["native_id"] for item in part["items"]]
        cursor = part["next_cursor"]
    assert names == ["m", "p0", "p1", "p2", "p3", "p4"]
    for query in ({"change": "other"}, {"limit": 0}, {"limit": 101}, {"page": 1}):
        assert diff(interface, first, second, 422, **query)["error"]["code"] == "invalid_request"
    assert diff(interface, first, second, 400, kind="other")["error"]["code"] == "usage"


def test_fr_diff_01_a_long_text_comes_when_it_is_asked_for(
    past: Past, open_storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = "\n".join(f"Line {n} of the text" for n in range(4000))
    after = "\n".join(f"Line {n} of the {'new' if n % 20 == 0 else ''} text" for n in range(4000))
    first = past.capture([page("a", before), page("b", "one")], areas=[])
    second = past.capture([page("a", after), page("b", "two")], areas=[])
    interface = open_storage()
    long, short = diff(interface, first, second)["items"]
    assert long["cut"] and not short["cut"]
    listed = sum(len(run["text"]) for place in long["places"] for run in place)
    assert listed == differences.LISTED_CHARS
    whole = text(interface, first, second, kind="page", native_id="a")
    assert not whole["cut"] and len(whole["places"]) > len(long["places"])
    added = [run["text"] for place in whole["places"] for run in place if run["op"] == "added"]
    assert "".join(added).split() == ["new"] * 200
    monkeypatch.setattr(differences, "TEXT_CHARS", 1000)
    assert text(interface, first, second, kind="page", native_id="a")["cut"]
    error = text(interface, first, second, 404, kind="page", native_id="c")["error"]
    assert error["code"] == "not_found"


def run(op: str, words: str) -> dict[str, str]:
    return {"op": op, "text": words}


@pytest.mark.parametrize(
    ("limit", "shown", "cut"),
    [
        (8, [[run("same", "one "), run("added", "two ")]], True),
        (6, [[run("same", "one "), run("added", "tw")]], True),
        (4, [[run("same", "one ")]], True),
        (13, [[run("same", "one "), run("added", "two ")], [run("removed", "three")]], False),
        (12, [[run("same", "one "), run("added", "two ")], [run("removed", "thre")]], True),
    ],
)
def test_the_beginning_of_the_places(limit: int, shown: Any, cut: bool) -> None:
    places = [[run("same", "one "), run("added", "two ")], [run("removed", "three")]]
    assert differences._shorten(places, limit) == (shown, cut)


def test_the_later_capture_says_how_much_it_knows(past: Past, open_storage: Any) -> None:
    first = past.capture([page("a"), page("b")], areas=[])
    second = past.capture([page("a")])
    damage(past, past.capture([page("a", "other")], areas=[]))
    fourth = past.capture([page("a")], areas=[])
    interface = open_storage()
    found = diff(interface, first, second)
    assert found["earlier"]["checked"] and not found["later"]["checked"]
    assert found["damaged"] == 0
    assert diff(interface, first, fourth)["damaged"] == 1


def test_captures_that_cannot_be_compared(past: Past, open_storage: Any) -> None:
    first = past.capture([page("a", "one")], areas=[])
    second = past.capture([page("a", "two")], areas=[])
    third = past.capture([page("a", "three")], areas=[])
    damage(past, third)
    interface = open_storage()
    assert diff(interface, first, first, 400)["error"]["code"] == "usage"
    assert diff(interface, first, "cap_01JABCDEFGHJKMNPQRSTVWXYZ0", 404)["error"]["code"] == (
        "not_found"
    )
    damaged = diff(interface, first, third, 422)["error"]
    assert damaged["code"] == "capture_damaged"
    past.capture([page("a", "four"), page("b")], areas=[])
    assert diff(interface, first, second)["counts"]["changed"] == 1


def test_a_page_of_captures_that_were_changed_since(past: Past, open_storage: Any) -> None:
    first = past.capture([page("a", "one"), page("b", "one")], areas=[])
    second = past.capture([page("a", "two"), page("b", "one")], areas=[])
    third = past.capture([page("a", "three"), page("b", "two")], areas=[])
    interface = open_storage()
    cursor = diff(interface, first, third, limit=1)["next_cursor"]
    delete_tree(past.folder(second))
    error = diff(interface, first, third, 409, limit=1, cursor=cursor)["error"]
    assert error["code"] == "captures_changed"


def test_nfr_perf_01_the_changes_of_a_site_of_5000_pages(past: Past, open_storage: Any) -> None:
    pages = [page(f"p{n}", f"The text of the page {n}. " * 20) for n in range(5000)]
    first = past.capture(pages, areas=[])
    changed = [{**one, **page(one["native_id"], one["text"] + "New.")} for one in pages[::2]]
    second = past.capture([*changed, *pages[1::2]], areas=[])
    interface = open_storage()
    found = diff(interface, first, second)  # makes the history
    assert found["total"] == 2500
    times = []
    for _ in range(10):
        began = time.monotonic()
        found = diff(interface, first, second, cursor=found["next_cursor"])
        times.append(time.monotonic() - began)
    assert statistics.median(times) <= 0.2, times


def test_the_counts_of_a_capture_come_when_it_is_compared(tmp_path: Path, website: str) -> None:
    """A run counts them after its job is finished; the page is told of it."""
    with (
        Interface(tmp_path / "storage", verify_every=0) as interface,
        listening(interface) as events,
    ):
        project_id = save(interface, website)["project_id"]
        events.wait("capture.compared", project_id=project_id)
        assert ask(interface, "POST", f"/projects/{project_id}/run", {})[0] == 202
        wait_for(lambda: len(events.of("capture.compared")) == 2, "the second capture")
        later, earlier = ask(interface, "GET", f"/projects/{project_id}")[1]["captures"]
        same = {"new": 0, "changed": 0, "gone": 0, "returned": 0, "missing": 0}
        assert earlier["changes"] == {**same, "new": 2} and later["changes"] == same
        assert events.of("capture.compared")[1]["capture_id"] == later["capture_id"]
        assert interface.hub._comparing == {}
