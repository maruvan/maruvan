"""Changing a project file (FR-PRJ-03, AC-29, ADR-0055): only the lines of the change are others,
whoever wrote the file."""

from __future__ import annotations

import copy
import difflib
import io
import random
from collections.abc import Callable
from typing import Any

import pytest
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedSeq
from ruamel.yaml.error import YAMLError

from maruvan_core import project_edit
from maruvan_core.errors import UsageError
from maruvan_core.project_edit import put_section, rewrite
from maruvan_core.transfer import merge_patch

HAND = """\
---
# mine
maruvan: "1.0"
kind:   project
title: 'It''s'   # why
description: >
  A long
  text

# what it is about
tags: [ "a",  b ]
credentials:
- telegram:main
limits: {max_bytes: 10GB,   max_items: 5}   # both

target:
    url: https://example.org/    # deep
    type: website

schedule:  # often
    every: 1d
    window: {start: "22:00", end: "06:00"}

# how
strategy:
    id: web.site.http
    options:
        # calendars
        exclude:
        - "^https://x/"   # calendar
        - b
        # not more
        max_pages: 10
# the end
"""


def changed(change: Callable[[Any], None], text: str = HAND) -> list[str]:
    """The lines that an edit took out and put in."""
    lines = difflib.unified_diff(
        text.splitlines(), rewrite(text, change).splitlines(), lineterm="", n=0
    )
    return [line for line in lines if not line.startswith(("---", "+++", "@@"))]


def options(document: Any) -> Any:
    return document["strategy"]["options"]


@pytest.mark.parametrize(
    ("change", "lines"),
    [
        (
            lambda d: d.update(title="New: one"),
            ["-title: 'It''s'   # why", "+title: 'New: one'   # why"],
        ),
        (
            lambda d: d.update(title="one\ntwo\n"),
            ["-title: 'It''s'   # why", "+title: |   # why", "+    one", "+    two"],
        ),
        (lambda d: d["tags"].append("c, d"), ['-tags: [ "a",  b ]', "+tags: [\"a\", b, 'c, d']"]),
        (
            lambda d: d["limits"].pop("max_items"),
            [
                "-limits: {max_bytes: 10GB,   max_items: 5}   # both",
                "+limits: {max_bytes: 10GB}   # both",
            ],
        ),
        (
            lambda d: put_section(d, "schedule", None),
            [
                "-schedule:  # often",
                "-    every: 1d",
                '-    window: {start: "22:00", end: "06:00"}',
                "-",
            ],
        ),
        (
            lambda d: d["schedule"]["window"].update(start="23:00"),
            [
                '-    window: {start: "22:00", end: "06:00"}',
                '+    window: {start: "23:00", end: "06:00"}',
            ],
        ),
        (lambda d: options(d)["exclude"].insert(1, "new: x"), ["+        - 'new: x'"]),
        (lambda d: options(d)["exclude"].insert(0, "first"), ["+        - first"]),
        (lambda d: options(d)["exclude"].pop(0), ['-        - "^https://x/"   # calendar']),
        (
            lambda d: options(d).update(exclude=[]),
            [
                "-        exclude:",
                '-        - "^https://x/"   # calendar',
                "-        - b",
                "+        exclude: []",
            ],
        ),
        (
            lambda d: options(d).update(max_pages=20),
            ["-        max_pages: 10", "+        max_pages: 20"],
        ),
        (lambda d: options(d).pop("max_pages"), ["-        max_pages: 10"]),
        (lambda d: options(d).update(depth=True), ["+        depth: true"]),
        (lambda d: d["credentials"].append("a:b"), ["+- a:b"]),
        # a section goes to its place among the others, with the indentation of this file
        (lambda d: d.update(rights="CC0"), ["+rights: CC0"]),
        (
            lambda d: d.update(notify={"min_changes": 3, "kinds": ["a"]}),
            ["+notify:", "+    min_changes: 3", "+    kinds:", "+    - a"],
        ),
    ],
)
def test_fr_prj_03_an_edit_changes_only_its_own_lines(
    change: Callable[[Any], None], lines: list[str]
) -> None:
    found = changed(change)
    # `difflib` may count the empty line before a section instead of the one after it
    assert sorted(found) == sorted(lines) or found == [one for one in lines if one != "-"]


