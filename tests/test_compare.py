"""``maruvan captures diff``: what differs between two captures of a project (FR-DIFF-01…03).

What a real source and a real run give is in ``test_compare_sources.py`` (AC-27)."""

from __future__ import annotations

import gzip
import json
import random
import shutil
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from history_fixture import Past, file, folder, line, listing, page, sha256
from maruvan_cli.app import app
from maruvan_core import versions as versions_module
from maruvan_core.compare import compare_captures
from maruvan_core.errors import UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.history import CHANGES, History, HistoryUnavailable
from maruvan_core.storage import Storage

Document = dict[str, Any]


@pytest.fixture
def past(tmp_path: Path) -> Past:
    return Past(tmp_path / "storage")


def diff(past: Past, *captures: str, **options: Any) -> Document:
    return compare_captures(Storage(past.storage), past.directory, captures, **options)


def cli(past: Past, *args: str, code: int = 0) -> Any:
    result = CliRunner().invoke(
        app, ["captures", "diff", "example", *args, "--storage", str(past.storage)]
    )
    assert result.exit_code == code, result.output
    return result


def listed(document: Document) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for item in document["items"]:
        found.setdefault(item["change"], set()).add(item["native_id"])
    return found


def message(native_id: str, text: str = "text", *photos: str, **fields: Any) -> Document:
    return page(native_id, text, kind="message", title=None, attachments=photos, **fields)


def photo(native_id: str, content: str = "photo") -> Document:
    return file(native_id, content, kind="media")


# --- which objects differ ---------------------------------------------------------------


def test_fr_diff_03_new_changed_and_gone_are_listed(past: Past) -> None:
    past.capture([page("a", "one"), page("b"), page("c")], areas=[])
    past.capture([page("a", "two"), page("d"), page("c")], [line("page", "b", "gone")], [])
    found = diff(past)
    assert listed(found) == {"new": {"d"}, "changed": {"a"}, "gone": {"b"}}
    assert found["counts"] == {"new": 1, "changed": 1, "gone": 1, "returned": 0, "missing": 0}
    assert found["kinds"] == {"page": found["counts"]}
    assert found["total"] == 3 and found["next_cursor"] is None and found["errors"] == []
    assert [item["change"] for item in found["items"]] == ["new", "changed", "gone"]


def test_fr_diff_03_a_page_that_a_capture_missed_is_not_gone(past: Past) -> None:
    past.capture([page("a"), page("b")], areas=[])
    past.capture([page("a")], areas=[])
    assert diff(past)["items"] == []


def test_fr_diff_03_what_came_and_went_or_was_changed_back_is_no_difference(past: Past) -> None:
    first = past.capture([page("a", "one"), page("b")], areas=[])
    past.capture([page("a", "two"), page("b"), page("c")], areas=[])
    third = past.capture([page("a", "one")], [line("page", "c", "gone")], [])
    assert diff(past, first, third)["items"] == []
    assert listed(diff(past)) == {"changed": {"a"}, "gone": {"c"}}


def test_fr_diff_03_returned_and_missing(past: Past) -> None:
    many = [page(f"p{number}") for number in range(30)]
    first = past.capture([page("a"), *many], areas=[listing("page")])
    second = past.capture(many, areas=[listing("page")])
    third = past.capture([page("a")], areas=[listing("page")])
    assert listed(diff(past, first, second)) == {"gone": {"a"}}
    lost = {one["native_id"] for one in many}
    assert listed(diff(past, second, third)) == {"returned": {"a"}, "missing": lost}
    assert listed(diff(past, first, third)) == {"missing": lost}
    past.capture([page("a")], areas=[listing("page")])
    assert listed(diff(past)) == {"gone": lost}


def test_fr_diff_03_a_page_that_was_missing_and_is_there_again_did_not_change(past: Past) -> None:
    many = [page(f"p{number}") for number in range(30)]
    past.capture(many, areas=[listing("page")])
    second = past.capture([], areas=[listing("page")])
    past.capture([page("p0", "two"), *many[1:]], areas=[listing("page")])
    assert listed(diff(past, second)) == {"changed": {"p0"}}


