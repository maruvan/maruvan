"""Where two versions of a text differ (FR-DIFF-01)."""

from __future__ import annotations

import random

import pytest

from maruvan_core import textdiff
from maruvan_core.textdiff import CONTEXT, compare_texts


def shown(before: str, after: str) -> list[str]:
    marks = {"same": "{}", "removed": "[-{}-]", "added": "[+{}+]"}
    return [
        "".join(marks[run["op"]].format(run["text"]) for run in place)
        for place in compare_texts(before, after)
    ]


@pytest.mark.parametrize(
    ("before", "after", "places"),
    [
        ("one two", "one two", []),
        ("", "", []),
        ("", "new text", ["[+new text\n+]"]),
        ("old", "", ["[-old\n-]"]),
        ("price is 100 rubles", "price is 200 rubles", ["price is [-100 -][+200 +]rubles\n"]),
        # white space and line breaks are how a source was written, not what it says
        ("one  two\n\n three", "one\ntwo three", []),
        ("one\x00two", "one two", []),
        # a paragraph between others
        ("A\nB", "A\nX\nB", ["A\n[+X\n+]B\n"]),
        # one word between two changes does not break them up
        ("from 9 to 18 daily", "from 10 to 19 daily", ["from [-9 to 18 -][+10 to 19 +]daily\n"]),
        # what replaces the end of a line stands beside it
        ("call 100\nend", "call 200\nend", ["call [-100 -][+200\n+]end\n"]),
        # another paragraph, not a changed one
        (
            "nothing here is alike\nend",
            "that was written later by others\nend",
            ["[-nothing here is alike -][+that was written later by others\n+]end\n"],
        ),
        # and one that only shares a few words
        (
            "one of the first rooms of the old house was closed\nend",
            "tickets for children cost half of what the others pay here\nend",
            [
                "[-one of the first rooms of the old house was closed -]"
                "[+tickets for children cost half of what the others pay here\n+]end\n"
            ],
        ),
    ],
)
def test_fr_diff_01_places(before: str, after: str, places: list[str]) -> None:
    assert shown(before, after) == places


def test_fr_diff_01_only_the_words_around_a_difference_are_shown() -> None:
    words = [f"w{number}" for number in range(200)]
    changed = [*words]
    changed[50], changed[150] = "x", "y"
    first, second = compare_texts(" ".join(words), " ".join(changed))
    assert [run["op"] for run in first] == ["same", "removed", "added", "same"]
    assert first[0]["text"].split() == words[50 - CONTEXT : 50]
    assert first[3]["text"].split() == words[51 : 51 + CONTEXT]
    assert second[0]["text"].split() == words[150 - CONTEXT : 150]
    # near ones are one place, with all that is between them
    changed[60] = "z"
    assert [len(place) for place in compare_texts(" ".join(words), " ".join(changed))] == [7, 4]


@pytest.mark.parametrize("seed", range(20))
def test_fr_diff_01_both_texts_are_whole_in_the_runs(seed: int) -> None:
    rnd = random.Random(seed)
    for _ in range(100):
        letters = "abcdefgh"[: rnd.randint(1, 8)]
        before, after = (
            "".join(rnd.choice(letters) + rnd.choice("   \n") for _ in range(rnd.randint(0, 30)))
            for _ in range(2)
        )
        if rnd.random() < 0.5:
            after = " ".join(word for word in before.split(" ") if rnd.random() < 0.9)
        runs = textdiff._runs(textdiff._lines(before), textdiff._lines(after))
        old = [word for op, words in runs if op != "added" for word, _ in words]
        new = [word for op, words in runs if op != "removed" for word, _ in words]
        assert (old, new) == (before.split(), after.split())
        assert bool(compare_texts(before, after)) == (old != new)


def test_fr_diff_01_the_work_has_a_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Behind it the rest is shown as replaced: a longer answer, never a wrong one."""
    rnd = random.Random(1)
    before, after = (" ".join(rnd.choice("ab") for _ in range(150)) for _ in range(2))

    def ops() -> list[str]:
        [place] = compare_texts(f"start {before} end", f"start {after} end")
        return [run["op"] for run in place]

    assert len(ops()) > 10
    replaced = ["removed", "added"]
    with monkeypatch.context() as patch:
        patch.setattr(textdiff, "MAX_WORK", 0)
        assert ops() == replaced
        assert len(compare_texts("x b c d e", "y b c d z")[0]) == 2
    assert len(compare_texts("x b c d e", "y b c d z")[0]) == 5
    monkeypatch.setattr(textdiff, "SMALL", 0)
    assert ops() == replaced


def test_fr_diff_01_a_long_text_takes_no_long_time() -> None:
    lines = [f"line {number} of a long text" for number in range(50_000)]
    changed = [f"{line} new" if number % 1000 == 0 else line for number, line in enumerate(lines)]
    assert len(compare_texts("\n".join(lines), "\n".join(changed))) == 50
    assert len(compare_texts(" ".join(lines), " ".join(changed))) == 50
