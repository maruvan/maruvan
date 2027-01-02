"""``maruvan captures state``, ``maruvan captures timeline`` and ``maruvan captures history``: a
project at the time of a capture and of all captures, and when an object came, changed and went
(FR-VER-06, FR-DIFF-04).

What real sources and real runs give is in ``test_compare_sources.py``."""

from __future__ import annotations

import json
import random
import shutil
import sqlite3
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from history_fixture import Past, file, folder, line, listing, page, sha256
from maruvan_cli.app import app
from maruvan_core.errors import UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.export import iter_entities
from maruvan_core.history import CHANGES, History, HistoryUnavailable
from maruvan_core.storage import Storage
from maruvan_core.timeline import object_history, object_marks, project_state, project_timeline
from maruvan_core.versions import CaptureDamaged, CapturesChanged
from test_compare import damage, message, photo

Document = dict[str, Any]
WHOLE = [listing("page", "file", "message", "media")]


@pytest.fixture
def past(tmp_path: Path) -> Past:
    return Past(tmp_path / "storage")


def state(past: Past, at: str | None = None, **options: Any) -> Document:
    return project_state(Storage(past.storage), past.directory, at, **options)


def history(past: Past, ref: str, **options: Any) -> Document:
    return object_history(Storage(past.storage), past.directory, ref, **options)


def timeline(past: Past) -> Document:
    return project_timeline(Storage(past.storage), past.directory)


def cli(past: Past, command: str, *args: str, code: int = 0) -> Any:
    result = CliRunner().invoke(
        app, ["captures", command, "example", *args, "--storage", str(past.storage)]
    )
    assert result.exit_code == code, result.output
    return result


def names(document: Document) -> list[str]:
    return [one["native_id"] for one in document["items"]]


def started(past: Past, capture: str) -> str:
    text = past.folder(capture).name.split("-")[0]
    return f"{text[:4]}-{text[4:6]}-{text[6:8]}T{text[9:11]}:{text[11:13]}:{text[13:15]}Z"


def saved(past: Past, version: Document) -> Document:
    """The entity that a version leads to."""
    [found] = [
        one
        for one in iter_entities(past.folder(version["capture_id"]))
        if one["id"] == version["entity_id"]
    ]
    return found