def test_fr_diff_03_missing_at_both_moments_is_no_difference(past: Past) -> None:
    many = [page(f"p{number}") for number in range(30)]
    past.capture(many, areas=[listing("page")])
    second = past.capture([], areas=[listing("page")])
    past.capture(many, areas=[listing("page")])
    fourth = past.capture([], areas=[listing("page")])
    assert past.changes(fourth) == {"missing": 30}
    assert diff(past, second, fourth)["items"] == []


def test_fr_diff_03_the_version_is_known_when_a_capture_only_names_it(past: Past) -> None:
    past.capture([page("a", "one")], areas=[])
    past.capture((), [line("page", "a", "gone")], [])
    third = past.capture((), [line("page", "a", "same")], [])
    past.capture([page("a", "two")], areas=[])
    fifth = past.capture([page("a", "one")], areas=[])
    assert past.events("page", "a") == ["new", "gone", "returned", "changed", "changed"]
    assert diff(past, third, fifth)["items"] == []


def test_fr_diff_03_a_version_that_nobody_saved_then(past: Past) -> None:
    """The first capture named the page and did not save it; the first one that did tells what
    it was like."""
    past.capture([page("a")], areas=[])
    second = past.capture([page("a")], [line("page", "b", "there")], [])
    third = past.capture([page("a"), page("b", "one")], areas=[])
    fourth = past.capture([page("a"), page("b", "two")], areas=[])
    assert past.events("page", "b") == ["new", "seen", "changed"]
    assert diff(past, second, third)["items"] == []
    [item] = diff(past, second, fourth)["items"]
    assert (item["change"], item["fields"]) == ("changed", ["text"])
    assert item["before"]["capture_id"] == third


def test_fr_diff_03_the_first_of_entities_with_one_id_is_shown(past: Past) -> None:
    past.capture([page("a", title="First"), page("a", title="Second")])
    past.capture([page("a", title="Third"), page("a", title="Second"), page("b")])
    items = {one["native_id"]: one for one in diff(past)["items"]}
    assert items["a"]["before"]["title"] == "First" and items["a"]["title"] == "Third"


def test_fr_diff_03_what_was_only_named_before_is_not_new(past: Past) -> None:
    """The first capture did not say what it left out, so the file may have been there."""
    first = past.capture([file("a")])
    past.capture([file("a")], [line("file", "b", "there")], [listing("file")])
    past.capture([file("a"), file("b", "one")], areas=[listing("file")])
    fourth = past.capture([file("a"), file("b", "two")], areas=[listing("file")])
    fifth = past.capture([file("a")], areas=[listing("file")])
    found = diff(past, first, fourth)
    assert listed(found) == {"changed": {"b"}}
    [item] = found["items"]
    assert item["before"]["file"]["sha256"] == sha256("one")
    assert listed(diff(past, first, fifth)) == {"gone": {"b"}}


def test_fr_diff_02_files_are_compared_by_their_hash(past: Past) -> None:
    past.capture([folder("d/"), file("d/a", "one"), file("d/b"), file("d/c", None, listed="1")])
    past.capture([folder("d/"), file("d/a", "two"), file("d/b"), file("d/c", "saved")])
    [item] = diff(past)["items"]
    assert (item["change"], item["native_id"], item["fields"]) == ("changed", "d/a", ["content"])
    assert item["before"]["file"] == {"size": 1, "sha256": sha256("one")}
    assert item["after"]["file"] == {"size": 1, "sha256": sha256("two")}


def test_fr_diff_02_a_file_that_is_only_in_a_warc_record_has_a_hash(past: Past) -> None:
    def document(content: str) -> Document:
        return {
            **file("paper.pdf", content),
            "file": None,
            "extra": {"size": 7},
            "raw_ref": {"artifact": "data/web/archive/a.warc.gz", "locator": "offset:10"},
        }

    past.capture([document("one")])
    past.capture([document("two")])
    [item] = diff(past)["items"]
    assert item["after"]["file"] == {"size": 7, "sha256": sha256("two")}