def test_fr_prj_03_a_comment_above_the_next_section_stays() -> None:
    text = "schedule:\n  every: 1d\n\n# who may use it\nrights: CC0\n"
    assert rewrite(text, lambda d: put_section(d, "schedule", None)) == (
        "\n# who may use it\nrights: CC0\n"
    )
    text = "limits:\n  max_items: 5\n  # not more than a disk has\n  max_bytes: 10GB\n"
    assert rewrite(text, lambda d: d["limits"].pop("max_items")) == (
        "limits:\n  # not more than a disk has\n  max_bytes: 10GB\n"
    )


def test_fr_prj_03_new_sections_have_their_order() -> None:
    text = "title: a\n# where\ntarget:\n  url: x\nlimits:\n  max_items: 1\n"
    new = rewrite(text, lambda d: d.update(keep={"last": 1}, rights="r", language="ru", zz=1))
    assert new == (
        "title: a\nlanguage: ru\nrights: r\n# where\ntarget:\n  url: x\n"
        "limits:\n  max_items: 1\nkeep:\n  last: 1\nzz: 1\n"
    )


def test_fr_prj_03_nothing_changes_without_a_change() -> None:
    assert rewrite(HAND, lambda d: d.update(title="It's")) == HAND
    assert merge_patch(HAND, {"title": "It's", "rights": None, "network": {"proxy": None}}) == HAND
    # 1 is not true
    assert rewrite("a: 1\n", lambda d: d.update(a=True)) == "a: true\n"
    # a file without a newline at its end, and one with a byte order mark
    assert rewrite("title: a", lambda d: d.update(rights="b")) == "title: a\nrights: b\n"
    assert rewrite("\ufefftitle: a\n", lambda d: d.update(title="b")) == "\ufefftitle: b\n"


def test_fr_prj_03_a_section_goes_with_its_last_field() -> None:
    text = 'maruvan: "1.0"\nlimits:\n  max_items: 5\ntitle: a\n'
    assert merge_patch(text, {"limits": {"max_items": None}}) == 'maruvan: "1.0"\ntitle: a\n'
    assert merge_patch('{"maruvan": "1.0", "title": "a"}', {"title": "b"}) == (
        '{\n  "maruvan": "1.0",\n  "title": "b"\n}\n'
    )
    # a field of a newer format raises the version, in the quotes that are there
    assert merge_patch(text, {"keep": {"last": 3}}).startswith('maruvan: "1.3"\nlimits:')


