"""What the captures of a project together say, in the API of ``maruvan serve``: the marks of what a
viewer shows (FR-VIEW-24), the versions of an object and the state at the time of a capture
(FR-VER-06), and the same object in another capture (FR-VIEW-13).

The rules are in ``test_timeline.py``; here is what the interface makes of them."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

import json
import statistics
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from typer.testing import CliRunner

from history_fixture import Past, file, line, listing, page
from maruvan_cli.app import app
from maruvan_cli.serve import Interface, histories
from maruvan_core.errors import UsageError
from maruvan_core.package import delete_tree
from maruvan_core.search import entity_twin, reindex
from maruvan_core.storage import Storage
from maruvan_core.timeline import object_marks, project_state
from test_compare import damage, message, photo
from test_serve import ask, save, wait_for, website  # noqa: F401
from test_serve_diff import open_storage, past  # noqa: F401

SITE = "https://example.org/"


def command(past: Past, name: str, *args: str) -> Any:
    where = ("--json", "--storage", str(past.storage))
    result = CliRunner().invoke(app, ["captures", name, "example", *args, *where])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def marks(interface: Interface, past: Past, *names: tuple[str, str], status: int = 200) -> Any:
    body = {"objects": [{"kind": kind, "native_id": name} for kind, name in names]}
    answer = ask(interface, "POST", f"/projects/{past.project_id}/marks", body)
    assert answer[0] == status, answer
    return answer[1]["marks"] if status == 200 else answer[1]


def history(interface: Interface, past: Past, status: int = 200, **query: str) -> Any:
    path = f"/projects/{past.project_id}/history?{urlencode(query)}"
    answer = ask(interface, "GET", path)
    assert answer[0] == status, answer
    return answer[1]


def state(interface: Interface, capture: str, status: int = 200, **query: Any) -> Any:
    answer = ask(interface, "GET", f"/captures/{capture}/state?{urlencode(query)}")
    assert answer[0] == status, answer
    return answer[1]


def three(past: Past) -> list[str]:
    everything = listing("page", "message", "media")
    many = [page(f"{SITE}p{n}") for n in range(30)]
    album = [message("m", "Hi", "q.jpg"), photo("q.jpg")]
    odd = page("a", "one two", url="javascript:alert(1)")
    before = [message("m", "Hi", "p.jpg"), photo("p.jpg"), message("n", "Bye")]
    return [
        past.capture([*many, odd, *before], areas=[everything]),
        past.capture([*many, page("a", "one three"), *album], areas=[everything]),
        past.capture([page("a", "one two"), *album], areas=[everything]),
    ]


def test_fr_view_24_marks_are_what_the_history_says(past: Past, open_storage: Any) -> None:
    three(past)
    interface = open_storage()
    names = [("message", "n"), ("page", "a"), ("page", "none"), ("message", "m"),
             ("media", "q.jpg"), ("page", f"{SITE}p1"), ("page", "m")]  # fmt: skip
    gone, changed, unknown, album, taken, missing, other = marks(interface, past, *names)
    assert unknown is None and other is None  # the kind is a part of the name
    for name, mark in zip(names, (gone, changed, None, album, taken, missing), strict=False):
        if mark is not None:
            told = command(past, "history", name[1], "--kind", name[0])
            assert {key: told["object"][key] for key in mark if key != "turns"} == {
                key: value for key, value in mark.items() if key != "turns"
            }
            assert mark["turns"] == len(told["events"]) - 1
    assert (gone["state"], changed["state"], missing["state"]) == ("gone", "there", "missing")
    assert gone["deleted_detected_at"] == "2026-01-01T02:00:00Z" and gone["changed_at"] is None
    assert changed["changed_at"] == "2026-01-01T03:00:00Z" and changed["turns"] == 2
    assert album["changed_at"] == "2026-01-01T02:00:00Z"
    assert marks(interface, past) == []
    # a new capture is known at once
    past.capture([page("a", "four"), message("n", "Bye")], areas=[])
    back, again = marks(interface, past, ("message", "n"), ("page", "a"))
    assert back["state"] == "there" and back["turns"] == 2 and again["turns"] == 3


def test_marks_of_a_wrong_request(past: Past, open_storage: Any) -> None:
    past.capture([page("a")], areas=[])
    interface = open_storage()
    many = [("page", f"p{n}") for n in range(501)]
    assert marks(interface, past, *many[:500]) == [None] * 500
    assert marks(interface, past, *many, status=422)["error"]["code"] == "invalid_request"
    path = "/projects/prj_none/marks"
    assert ask(interface, "POST", path, {"objects": []})[0] == 404
    # names that no source has
    assert marks(interface, past, ("nothing", "a"), ("page", "")) == [None] * 2


def test_a_project_without_a_whole_capture(past: Past, open_storage: Any) -> None:
    damage(past, past.capture([page("a")], areas=[]))
    interface = open_storage()
    assert marks(interface, past, ("page", "a")) == [None]
    assert object_marks(Storage(past.storage), past.directory, []) == {}


def test_fr_ver_06_the_history_is_that_of_the_command(past: Past, open_storage: Any) -> None:
    three(past)
    interface = open_storage()
    for kind, name in (("page", "a"), ("message", "m"), ("message", "n"), ("media", "p.jpg")):
        said = command(past, "history", name, "--kind", kind, "--text")
        found = history(interface, past, kind=kind, native_id=name)
        assert found["damaged"] == 0
        for key in ("state", "title", "snippet", "first_seen_at", "last_seen_at", "changed_at"):
            assert found[key] == said["object"][key]
        assert len(found["events"]) == len(said["events"])
        for ours, theirs in zip(found["events"], reversed(said["events"]), strict=True):
            for key in ("event", "capture_id", "started_at", "version"):
                assert ours[key] == theirs[key]
            assert ours["fields"] == theirs.get("fields", [])
            assert ours["attachments"] == theirs.get("attachments")
            assert ours["places"] == theirs.get("places", []) and not ours["cut"]
        assert str(past.storage) not in json.dumps(found)
    # an address that is no address of the web does not become a link
    assert history(interface, past, kind="page", native_id="a")["url"] is None
    error = history(interface, past, kind="page", native_id="none", status=404)["error"]
    assert error["code"] == "not_found"
    assert history(interface, past, kind="nothing", native_id="a", status=404)
    assert history(interface, past, kind="page", status=422)["error"]["code"] == "invalid_request"


def test_a_history_of_long_texts_is_cut(
    past: Past, open_storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for word in ("one", "two", "three"):
        past.capture([page("a", " ".join([word] * 100))], areas=[])
    interface = open_storage()
    whole = history(interface, past, kind="page", native_id="a")["events"]
    monkeypatch.setattr(histories, "TEXT_CHARS", 1000)
    found = history(interface, past, kind="page", native_id="a")["events"]
    assert [one["cut"] for one in whole] == [False] * 3
    # the newest version is shown whole, and what is left goes to the one before
    assert found[0] == whole[0] and [one["cut"] for one in found] == [False, True, False]
    shown = sum(len(run["text"]) for one in found for place in one["places"] for run in place)
    assert shown == 1000


def test_fr_ver_06_the_state_is_that_of_the_command(past: Past, open_storage: Any) -> None:
    first, second, third = three(past)
    interface = open_storage()
    for capture in (first, second, third):
        for query in ({}, {"state": "gone"}, {"state": "missing", "kind": "page"}):
            args = [part for name, value in query.items() for part in (f"--{name}", value)]
            said = command(past, "state", capture, *args)
            found = state(interface, capture, limit=100, **query)
            for key in ("counts", "kinds", "total", "next_cursor"):
                assert found[key] == said[key]
            assert found["at"]["capture_id"] == capture and "path" not in found["at"]
            assert [(one["native_id"], one["version"]) for one in found["items"]] == [
                (one["native_id"], one["version"]) for one in said["items"]
            ]
    gone = state(interface, third, state="gone")["items"]
    assert {one["native_id"] for one in gone} == {"n", "p.jpg"}
    # page after page
    seen, cursor = [], None
    while True:
        more = {"cursor": cursor} if cursor else {}
        found = state(interface, third, state="missing", limit=7, **more)
        seen += [one["native_id"] for one in found["items"]]
        cursor = found["next_cursor"]
        if cursor is None:
            break
    assert seen == [f"{SITE}p{n}" for n in range(30)]


def test_fr_ver_06_only_the_counts(
    past: Past, open_storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    *_, third = three(past)
    interface = open_storage()
    whole = state(interface, third, state="missing")

    def refuse(*args: Any) -> Any:
        raise AssertionError("a package was read")

    with monkeypatch.context() as patch:
        patch.setattr("maruvan_core.versions.iter_entities", refuse)
        found = state(interface, third, state="missing", limit=0)
    assert found["items"] == [] and found["counts"] == whole["counts"] and found["total"] == 30
    # the list goes on from the beginning
    cursor = found["next_cursor"]
    assert state(interface, third, state="missing", cursor=cursor)["items"] == whole["items"]
    empty = project_state(Storage(past.storage), past.directory, limit=0, kind="file")
    assert empty["total"] == 0 and empty["next_cursor"] is None
    with pytest.raises(UsageError):
        project_state(Storage(past.storage), past.directory, limit=-1)


def test_a_state_that_cannot_be_told(past: Past, open_storage: Any) -> None:
    first = past.capture([page(f"p{n}") for n in range(5)], areas=[])
    second = past.capture([page("b")], areas=[])
    third = past.capture([page("c")], areas=[])
    damage(past, third)
    interface = open_storage()
    assert state(interface, third, 422)["error"]["code"] == "capture_damaged"
    cursor = state(interface, second, limit=2)["next_cursor"]
    delete_tree(past.folder(first))
    error = state(interface, second, 409, cursor=cursor)["error"]
    assert error["code"] == "captures_changed"
    assert state(interface, second, 400, cursor="nonsense")
    assert state(interface, second, 422, state="nowhere")
    assert state(interface, "cap_none", 404)


def test_fr_view_13_what_was_open_opens_in_another_capture(past: Past, open_storage: Any) -> None:
    channel = page("channel", kind="channel")
    captures = [
        past.capture([channel, message("m", "one"), message("n")], areas=[]),
        past.capture([message("m", "two"), channel, message("o")], areas=[]),
        past.capture([message("m", "two"), channel], areas=[]),
    ]
    storage = Storage(past.storage)
    reindex(storage)
    interface = open_storage()

    def item(capture: str, name: str) -> str:
        found = state(interface, capture)["items"]
        [one] = [one for one in found if one["native_id"] == name]
        assert one["version"]["capture_id"] == capture
        return str(one["version"]["entity_id"])

    def view(capture: str, **body: Any) -> Any:
        answer = ask(interface, "POST", f"/captures/{capture}/view", body)
        assert answer[0] == 200, answer
        return answer[1]

    first, second, third = captures
    here, there = item(first, "m"), item(second, "m")
    last = view(third, item=there)["item"]
    assert len({here, there, last}) == 3
    for capture, own in zip(captures, (here, there, last), strict=True):
        for one in (here, there, last):
            found = view(capture, item=one)
            assert (found["item"], found["missing"], found["mode"]) == (own, False, "feed")
    # what this capture does not have, and what nobody has
    for wrong in (item(first, "n"), "ent_none"):
        found = view(second, item=wrong)
        assert found["item"] is None and found["missing"] is True
    assert view(second)["item"] is None and view(second)["missing"] is False
    twin = entity_twin(storage, past.folder(second), here)
    assert twin is not None and twin[0] == there


def test_fr_view_13_a_site_opens_at_an_address(tmp_path: Path, website: str) -> None:
    with Interface(tmp_path / "storage", verify_every=0) as interface:
        capture = save(interface, website)["capture_id"]

        def view(**body: Any) -> Any:
            answer = ask(interface, "POST", f"/captures/{capture}/view", body)
            assert answer[0] == 200, answer
            return answer[1]

        plain = view()
        assert plain["mode"] == "replay" and plain["url"].endswith("/")
        home = view(page=website)
        assert home["url"] == f"{plain['url']}?{urlencode({'page': website})}"
        assert home["missing"] is False and home["item"] is None
        other = view(page=f"{website}nothing-like-this")
        assert other["missing"] is True and other["url"] == plain["url"]
        assert view(page="javascript:alert(1)")["missing"] is True
        # the plain pages know no addresses
        assert "?" not in view(mode="static", page=website)["url"]


def test_nfr_perf_01_marks_do_not_wait_for_the_packages(past: Past, open_storage: Any) -> None:
    pages = [page(f"p{n}", f"The text of the page {n}. " * 20) for n in range(5000)]
    past.capture(pages, areas=[listing("page")])
    second = past.capture(
        [*(page(one["native_id"], "New.") for one in pages[100::2]), *pages[1::2]],
        areas=[listing("page")],
    )
    interface = open_storage()
    state(interface, second, limit=0)  # makes the history
    names = [("page", f"p{n}") for n in range(200)]
    times: dict[str, list[float]] = {"marks": [], "counts": [], "gone": [], "history": []}
    for _ in range(5):
        for name, work in (
            ("marks", lambda: marks(interface, past, *names)),
            ("counts", lambda: state(interface, second, limit=0)),
            ("gone", lambda: state(interface, second, state="gone")),
            ("history", lambda: history(interface, past, kind="page", native_id="p4000")),
        ):
            began = time.monotonic()
            work()
            times[name].append(time.monotonic() - began)
    assert all(statistics.median(some) <= 0.2 for some in times.values()), times


def test_a_file_that_the_source_only_names(past: Past, open_storage: Any) -> None:
    past.capture([page("a")], [line("file", "big.iso", "present", "limit")], [])
    past.capture([page("a"), file("big.iso")], areas=[])
    interface = open_storage()
    found = history(interface, past, kind="file", native_id="big.iso")
    assert [one["event"] for one in found["events"]] == ["seen", "new"]
    assert found["events"][1]["version"] is None and found["events"][0]["version"] is not None
    [mark] = marks(interface, past, ("file", "big.iso"))
    assert mark["turns"] == 0 and mark["changed_at"] is None  # nothing has changed