# --- a model of a source ----------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(12))
def test_fr_ver_06_every_moment_is_what_the_source_was(past: Past, seed: int) -> None:
    """Captures that save everything, and those that only name what did not change: the state at
    each of them, and the history of each object, are what was done to the source."""
    rnd = random.Random(seed)
    kinds = {f"page{n}": "page" for n in range(6)} | {f"file{n}": "file" for n in range(5)}
    moments: list[dict[str, str]] = []
    captures: list[str] = []
    for number in range(7):
        before = moments[-1] if moments else {}
        now = {}
        for name in kinds:
            there = name in before
            if there and rnd.random() < 0.6:
                now[name] = before[name]
            elif rnd.random() < 0.6:
                now[name] = rnd.choice(["one", "two", "three"])
        rows, lines = [], []
        for name, value in now.items():
            if number and before.get(name) == value and rnd.random() < 0.5:
                lines.append(line(kinds[name], name, "same"))
            else:
                rows.append(file(name, value) if kinds[name] == "file" else page(name, value))
        moments.append(now)
        captures.append(past.capture(rows, lines, WHOLE))

    truth: dict[str, list[tuple[str, int]]] = {name: [] for name in kinds}
    versions: dict[str, str] = {}
    for number, now in enumerate(moments):
        for name, events in truth.items():
            there = bool(events) and events[-1][0] != "gone"
            if name not in now:
                if there:
                    events.append(("gone", number))
                continue
            if not there:
                events.append(("returned" if events else "new", number))
            elif versions[name] != now[name]:
                events.append(("changed", number))
            versions[name] = now[name]
    for number, (now, capture) in enumerate(zip(moments, captures, strict=True)):
        document = state(past, capture)
        assert document["at"]["capture_id"] == capture
        assert {one["native_id"] for one in document["items"]} == set(now)
        for item in document["items"]:
            entity = saved(past, item["version"])
            value = now[item["native_id"]]
            assert item["state"] == "there" and item["deleted_detected_at"] is None
            assert item["title"] == item["native_id"]
            if item["kind"] == "file":
                assert item["version"]["file"]["sha256"] == sha256(value)
            else:
                assert entity["text"] == value
        away = state(past, capture, state="gone")
        gone = {}
        for name, events in truth.items():
            by_then = [event for event in events if event[1] <= number]
            if by_then and by_then[-1][0] == "gone":
                gone[name] = started(past, captures[by_then[-1][1]])
        assert {one["native_id"]: one["deleted_detected_at"] for one in away["items"]} == gone
        assert all(one["version"] is not None for one in away["items"])
        counts = {"there": len(now), "missing": 0, "gone": len(gone)}
        assert document["counts"] == away["counts"] == counts
    for capture, told in zip(captures, timeline(past)["captures"], strict=True):
        then = state(past, capture, limit=0)
        number = captures.index(capture)
        assert (told["capture_id"], told["started_at"]) == (capture, started(past, capture))
        assert told["counts"] == then["counts"]
        assert {kind: one["counts"] for kind, one in told["kinds"].items()} == then["kinds"]
        found = Counter(
            (kinds[name], what)
            for name, events in truth.items()
            for what, at in events
            if at == number
        )
        for kind, one in told["kinds"].items():
            assert one["changes"] == {what: found[kind, what] for what in CHANGES}
        assert told["changes"] == {
            what: sum(one["changes"][what] for one in told["kinds"].values()) for what in CHANGES
        }
    marks = object_marks(
        Storage(past.storage), past.directory, [(kind, name) for name, kind in kinds.items()]
    )
    for name, events in truth.items():
        mark = marks.get((kinds[name], name))
        assert (mark is None) == (not events)
        if not events:
            with pytest.raises(UsageError, match=r"has '(page|file)"):
                history(past, name)
            continue
        found = history(past, name, texts=True)
        assert [(one["event"], one["capture_id"]) for one in found["events"]] == [
            (what, captures[number]) for what, number in events
        ]
        value = None
        for one, (what, number) in zip(found["events"], events, strict=True):
            assert (one["version"] is None) == (what == "gone")
            if what == "gone":
                continue
            other = value is not None and value != moments[number][name]
            value = moments[number][name]
            field = "content" if kinds[name] == "file" else "text"
            assert one.get("fields") == (None if what == "new" else [field] if other else [])
            assert ("places" in one) == (other and field == "text")
        assert found["object"]["state"] == ("there" if name in moments[-1] else "gone")
        last = max(number for number, now in enumerate(moments) if name in now)
        assert found["object"]["last_seen_at"] == started(past, captures[last])
        # the marks of a viewer say the same without the packages
        assert mark is not None and mark.pop("turns") == len(events) - 1
        assert mark == {one: found["object"][one] for one in mark} and len(mark) == 3


# --- what is told of a moment -------------------------------------------------------------------


def test_fr_ver_06_a_page_that_a_capture_missed_is_there(past: Past) -> None:
    first = past.capture([page("a", "one"), page("b", "one")], areas=[])
    second = past.capture([page("a", "two")], areas=[])
    found = {one["native_id"]: one for one in state(past)["items"]}
    assert set(found) == {"a", "b"}
    assert found["b"]["version"]["capture_id"] == first
    assert found["b"]["changed_at"] is None
    assert found["a"]["version"]["capture_id"] == second
    assert found["a"]["changed_at"] == started(past, second)
    assert found["a"]["first_seen_at"] == started(past, first)
    # the first capture does not know what comes
    before = {one["native_id"]: one for one in state(past, first)["items"]}
    assert before["a"]["version"]["capture_id"] == first and before["a"]["changed_at"] is None