def test_fr_diff_02_only_what_both_captures_have_is_compared(past: Past) -> None:
    past.capture([file("a", None, listed="1"), file("b", None, listed="1")])
    past.capture([file("a", "saved", title="new name"), file("b", None, listed="2")])
    items = {one["native_id"]: one for one in diff(past)["items"]}
    assert items["a"]["fields"] == ["title"] and items["a"]["before"]["file"] is None
    assert items["b"]["fields"] == ["content"]


def test_fr_diff_03_returned_with_another_photo(past: Past) -> None:
    past.capture([message("m/1", "text", "m/1/a"), photo("m/1/a")], areas=[])
    second = past.capture((), [line("message", "m/1", "gone")], [])
    third = past.capture([message("m/1", "text", "m/1/b"), photo("m/1/b")], areas=[])
    [item] = diff(past, second, third, kind="message")["items"]
    assert (item["change"], item["fields"]) == ("returned", ["attachments"])
    assert past.events("message", "m/1") == ["new", "gone", "returned"]


def test_fr_diff_03_returned_when_no_capture_had_saved_it(past: Past) -> None:
    past.capture([page("a")], areas=[])
    past.capture([page("a")], [line("page", "b", "there")], [])
    past.capture([page("a")], [line("page", "b", "gone")], [])
    past.capture([page("a"), page("b")], areas=[])
    [item] = diff(past)["items"]
    assert item["change"] == "returned" and item["before"] is None and item["after"]


def test_fr_diff_03_another_photo_is_a_change_until_the_first_is_back(past: Past) -> None:
    first = past.capture([message("m/1", "text", "m/1/a"), photo("m/1/a")], areas=[])
    second = past.capture([message("m/1", "text", "m/1/b"), photo("m/1/b")], areas=[])
    third = past.capture([message("m/1", "text", "m/1/a"), photo("m/1/a")], areas=[])
    [item] = diff(past, first, second, kind="message")["items"]
    assert item["fields"] == ["attachments"]
    assert item["attachments"] == {
        "added": [{"kind": "media", "native_id": "m/1/b", "title": "b"}],
        "removed": [{"kind": "media", "native_id": "m/1/a", "title": "a"}],
    }
    assert past.changes(third) == {"changed": 1}
    assert len(diff(past, second, third, kind="message")["items"]) == 1
    assert diff(past, first, third, kind="message")["items"] == []


def test_fr_diff_03_a_photo_that_is_only_not_saved_is_no_change(past: Past) -> None:
    past.capture([message("m/1")], [line("media", "m/1/a", "there")], [])
    second = past.capture([message("m/1", "text", "m/1/a"), photo("m/1/a")], areas=[])
    third = past.capture([message("m/1", "new")], [line("media", "m/1/a", "there")], [])
    assert past.changes(second) == {}
    [item] = diff(past, second, third)["items"]
    assert item["fields"] == ["text"] and "attachments" not in item
    fourth = past.capture([message("m/1", "newer", "m/1/a"), photo("m/1/a")], areas=[])
    [item] = diff(past, third, fourth)["items"]
    assert item["fields"] == ["text"]
    # the photo itself is deleted
    fifth = past.capture([message("m/1", "newest")], [line("media", "m/1/a", "gone")], [])
    items = diff(past, fourth, fifth)["items"]
    assert [one["fields"] for one in items if one["kind"] == "message"] == [["text", "attachments"]]


def test_fr_diff_03_attachments_of_captures_that_do_not_report_are_not_compared(
    past: Past,
) -> None:
    past.capture([message("m/1", "text", "m/1/a"), photo("m/1/a")])
    past.capture([message("m/1", "new")])
    [item] = diff(past)["items"]
    assert item["fields"] == ["text"]


