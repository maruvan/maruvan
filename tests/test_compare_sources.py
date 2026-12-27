"""``maruvan captures diff`` over captures of sources that change (AC-27): a website, a folder
with files, the records of a CMS and a feed. The lists are what was done to the source, and
``maruvan captures state`` says what the source had each time (FR-VER-06)."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from blog_fixture import Blog
from chats_fixture import Preview
from folders_fixture import Ftp, Source
from maruvan_cli.app import app
from pages_fixture import Website

Lists = dict[str, set[str]]


def website(directory: Path) -> tuple[Source, list[Callable[[], None]]]:
    site = Website(directory)

    def start() -> None:
        site.put("/a", "/b", "/c", "/files/one.txt")

    def second() -> None:
        site.drop("/b", "/files/one.txt")
        site.put("/new")
        site.pages["/a"] = "The museum is open from 10 to 19."

    def third() -> None:
        site.put("/b")
        site.drop("/new")
        site.pages["/c"] = "Another text"

    return site, [start, second, third]


def files(directory: Path) -> tuple[Source, list[Callable[[], None]]]:
    ftp = Ftp(directory)

    def start() -> None:
        ftp.set({"a.txt": b"one", "b.txt": b"two", "docs": {"c.txt": b"three"}})

    def second() -> None:
        ftp.set({"a.txt": b"other", "docs": {"c.txt": b"three", "new.txt": b"new"}})

    def third() -> None:
        ftp.set({"a.txt": b"other", "b.txt": b"two", "docs": {"c.txt": b"four"}})

    return ftp, [start, second, third]


def cms(directory: Path) -> tuple[Source, list[Callable[[], None]]]:
    blog = Blog(directory)

    def start() -> None:
        blog.put("posts/1", "posts/2", "posts/3", "pages/11", "categories/5")

    def second() -> None:
        blog.put("posts/1", "posts/3", "posts/4", "pages/11", "categories/5", posts_1="Other")

    def third() -> None:
        blog.put("posts/1", "posts/2", "posts/3", "pages/11", "categories/5", pages_11="New")
        blog.put(*blog.records, posts_1="Record posts/1")

    return blog, [start, second, third]


def feed(directory: Path) -> tuple[Source, list[Callable[[], None]]]:
    channel = Preview(directory)

    def start() -> None:
        channel.put(*range(1, 13))

    def second() -> None:
        channel.drop(3, 7)
        channel.put(13, m5="Another text")

    def third() -> None:
        channel.put(3, m9="Another text")
        channel.drop(13)

    return channel, [start, second, third]


# what was done between the first and the second capture, the second and the third, and both
EXPECTED: dict[str, tuple[Lists, Lists, Lists]] = {
    "website": (
        {"new": {"/new"}, "changed": {"/a"}, "gone": {"/b", "/files/one.txt"}},
        {"changed": {"/c"}, "gone": {"/new"}, "returned": {"/b"}},
        {"changed": {"/a", "/c"}, "gone": {"/files/one.txt"}},
    ),
    "files": (
        {"new": {"docs/new.txt"}, "changed": {"a.txt"}, "gone": {"b.txt"}},
        {"changed": {"docs/c.txt"}, "gone": {"docs/new.txt"}, "returned": {"b.txt"}},
        {"changed": {"a.txt", "docs/c.txt"}},
    ),
    "cms": (
        {"new": {"posts/4"}, "changed": {"posts/1"}, "gone": {"posts/2"}},
        {
            "changed": {"posts/1", "pages/11"},
            "gone": {"posts/4"},
            "returned": {"posts/2"},
        },
        {"changed": {"pages/11"}},
    ),
    "feed": (
        {"new": {"13"}, "changed": {"5"}, "gone": {"3", "7"}},
        {"changed": {"9"}, "gone": {"13"}, "returned": {"3"}},
        {"changed": {"5", "9"}, "gone": {"7"}},
    ),
}


@pytest.fixture(params=[website, files, cms, feed], ids=lambda make: make.__name__)
def compared(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, Source, list[str]]]:
    """A source and its three captures."""
    if request.param is cms and sys.platform == "win32":
        pytest.skip("the fake wparc is a script")
    source, steps = request.param(tmp_path)
    captures = []
    with source.serve(monkeypatch):
        for step in steps:
            step()
            result = source.run()
            assert result.exit_code == 0, result.message
            captures.append(source.capture_id)
        yield request.param.__name__, source, captures


def ask(source: Source, command: str, *args: str) -> Any:
    result = CliRunner().invoke(
        app, ["captures", command, "folders", *args, "--json", "--storage", str(source.storage)]
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def diff(source: Source, *args: str) -> Any:
    return ask(source, "diff", *args)


def lists(source: Source, document: Any) -> Lists:
    found: Lists = {}
    for item in document["items"]:
        name = source.names[item["kind"], item["native_id"]]
        found.setdefault(item["change"], set()).add(name)
    return found


def test_ac_27_the_lists_are_what_the_source_did(
    compared: tuple[str, Source, list[str]],
) -> None:
    name, source, [first, second, third] = compared
    once, twice, both = EXPECTED[name]
    assert lists(source, diff(source, first, second)) == once
    # what the last run said about itself, and what is compared without naming captures
    assert lists(source, diff(source)) == twice == source.events()
    assert lists(source, diff(source, first)) == both
    for item in diff(source, first, "--text")["items"]:
        versions = {"new": {"after"}, "gone": {"before"}}.get(item["change"], {"before", "after"})
        assert {side for side in ("before", "after") if item[side] is not None} == versions
        assert item["title"] or item["snippet"]
        if item["change"] == "changed":
            assert item["fields"]
            assert ("places" in item) == ("text" in item["fields"])
        if item["kind"] == "file":
            assert all(item[side]["file"]["sha256"] for side in versions)
    assert third == source.capture_id


# what the source had at first; what it had later follows from EXPECTED
START = {
    "website": {"/", "/a", "/b", "/c", "/files/one.txt"},
    "files": {"a.txt", "b.txt", "docs", "docs/c.txt"},
    "cms": {"posts/1", "posts/2", "posts/3", "pages/11", "categories/5"},
    "feed": {str(number) for number in range(1, 13)},
}
ROOTS = {"website": set(), "files": {"/"}, "cms": set(), "feed": {"None"}}


def test_fr_ver_06_the_state_is_what_the_source_had(
    compared: tuple[str, Source, list[str]],
) -> None:
    name, source, captures = compared
    had = set(START[name])
    for capture, changes in zip(captures, [{}, *EXPECTED[name][:2]], strict=True):
        had |= changes.get("new", set()) | changes.get("returned", set())
        had -= changes.get("gone", set())
        found = ask(source, "state", capture)
        listed = {source.names.get((one["kind"], one["native_id"])) for one in found["items"]}
        # the channel, the folder itself and the photos have no name of their own here
        assert {str(one).rstrip("/") or "/" for one in listed} - ROOTS[name] == had
        assert found["counts"]["there"] == found["total"] and not found["counts"]["missing"]
        assert all(one["version"] is not None for one in found["items"])
    # when each object came, changed and went
    for item in ask(source, "state", "--limit", "1000")["items"]:
        place = source.names.get((item["kind"], item["native_id"]))
        told = ask(source, "history", item["native_id"], "--kind", item["kind"])
        if place in had:
            assert {(one["event"], one["capture_id"]) for one in told["events"]} == {
                ("new", captures[0]),
                *(
                    (change, capture)
                    for capture, changes in zip(captures[1:], EXPECTED[name], strict=False)
                    for change, places in changes.items()
                    if place in places
                ),
            }