def test_adr_0049_a_moment_does_not_know_what_a_later_capture_confirmed(past: Past) -> None:
    many = [page(f"p{n}") for n in range(30)]
    past.capture(many, areas=WHOLE)
    second = past.capture([page("a")], areas=WHOLE)
    assert state(past)["counts"] == {"there": 1, "missing": 30, "gone": 0}
    third = past.capture([page("a")], areas=WHOLE)
    then = state(past, second)
    assert then["counts"] == {"there": 1, "missing": 30, "gone": 0}
    # it is not known to be gone, so it is listed
    assert then["total"] == 31 and len(state(past, second, state="missing")["items"]) == 30
    assert all(one["deleted_detected_at"] is None for one in then["items"])
    now = state(past, third, state="gone")
    assert now["counts"] == {"there": 1, "missing": 0, "gone": 30}
    # since the capture that did not find them, not since the one that confirmed it
    assert {one["deleted_detected_at"] for one in now["items"]} == {started(past, second)}
    found = history(past, "p7")
    assert [one["event"] for one in found["events"]] == ["new", "missing", "gone"]
    assert found["object"]["deleted_detected_at"] == started(past, second)


def test_fr_ver_06_a_version_that_nobody_had_saved_is_not_made_up(past: Past) -> None:
    first = past.capture([page("a")], [line("file", "big.iso", "present", "limit")], [])
    second = past.capture([page("a"), file("big.iso", "content")], areas=[])
    [item] = state(past, first, kind="file")["items"]
    assert item["state"] == "there" and item["version"] is None and item["title"] is None
    [item] = state(past, second, kind="file")["items"]
    assert item["version"]["file"]["sha256"] == sha256("content")
    found = history(past, "big.iso")
    assert [one["event"] for one in found["events"]] == ["new", "seen"]
    assert [one["version"] is None for one in found["events"]] == [True, False]
    assert found["object"]["title"] == "big.iso"


def test_fr_ver_06_a_file_that_was_only_named_and_is_gone(past: Past) -> None:
    past.capture([page("a")], [line("file", "x", "present", "limit")], [])
    past.capture([page("a")], [line("file", "x", "gone", "404")], [])
    found = history(past, "x")
    assert found["object"]["state"] == "gone" and found["object"]["title"] is None
    assert "gone      file     x  (first seen" in cli(past, "history", "x").stdout


def test_fr_ver_06_the_same_id_in_two_kinds(past: Past) -> None:
    past.capture([page("a", title="A page"), folder("a", title="A folder")], areas=[])
    assert [(one["kind"], one["title"]) for one in state(past)["items"]] == [
        ("page", "A page"),
        ("folder", "A folder"),
    ]
    with pytest.raises(UsageError, match="add --kind, one of folder, page"):
        history(past, "a")
    assert history(past, "a", kind="folder")["object"]["title"] == "A folder"
    with pytest.raises(UsageError, match="is no file, but a"):
        history(past, "a", kind="file")
    with pytest.raises(UsageError, match="unknown kind 'thing'"):
        history(past, "a", kind="thing")


# --- the history of an object ---------------------------------------------------------------------


def test_fr_ver_06_an_object_by_its_address(past: Past) -> None:
    address = "https://t.me/museum/5"
    first = past.capture([message("museum/5", "Hello", url=address), message("museum/6")], areas=[])
    past.capture([message("museum/6")], [line("message", "museum/5", "gone")], [])
    past.capture([message("museum/6", "Edited", url="https://t.me/museum/6")], areas=[])
    found = history(past, address)
    assert found["object"]["native_id"] == "museum/5" and found["object"]["state"] == "gone"
    assert found["object"]["snippet"] == "Hello"
    assert found["events"][0]["version"]["capture_id"] == first
    assert history(past, "https://t.me/museum/6")["object"]["native_id"] == "museum/6"
    with pytest.raises(UsageError, match="no capture of 'example' has"):
        history(past, "https://t.me/museum/7")
    result = cli(past, "history", "--json", "nothing", code=ExitCode.USAGE)
    assert "native_id" in json.loads(result.stdout)["message"]