def _truth(states: list[Document], first: int, last: int) -> dict[str, tuple[str, set[str]]]:
    """What differs between two states of a source: the change and the fields by name."""
    found = {}
    for name in {name for state in states[: last + 1] for name in state}:
        before, after = states[first].get(name), states[last].get(name)
        if before is None and after is not None:
            earlier = [state[name] for state in states[:first] if name in state]
            fields = {key for key in after if earlier and earlier[-1][key] != after[key]}
            found[name] = ("returned" if earlier else "new", fields)
        elif before is not None and after is None:
            found[name] = ("gone", set())
        elif before is not None and after is not None and before != after:
            found[name] = ("changed", {key for key in after if before[key] != after[key]})
    return found


@pytest.mark.parametrize("seed", range(12))
def test_ac_27_every_pair_of_captures_tells_what_the_source_did(past: Past, seed: int) -> None:
    rnd = random.Random(seed)
    names = {
        **{f"page{number}": "page" for number in range(5)},
        **{f"file{number}": "file" for number in range(4)},
        **{f"chat/{number}": "message" for number in range(3)},
    }

    def version(name: str) -> Document:
        if names[name] == "file":
            return {"content": rnd.choice("xyz")}
        found = {"text": rnd.choice(["one", "two"])}
        if names[name] == "page":
            return {**found, "title": rnd.choice(["A", "B"])}
        return {**found, "attachments": frozenset(rnd.sample("ab", rnd.randint(0, 2)))}

    def entities(name: str, value: Document) -> list[Document]:
        if names[name] == "file":
            return [file(name, value["content"])]
        if names[name] == "page":
            return [page(name, value["text"], title=value["title"])]
        photos = [f"{name}/{one}" for one in sorted(value["attachments"])]
        return [message(name, value["text"], *photos), *map(photo, photos)]

    states: list[Document] = [{name: version(name) for name in names if rnd.random() < 0.7}]
    captures = []
    whole = [listing("page", "file", "message", "media")]
    for number in range(6):
        if number:
            state = {}
            for name in names:
                there = name in states[-1]
                if there and rnd.random() < 0.6:
                    state[name] = states[-1][name]
                elif rnd.random() < (0.6 if there else 0.4):
                    state[name] = version(name)
            states.append(state)
        rows, lines = [], []
        for name, value in states[-1].items():
            made = entities(name, value)
            # what did not change may only be named, as in an incremental capture
            if number and states[-2].get(name) == value and rnd.random() < 0.4:
                lines += [line(one["kind"], one["native_id"], "same") for one in made]
            else:
                rows += made
        captures.append(past.capture(rows, lines, whole))
    for last in range(1, len(states)):
        for first in range(last):
            document = diff(past, captures[first], captures[last], texts=True)
            items = {one["native_id"]: one for one in document["items"] if one["kind"] != "media"}
            truth = _truth(states, first, last)
            assert {name: one["change"] for name, one in items.items()} == {
                name: change for name, (change, _) in truth.items()
            }, (first, last)
            for name, (change, fields) in truth.items():
                item = items[name]
                assert set(item.get("fields", ())) == fields, (first, last, name)
                assert (item["before"] is None) == (change == "new")
                assert (item["after"] is None) == (change == "gone")
                assert ("places" in item) == ("text" in fields)
                if names[name] == "file" and change != "gone":
                    content = states[last][name]["content"]
                    assert item["after"]["file"]["sha256"] == sha256(content)


# --- what is told of an object ------------------------------------------------------------


def test_fr_diff_01_the_words_that_differ_are_shown(past: Past) -> None:
    text = "Open every day.\nThe museum is open from 9 to 18.\nTickets are sold online."
    past.capture([page("a", text, title="Museum")])
    past.capture([page("a", text.replace("9 to 18", "10 to 19"), title="The museum")])
    [item] = diff(past)["items"]
    assert item["fields"] == ["title", "text"] and "places" not in item
    assert (item["before"]["title"], item["after"]["title"]) == ("Museum", "The museum")
    [item] = diff(past, texts=True)["items"]
    assert item["places"] == [
        [
            {"op": "same", "text": "Open every day.\nThe museum is open from "},
            {"op": "removed", "text": "9 to 18. "},
            {"op": "added", "text": "10 to 19.\n"},
            {"op": "same", "text": "Tickets are sold online.\n"},
        ]
    ]
    output = cli(past, "--text").stdout
    assert "[-9 to 18.-] {+10 to 19.+}" in output
    assert "(title, was “Museum”; text)" in output


