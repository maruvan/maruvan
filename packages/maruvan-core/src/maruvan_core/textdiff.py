"""What differs between two versions of a text, for a reader (FR-DIFF-01).

The text of an entity is a few lines, each of them a whole paragraph, so a list of changed lines
would show a paragraph twice for one new word. Here the lines are matched first, and the words
inside those that differ after that. White space and line breaks are not a difference, as in
the history (ADR-0049, item 7).

Texts come from a source that nobody vouches for. What is alike is looked for between words that
both sides have once, which takes little more time for a long text than for a short one; the work
has a limit, and what lies behind it is shown as replaced.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from collections.abc import Sequence
from difflib import SequenceMatcher
from itertools import groupby

from .query import clean

SAME, REMOVED, ADDED = "same", "removed", "added"
CONTEXT = 12
"""Words that are shown before and after a difference."""
SMALL = 40_000
"""Two parts whose sizes multiply to no more than this are compared word by word."""
MAX_WORK = 20_000_000
"""Steps for one pair of texts: some seconds."""
ALIKE = 0.3
"""Paragraphs with a smaller share of common words are two paragraphs, not one changed."""

Run = dict[str, str]
"""``op``, one of ``same``, ``removed`` and ``added``, and ``text``."""
Word = tuple[str, str]
"""A word and what separates it from the next one."""


def compare_texts(before: str, after: str) -> list[list[Run]]:
    """The places where two texts differ, each as runs of words with a little of what is around.
    ``removed`` runs are only in ``before``, ``added`` ones only in ``after``."""
    return difference(before, after)[0]


def difference(before: str, after: str) -> tuple[list[list[Run]], float]:
    """The places of :func:`compare_texts`, and which share of the words of both texts together
    only one of them has: 0 for the same text, 1 for two that have nothing in common."""
    a, b = _lines(before), _lines(after)
    if a == b or " ".join(a) == " ".join(b):
        return [], 0.0  # also when only the lines are broken in other places
    runs = _runs(a, b)
    same = 2 * sum(len(words) for op, words in runs if op == SAME)
    other = sum(len(words) for op, words in runs if op != SAME)
    return _places(runs), other / (same + other)


def _lines(text: str) -> list[str]:
    return [line for line in (clean(one) for one in text.splitlines()) if line]


def _words(lines: Sequence[str]) -> list[Word]:
    words: list[Word] = []
    for line in lines:
        parts = line.split(" ")
        words += [(word, " ") for word in parts[:-1]]
        words.append((parts[-1], "\n"))
    return words


def _runs(a: list[str], b: list[str]) -> list[tuple[str, list[Word]]]:
    """Both texts as one: what they share, and what only one of them has."""
    budget = _Budget()
    runs: list[tuple[str, list[Word]]] = []
    i = j = 0
    for at, to, size in [*_alike(a, b, budget), (len(a), len(b), 0)]:
        if i < at or j < to:
            runs += _changed(_words(a[i:at]), _words(b[j:to]), budget)
        runs.append((SAME, _words(b[to : to + size])))
        i, j = at + size, to + size
    joined = []
    for op, group in groupby((run for run in runs if run[1]), key=lambda run: run[0]):
        joined.append((op, [word for _, words in group for word in words]))
    return joined


def _changed(a: list[Word], b: list[Word], budget: _Budget) -> list[tuple[str, list[Word]]]:
    """Paragraphs that are not the same, word by word."""
    found = _alike([word for word, _ in a], [word for word, _ in b], budget)
    if sum(size for *_, size in found) < ALIKE * max(len(a), len(b)):
        return [(REMOVED, a), (ADDED, b)]
    runs = []
    i = j = 0
    for at, to, size in [*found, (len(a), len(b), 0)]:
        # a lone word between two differences only breaks them up for the reader
        inside = i > 0 and j > 0 and at + size < len(a) and to + size < len(b)
        if size == 1 and inside and (at > i or to > j):
            continue
        runs += [(REMOVED, a[i:at]), (ADDED, b[j:to]), (SAME, b[to : to + size])]
        i, j = at + size, to + size
    return runs


def _places(runs: list[tuple[str, list[Word]]]) -> list[list[Run]]:
    """The differences, those that are near each other together."""
    places: list[list[Run]] = []
    place: list[Run] = []
    for number, (op, words) in enumerate(runs):
        if op != SAME:
            following = runs[number + 1][1] if op == REMOVED and number + 1 < len(runs) else []
            if following and runs[number + 1][0] == ADDED and _one_line(words, following):
                words = [*words[:-1], (words[-1][0], " ")]  # what replaces it stands beside it
            place.append(_run(op, words))
            continue
        last = number == len(runs) - 1
        if place and not last and len(words) <= 2 * CONTEXT:
            place.append(_run(op, words))
            continue
        if place:
            places.append([*place, _run(op, words[:CONTEXT])])
        place = [] if last else [_run(op, words[-CONTEXT:])]
    return [*places, place] if place else places


def _one_line(*runs: list[Word]) -> bool:
    """Whether each of these is the end of a line and no more."""
    return all("\n" in space for words in runs for _, space in words[-1:]) and not any(
        "\n" in space for words in runs for _, space in words[:-1]
    )


def _run(op: str, words: list[Word]) -> Run:
    return {"op": op, "text": "".join(word + space for word, space in words)}


class _Budget:
    def __init__(self) -> None:
        self.left = MAX_WORK

    def take(self, steps: int) -> bool:
        self.left -= steps
        return self.left >= 0


def _alike(a: Sequence[str], b: Sequence[str], budget: _Budget) -> list[tuple[int, int, int]]:
    """``(start in a, start in b, length)`` of what both have in the same order."""
    found: list[tuple[int, int, int]] = []
    parts = [(0, len(a), 0, len(b))]
    while parts:
        i, i_end, j, j_end = parts.pop()
        size = 0
        while i + size < i_end and j + size < j_end and a[i + size] == b[j + size]:
            size += 1
        if size:
            found.append((i, j, size))
            i, j = i + size, j + size
        size = 0
        while i < i_end - size and j < j_end - size and a[i_end - size - 1] == b[j_end - size - 1]:
            size += 1
        if size:
            i_end, j_end = i_end - size, j_end - size
            found.append((i_end, j_end, size))
        if i == i_end or j == j_end or not budget.take(i_end - i + j_end - j):
            continue
        anchors = _anchors(a, b, (i, i_end, j, j_end))
        if anchors:
            for at, to in [*anchors, (i_end, j_end)]:
                parts.append((i, at, j, to))
                i, j = at, to  # the next part begins with what both have
        elif (i_end - i) * (j_end - j) <= SMALL and budget.take((i_end - i) * (j_end - j)):
            blocks = SequenceMatcher(None, a[i:i_end], b[j:j_end], autojunk=False)
            found += [
                (i + at, j + to, size) for at, to, size in blocks.get_matching_blocks() if size
            ]
    joined: list[tuple[int, int, int]] = []
    for at, to, size in sorted(found):
        if joined and (at, to) == (joined[-1][0] + joined[-1][2], joined[-1][1] + joined[-1][2]):
            joined[-1] = (*joined[-1][:2], joined[-1][2] + size)
        else:
            joined.append((at, to, size))
    return joined


def _anchors(
    a: Sequence[str], b: Sequence[str], part: tuple[int, int, int, int]
) -> list[tuple[int, int]]:
    """The places of what each side has exactly once, as many as stand in the same order."""
    i, i_end, j, j_end = part
    in_a, in_b = Counter(a[i:i_end]), Counter(b[j:j_end])
    places = {b[at]: at for at in range(j, j_end) if in_b[b[at]] == 1}
    pairs = [(at, places[a[at]]) for at in range(i, i_end) if in_a[a[at]] == 1 and a[at] in places]
    # the longest rising row of the places in b
    ends: list[int] = []
    rows: list[int] = []
    previous: list[int] = []
    for number, (_, to) in enumerate(pairs):
        length = bisect_left(ends, to)
        previous.append(rows[length - 1] if length else -1)
        ends[length : length + 1] = [to]
        rows[length : length + 1] = [number]
    chosen = []
    number = rows[-1] if rows else -1
    while number >= 0:
        chosen.append(pairs[number])
        number = previous[number]
    return chosen[::-1]


__all__ = ["ADDED", "REMOVED", "SAME", "Run", "compare_texts", "difference"]