def test_fr_ver_06_photos_and_titles_of_versions(past: Past) -> None:
    past.capture([page("a", title="Old"), message("m", "Hi", "p"), photo("p")], areas=WHOLE)
    past.capture([page("a", title="New"), message("m", "Hi", "q"), photo("q")], areas=WHOLE)
    past.capture([page("a", title="New"), message("m", "Hi", "q"), photo("q")], areas=WHOLE)
    [_, changed] = history(past, "m")["events"]
    assert changed["fields"] == ["attachments"]
    assert [one["native_id"] for one in changed["attachments"]["added"]] == ["q"]
    assert [one["native_id"] for one in changed["attachments"]["removed"]] == ["p"]
    assert "changed  (attachments; +q; -p)" in cli(past, "history", "m").stdout
    assert "changed  (title, was “Old”)" in cli(past, "history", "a").stdout


def test_fr_ver_06_the_words_that_differ(past: Past) -> None:
    text = "The museum is open every day from {} except Monday"
    for hours in ("9 to 18", "10 to 17"):
        capture = past.capture([page("a", text.format(hours), title="Visit us")], areas=[])
    result = cli(past, "history", "a", "--text")
    assert result.stdout.splitlines()[0].startswith("there     page     a  Visit us  (first seen")
    assert f"{capture}  changed  (text)" in result.stdout
    assert "    The museum is open every day from [-9 to 18-] {+10 to 17+} except" in result.stdout
    assert "museum" not in cli(past, "history", "a").stdout


def test_fr_ver_06_an_id_cannot_write_to_the_terminal(past: Past) -> None:
    past.capture([page("a\x1b[2Jb", title="t\x1b[2J")], areas=[])
    assert "\x1b" not in cli(past, "state").stdout
    assert "\x1b" not in cli(past, "history", "a\x1b[2Jb").stdout


# --- which moment -------------------------------------------------------------------------------


@pytest.fixture
def days(past: Past) -> Iterator[tuple[Past, list[str]]]:
    """Captures at noon of the first, the third and the fifth of January 2026."""
    yield (
        past,
        [
            past.capture(
                [page(f"p{n}") for n in range(number)], areas=[], hour=12 + 48 * number - 48
            )
            for number in (1, 2, 3)
        ],
    )