def test_ac_27_both_versions_can_be_opened(past: Past) -> None:
    """The ids lead to the entity of each version, also when a capture in between only said
    that nothing changed."""
    first = past.capture([page("a", "one"), page("b", "one")], areas=[])
    second = past.capture((), [line("page", "a", "same"), line("page", "b", "same")], [])
    third = past.capture([page("a", "two")], [line("page", "b", "gone")], [])
    by_id = {}
    for capture in (first, third):
        entities = past.folder(capture) / "data/normalized/entities.jsonl.gz"
        for row in map(json.loads, gzip.decompress(entities.read_bytes()).splitlines()):
            by_id[capture, row["id"]] = row
    items = {one["native_id"]: one for one in diff(past, second, third, texts=True)["items"]}
    changed, gone = items["a"], items["b"]
    before = by_id[changed["before"]["capture_id"], changed["before"]["entity_id"]]
    after = by_id[changed["after"]["capture_id"], changed["after"]["entity_id"]]
    assert (before["text"], after["text"]) == ("one", "two")
    assert by_id[first, gone["before"]["entity_id"]]["native_id"] == "b"
    assert gone["after"] is None and changed["places"]


def test_fr_diff_03_a_message_is_shown_by_its_text(past: Past) -> None:
    past.capture([message("m/1")])
    long = "first line\nsecond \x1b[31mline " + "word " * 100
    past.capture([message("m/1"), message("m/2", long, url="https://t.me/m/2")])
    [item] = diff(past)["items"]
    assert item["title"] is None and item["url"] == "https://t.me/m/2"
    assert item["snippet"].startswith("first line second [31mline word")
    assert len(item["snippet"]) == versions_module.TITLE_CHARS
    output = cli(past).stdout
    assert "“first line second" in output and "\x1b" not in output


def test_fr_diff_03_an_object_that_no_capture_saved_is_listed_by_its_id(past: Past) -> None:
    past.capture([file("a")], [line("file", "b", "there")], [listing("file")])
    past.capture([file("a")], [line("file", "c", "there")], [listing("file")])
    items = {one["native_id"]: one for one in diff(past)["items"]}
    assert {name: one["change"] for name, one in items.items()} == {"b": "gone", "c": "new"}
    assert items["b"]["before"] is None and items["c"]["after"] is None
    assert items["c"]["title"] is None
    assert "gone      file     b\n" in cli(past).stdout


# --- which captures -------------------------------------------------------------------------


def test_fr_diff_03_an_id_cannot_write_to_the_terminal(past: Past) -> None:
    past.capture([page("a")])
    name = "b\ngone      page     a\u202e\x07"
    past.capture([page("a"), page(name, title=None)])
    assert diff(past)["items"][0]["native_id"] == name
    output = cli(past).stdout
    assert "\ngone" not in output and "\u202e" not in output and "\x07" not in output


@pytest.fixture
def three(past: Past) -> Iterator[tuple[Past, list[str]]]:
    yield (
        past,
        [
            past.capture([page(f"p{one}") for one in range(number)], areas=[])
            for number in (1, 2, 3)
        ],
    )


def test_fr_diff_03_the_captures_that_are_compared(three: tuple[Past, list[str]]) -> None:
    past, [first, second, third] = three

    def sides(*captures: str) -> tuple[str, str]:
        found = diff(past, *captures)
        return found["from"]["capture_id"], found["to"]["capture_id"]

    assert sides() == (second, third)
    assert sides(first) == (first, third)
    assert sides(first, second) == sides(second, first) == (first, second)
    assert sides(str(past.folder(first)), second) == (first, second)
    found = diff(past)
    assert found["project"] == {
        "id": past.project_id,
        "name": "example",
        "collection": "default",
    }
    assert found["to"] == {
        "capture_id": third,
        "path": str(past.folder(third)),
        "started_at": "2026-01-01T03:00:00Z",
        "status": "complete",
        "strategy": "web.site.http",
        "checked": True,
    }