def test_fr_prj_03_what_cannot_be_kept_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole file in one line is written by the library; when that means something else than
    it should, nothing comes out."""
    yaml = "# mine\n{title: a, limits: {max_items: 5}}\n"
    assert rewrite(yaml, lambda d: d.update(title="b")) == (
        "# mine\n{title: b, limits: {max_items: 5}}\n"
    )
    monkeypatch.setattr(project_edit, "_written_anew", lambda text, wanted: "title: c\n")
    with pytest.raises(UsageError, match="edit its text"):
        rewrite(yaml, lambda d: d.update(title="b"))


# --- random files ---------------------------------------------------------------------------

WORDS = [
    *("a", "it's", "x: y", "# no", "yes", "1", "22:00", "", " lead", "ж", "- d", "{b}", "a, b"),
    *('"q"', "null", "~", "1.0", "*a", "&a", "!t", "%x", "@x", "`x", "a\\b", "tail ", "0x1f"),
    *("2024-01-01", "?", "|", ">", "a #b", "[", "]"),
]
LONG = ["one\ntwo", "one\ntwo\n", "one\n\n  two\n", "\nx", "a\n\n", "x \ny", "#a\nb"]


def scalar(chance: random.Random) -> Any:
    kind = chance.random()
    if kind < 0.6:
        return chance.choice(WORDS)
    return chance.choice([chance.randrange(100), chance.random() < 0.5, None, 2.5, *LONG[:3]])


def value(chance: random.Random, depth: int = 0) -> Any:
    kind = chance.random()
    if depth < 3 and kind < 0.2:
        names = chance.sample(range(9), chance.randrange(4))
        return {f"k{name}": value(chance, depth + 1) for name in names}
    if depth < 3 and kind < 0.4:
        return [value(chance, depth + 1) for _ in range(chance.randrange(5))]
    return chance.choice(LONG) if kind > 0.95 else scalar(chance)


def in_one_line(item: Any) -> str:
    yaml, buffer = YAML(typ="rt"), io.StringIO()
    yaml.width = 4096
    document = CommentedSeq([item])
    document.fa.set_flow_style()
    yaml.dump(document, buffer)
    return buffer.getvalue().rstrip("\n")[1:-1]


def written(chance: random.Random, document: dict[str, Any]) -> str:
    """A file as different people write one: other indentation, quotes, comments, empty lines."""
    step, dash, lines = chance.choice([2, 2, 3, 4]), chance.choice([0, 2, 2, 4]), []

    def note(column: int) -> None:
        if chance.random() < 0.3:
            lines.append(" " * column + f"# note {len(lines)}")
        if chance.random() < 0.15:
            lines.append("")

    def entry(head: str, item: Any, column: int) -> None:
        tail = f"  # tail {len(lines)}" if chance.random() < 0.3 else ""
        in_lines = chance.random() < 0.75
        if isinstance(item, dict) and item and in_lines:
            lines.append(head + tail)
            for name, one in item.items():
                note(column + step)
                entry(" " * (column + step) + f"{name}:", one, column + step)
        elif isinstance(item, list) and item and in_lines:
            lines.append(head + tail)
            for one in item:
                note(column + dash)
                lines.append(" " * (column + dash) + f"- {in_one_line(one)}")
        elif item in LONG[:2] and in_lines:
            lines.append(f"{head} |" + ("" if item.endswith("\n") else "-"))
            lines.extend(" " * (column + step) + line for line in item.splitlines())
        else:
            lines.append(head + chance.choice([" ", " ", "   "]) + in_one_line(item) + tail)

    for name, item in document.items():
        note(0)
        entry(f"{name}:", item, 0)
    note(0)
    return "\n".join(lines) + "\n" * (chance.random() < 0.9)


def edited(chance: random.Random, document: dict[str, Any], depth: int = 0) -> None:
    for _ in range(chance.randrange(1, 3)):
        kind, names = chance.random(), list(document)
        name = chance.choice(names) if names else "k0"
        now = document.get(name)
        if kind < 0.3 and len(names) > 1:
            del document[name]
        elif kind < 0.5:
            document[f"n{chance.randrange(9)}"] = value(chance, depth + 1)
        elif isinstance(now, dict) and kind < 0.85:
            edited(chance, now, depth + 1)
        elif isinstance(now, list) and kind < 0.85:
            if now and chance.random() < 0.5:
                now.pop(chance.randrange(len(now)))
            else:
                now.insert(chance.randrange(len(now) + 1), scalar(chance))
        else:
            document[name] = value(chance, depth + 1)


def test_fr_prj_03_random_edits_of_random_files(monkeypatch: pytest.MonkeyPatch) -> None:
    anew = []
    by_library = project_edit._written_anew

    def count(text: str, wanted: Any) -> str:
        anew.append(text)
        return by_library(text, wanted)

    monkeypatch.setattr(project_edit, "_written_anew", count)
    names = ["title", "tags", "limits", "strategy", "rights", "notes", "x-a", "zz"]
    done = 0
    for seed in range(700):
        chance = random.Random(seed)
        document = {name: value(chance) for name in chance.sample(names, chance.randrange(1, 7))}
        text = written(chance, document)
        try:
            before = YAML(typ="safe", pure=True).load(text)
        except YAMLError:
            continue  # the library writes some values that it does not read
        wanted = copy.deepcopy(before)
        edited(chance, wanted)

        def change(plain: Any, wanted: Any = wanted) -> None:
            plain.clear()
            plain.update(copy.deepcopy(wanted))

        by_hand = len(anew)
        new = rewrite(text, change)
        assert YAML(typ="safe", pure=True).load(new) == wanted, (seed, text, new)
        done += 1
        if len(anew) > by_hand:
            continue
        # every line of a section that did not change is there, in the same order
        kept = [name for name in before if name in wanted and before[name] == wanted[name]]
        lines = iter(new.splitlines())
        for name in kept:
            for line in _section(text, name):
                assert line in lines, (seed, line, text, new)
    assert done > 600 and len(anew) < done / 100


def _section(text: str, name: str) -> list[str]:
    """The lines of a section, without the comments and empty lines behind it."""
    lines = text.splitlines()
    first = next(number for number, line in enumerate(lines) if line.startswith(f"{name}:"))
    last = first + 1
    while last < len(lines) and lines[last][:1] in (" ", "-", "#", ""):
        last += 1
    while lines[last - 1].startswith("#") or not lines[last - 1].strip():
        last -= 1
    return lines[first:last]