def test_fr_ver_06_a_day_is_the_last_capture_made_by_its_end(
    days: tuple[Past, list[str]],
) -> None:
    past, [first, second, third] = days
    wanted = {
        "2026-01-01": first,
        "2026-01-02": first,
        "2026-01-03": second,
        "2026-01-04": second,
        "2026-01-05": third,
        "9999-12-31": third,
        None: third,
        str(past.folder(second)): second,
    }
    for at, capture in wanted.items():
        assert state(past, at)["at"]["capture_id"] == capture, at
    for at, words in {
        "2025-12-31": "made by 2025-12-31: the first one is of 2026-01-01T12:00:00Z",
        "2026-02-30": "there is no day 2026-02-30",
        "2026-1-1": "give a capture id",
        "yesterday": "give a capture id",
    }.items():
        with pytest.raises(UsageError, match=words):
            state(past, at)


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="the clock is not set by TZ here")
def test_fr_ver_06_a_day_is_one_of_this_computer(
    past: Past, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = past.capture([page("a")], areas=[], hour=12)
    second = past.capture([page("a")], areas=[], hour=22)  # 2 January, 02:00 in Yerevan
    try:
        for zone, capture in (("Asia/Yerevan", first), ("UTC", second)):
            monkeypatch.setenv("TZ", zone)
            time.tzset()
            assert state(past, "2026-01-01")["at"]["capture_id"] == capture
    finally:
        monkeypatch.undo()
        time.tzset()


def test_fr_ver_06_captures_without_a_state(days: tuple[Past, list[str]]) -> None:
    past, [first, second, third] = days
    other = Past(past.storage, "other")
    with pytest.raises(UsageError, match=r"'other' has no finished capture$"):
        project_state(Storage(past.storage), other.directory)
    foreign = other.capture([page("a")])
    with pytest.raises(UsageError, match="is not a capture of the project example"):
        state(past, foreign)
    damage(past, third)
    found = state(past)
    assert found["at"]["capture_id"] == second
    assert [one["capture"] for one in found["errors"]] == [str(past.folder(third))]
    assert f"warning: not compared: {past.folder(third)}" in cli(past, "state").stderr
    of_the_day = state(past, "2026-01-05")
    assert (of_the_day["at"], of_the_day["errors"]) == (found["at"], found["errors"])
    # it was made later
    assert state(past, second)["errors"] == state(past, "2026-01-04")["errors"] == []
    with pytest.raises(CaptureDamaged):
        state(past, third)
    cli(past, "state", third, code=ExitCode.INVALID)
    damage(past, first)
    past.folder(second).rename(f"{past.folder(second)}.partial")
    with pytest.raises(UsageError, match="is not finished"):
        state(past, second)
    with pytest.raises(UsageError, match="has no finished capture, only 2 damaged"):
        state(past)
    with pytest.raises(UsageError, match=r"made by 2026-01-02, only 1 damaged$"):
        state(past, "2026-01-02")


# --- pages and filters ----------------------------------------------------------------------------


def test_fr_ver_06_pages_have_every_object_once(past: Past) -> None:
    rows = [page(f"p{n}") if n % 3 else file(f"f{n}") for n in range(12)]
    first = past.capture(rows, areas=WHOLE)
    past.capture(rows[2:], areas=WHOLE)
    whole = state(past)
    assert whole["total"] == len(whole["items"]) == 10 and whole["next_cursor"] is None
    assert whole["kinds"] == {
        "page": {"there": 7, "missing": 0, "gone": 1},
        "file": {"there": 3, "missing": 0, "gone": 1},
    }
    for options in ({}, {"kind": "page"}, {"state": "there", "kind": "file"}, {"state": "gone"}):
        expected = names(state(past, **options))
        found: list[str] = []
        cursor = None
        while True:
            document = state(past, limit=2, cursor=cursor, **options)
            assert document["total"] == len(expected) and document["counts"] == whole["counts"]
            found += names(document)
            cursor = document["next_cursor"]
            if cursor is None:
                break
        assert found == expected and len(set(found)) == len(found)
    assert names(state(past, first)) == [one["native_id"] for one in rows]
    for wrong, words in (
        ({"state": "lost"}, "unknown state 'lost'"),
        ({"kind": "thing"}, "unknown kind 'thing'"),
        ({"limit": -1}, "the limit must be 0 or more"),
    ):
        with pytest.raises(UsageError, match=words):
            state(past, **wrong)


def test_fr_ver_06_a_cursor_belongs_to_a_capture(past: Past) -> None:
    first = past.capture([page(f"p{n}") for n in range(5)], areas=[])
    output = cli(past, "state", "--limit", "2").stdout
    more = output.splitlines()[-1].removeprefix("more: add ").split()
    assert more[0] == first
    second = past.capture([page("later")], areas=[])
    # the capture is named, so a later one changes nothing
    found = json.loads(cli(past, "state", *more, "--limit", "2", "--json").stdout)
    assert names(found) == ["p2", "p3"]
    for wrong in ("x", "1", "1:zz", "0.1:0123456789ab"):
        with pytest.raises(UsageError, match="invalid cursor"):
            state(past, first, cursor=wrong)
    with pytest.raises(CapturesChanged):
        state(past, second, cursor=more[-1])
    past.capture([page("earlier")], hour=0)
    with pytest.raises(CapturesChanged):
        state(past, first, cursor=more[-1])


# --- the history of the project -------------------------------------------------------------------


def test_adr_0049_the_history_is_made_when_it_is_needed(days: tuple[Past, list[str]]) -> None:
    past, _ = days
    whole = state(past), history(past, "p0")
    shutil.rmtree(past.storage / "history")
    assert (state(past), history(past, "p0")) == whole


def test_adr_0049_a_history_that_cannot_be_read(
    days: tuple[Past, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    past, _ = days

    def broken(*_: Any) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(History, "standing", broken)
    monkeypatch.setattr(History, "entity", broken)
    for ask in (lambda: state(past), lambda: history(past, "p0")):
        with pytest.raises(HistoryUnavailable, match="disk I/O error"):
            ask()


def test_adr_0049_a_package_that_is_damaged_later(days: tuple[Past, list[str]]) -> None:
    """The history was made while it was whole: what it knows stays, the names are read from
    the captures before."""
    past, [_, _, third] = days
    state(past)
    damage(past, third)
    found = state(past)
    assert names(found) == ["p0", "p1", "p2"]
    assert [one["title"] for one in found["items"]] == ["p0", "p1", None]
    assert [one["capture"] for one in found["errors"]] == [str(past.folder(third))]


# --- all captures of a project (FR-DIFF-04) -----------------------------------------------------


def test_fr_diff_04_what_is_missing_is_counted_apart(past: Past) -> None:
    many = [page(f"p{n}") for n in range(30)]
    past.capture(many, areas=[listing("page")])
    past.capture([page("a")], areas=[listing("page")])  # too much at once
    past.capture([page("a")], areas=[listing("page")])
    past.capture([page("a"), page("p1")], areas=[listing("page")])
    found = timeline(past)["captures"]
    assert [tuple(one["counts"].values()) for one in found] == [
        (30, 0, 0),
        (1, 30, 0),
        (1, 0, 30),
        (2, 0, 29),
    ]
    assert [{what: count for what, count in one["changes"].items() if count} for one in found] == [
        {"new": 30},
        {"new": 1, "missing": 30},
        {"gone": 30},
        {"returned": 1},
    ]


def test_fr_diff_04_every_kind_has_its_line(past: Past) -> None:
    past.capture([page("a")], areas=[])
    second = past.capture([page("a", "other"), page("b"), file("f")], areas=[])
    third = past.capture([page("a", "other")])
    said = json.loads(cli(past, "timeline", "--json").stdout)
    assert said == timeline(past)
    assert said["project"]["name"] == "example" and said["errors"] == []
    assert [one["checked"] for one in said["captures"]] == [True, True, False]
    # a capture that missed a page and a file does not make them fewer
    assert [one["counts"]["there"] for one in said["captures"]] == [1, 3, 3]
    assert list(said["captures"][2]["kinds"]) == ["page", "file"]
    assert list(said["captures"][0]["kinds"]) == ["page"]
    lines = cli(past, "timeline").stdout.splitlines()
    assert [line.split()[:3] for line in lines][1:] == [
        [started(past, second), second, "3"],
        [started(past, third), third, "3"],
    ]
    assert lines[1].endswith("  2 new, 1 changed") and lines[2].endswith("3")
    files = cli(past, "timeline", "--kind", "file").stdout.splitlines()
    assert [line.split()[2:] for line in files] == [["0"], ["1", "1", "new"], ["1"]]
    result = cli(past, "timeline", "--kind", "elephant", code=ExitCode.USAGE)
    assert "unknown kind 'elephant'" in result.output


def test_fr_diff_04_a_project_without_captures_and_one_that_is_damaged(past: Past) -> None:
    assert cli(past, "timeline").stdout == "no finished captures yet\n"
    first = past.capture([page("a")], areas=[])
    second = past.capture([page("a"), page("b")], areas=[])
    third = past.capture([page("a"), page("b"), page("c")], areas=[])
    damage(past, second)
    found = timeline(past)
    assert [(one["capture_id"], one["counts"]["there"]) for one in found["captures"]] == [
        (first, 1),
        (third, 3),
    ]
    assert [one["capture"] for one in found["errors"]] == [str(past.folder(second))]
    assert str(past.folder(second)) in cli(past, "timeline").stderr