def test_fr_diff_03_captures_that_cannot_be_compared(three: tuple[Past, list[str]]) -> None:
    past, [first, second, third] = three
    other = Past(past.storage, "other")
    foreign = other.capture([page("a")])
    wrong = {
        (third,): "is the last capture",
        (first, first): "two different captures",
        (foreign,): "is not a capture of the project example",
        ("cap_01JDX0A1B2C3D4E5F6G7H8J9KM",): "not found",
        ("example",): "give a capture id",
        ("cap_*",): "give a capture id",
        (first, second, third): "two captures at most",
    }
    for captures, words in wrong.items():
        with pytest.raises(UsageError, match=words):
            diff(past, *captures)
    unfinished = past.folder(second)
    unfinished.rename(unfinished.with_name(unfinished.name + ".partial"))
    with pytest.raises(UsageError, match="is not finished"):
        diff(past, second)
    assert diff(past)["from"]["capture_id"] == first
    with pytest.raises(UsageError, match="has 1 finished capture: two are needed"):
        compare_captures(Storage(past.storage), other.directory)
    result = cli(past, "--json", first, first, code=ExitCode.USAGE)
    assert json.loads(result.stdout)["exit_code"] == ExitCode.USAGE


def damage(past: Past, capture: str) -> None:
    (past.folder(capture) / "data/normalized/entities.jsonl.gz").write_bytes(b"not gzip")


def test_adr_0049_a_damaged_capture_takes_no_part(three: tuple[Past, list[str]]) -> None:
    past, [first, second, third] = three
    damage(past, second)
    found = diff(past)
    assert (found["from"]["capture_id"], found["to"]["capture_id"]) == (first, third)
    assert listed(found) == {"new": {"p1", "p2"}}
    assert [one["capture"] for one in found["errors"]] == [str(past.folder(second))]
    result = cli(past)
    assert f"warning: not compared: {past.folder(second)}" in result.stderr
    result = cli(past, second, code=ExitCode.INVALID)
    assert "is damaged and cannot be compared" in result.output


def test_fr_diff_03_a_package_that_is_damaged_later_leaves_the_list(
    three: tuple[Past, list[str]],
) -> None:
    """The history was made while it was whole."""
    past, [first, _, third] = three
    diff(past)
    damage(past, third)
    found = diff(past, first)
    assert listed(found) == {"new": {"p1", "p2"}}
    assert found["errors"] and found["errors"][0]["capture"] == str(past.folder(third))
    # what the capture before has of them is read from there
    names = {one["native_id"]: one["title"] for one in found["items"]}
    assert names == {"p1": "p1", "p2": None}


def test_fr_diff_03_the_captures_say_what_they_can_prove(past: Past) -> None:
    first = past.capture([page("a")])
    second = past.capture([page("a")])
    result = cli(past)
    assert "no differences" in result.stdout
    assert f"{second} does not say all that it checked" in result.stderr
    third = past.capture([page("a")], areas=[])
    assert "note:" not in cli(past).stderr
    path = past.folder(third) / "maruvan.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**manifest, "status": "partial"}), encoding="utf-8")
    assert f"{third} is partial" in cli(past, first).stderr
    result = CliRunner().invoke(
        app, ["-q", "captures", "diff", "example", "--storage", str(past.storage)]
    )
    assert result.exit_code == 0 and result.stderr == ""


# --- pages and filters ------------------------------------------------------------------------


@pytest.fixture
def many(past: Past) -> Past:
    old = [page(f"old{one}") for one in range(5)]
    past.capture([*old, *(file(f"f{one}") for one in range(9))], areas=[])
    lost = [line("page", one["native_id"], "gone") for one in old]
    files = [file(f"f{one}", "new") for one in range(9)]
    past.capture([*(page(f"p{one}") for one in range(7)), *files], lost, [])
    return past


def test_fr_diff_03_pages_have_every_object_once(many: Past) -> None:
    whole = [(one["change"], one["native_id"]) for one in diff(many)["items"]]
    assert len(whole) == 21
    assert [one for one, _ in whole] == ["new"] * 7 + ["changed"] * 9 + ["gone"] * 5
    for limit in (1, 4, 7, 20, 21, 22):
        found: list[tuple[str, str]] = []
        cursor = None
        while True:
            document = diff(many, limit=limit, cursor=cursor)
            found += [(one["change"], one["native_id"]) for one in document["items"]]
            assert document["total"] == 21 and len(document["items"]) <= limit
            cursor = document["next_cursor"]
            if cursor is None:
                break
            assert len(document["items"]) == limit
        assert found == whole


def test_fr_diff_03_the_filters(many: Past) -> None:
    counts = diff(many)["counts"]
    for options, total in (
        ({"kind": "page"}, 12),
        ({"change": "changed"}, 9),
        ({"kind": "page", "change": "gone"}, 5),
        ({"kind": "folder"}, 0),
    ):
        found = diff(many, limit=3, **options)
        assert found["total"] == total and found["counts"] == counts
        assert len(found["items"]) == min(3, total)
        for item in found["items"]:
            assert all(item[name] == value for name, value in options.items())
    for wrong in ({"kind": "thing"}, {"change": "seen"}, {"limit": 0}):
        with pytest.raises(UsageError):
            diff(many, **wrong)
    assert cli(many, "--change", "gone", "--kind", "page").stdout.count("\ngone ") == 5
    assert set(CHANGES) == set(counts)


def test_fr_diff_03_a_cursor_belongs_to_two_captures(many: Past) -> None:
    before = [many.folder(one["capture_id"]) for one in (diff(many)["from"], diff(many)["to"])]
    output = cli(many, "--limit", "2").stdout
    more = output.splitlines()[-1].removeprefix("more: add ").split()
    assert more[:2] == [one.name[one.name.index("cap_") :] for one in before]
    many.capture([page("later")], areas=[])
    # the two captures are named, so a later one changes nothing
    second = json.loads(cli(many, *more, "--limit", "2", "--json").stdout)
    assert [one["native_id"] for one in second["items"]] == ["p2", "p3"]
    for wrong in ("x", "0.1", "0.1:zz", more[-1] + "0"):
        with pytest.raises(UsageError, match="invalid cursor"):
            diff(many, cursor=wrong)
    with pytest.raises(UsageError, match="start again without it"):
        diff(many, cursor=more[-1])  # of the last two, which are others now
    between = many.capture([page("later")], areas=[])
    cursor = diff(many, more[0], between, limit=1)["next_cursor"]
    with pytest.raises(UsageError, match="start again without it"):
        diff(many, more[1], between, cursor=cursor)
    # an earlier capture that is imported changes the numbers of the objects
    many.capture([page("earlier")], hour=0)
    with pytest.raises(UsageError, match="start again without it"):
        diff(many, *more[:2], cursor=more[-1])


# --- the history --------------------------------------------------------------------------------


def test_adr_0049_a_history_that_cannot_be_read(
    three: tuple[Past, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    past, _ = three

    def broken(self: History, first: str, last: str) -> Iterator[Any]:
        raise sqlite3.OperationalError("disk I/O error")
        yield

    monkeypatch.setattr(History, "between", broken)
    with pytest.raises(HistoryUnavailable, match="disk I/O error"):
        diff(past)
    assert "disk I/O error" in cli(past, code=ExitCode.ERROR).output


def test_adr_0049_the_comparison_makes_the_history_it_needs(
    three: tuple[Past, list[str]],
) -> None:
    past, _ = three
    whole = diff(past)
    shutil.rmtree(past.storage / "history")
    assert diff(past) == whole
