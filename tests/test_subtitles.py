"""The words of subtitle files (FR-VIEW-50, ADR-0072)."""

from __future__ import annotations

import pytest

from clips_fixture import ROLLING, SUBRIP, WORDS
from maruvan_core import subtitles
from maruvan_core.subtitles import read_cues


def said(data: bytes) -> list[tuple[float, float, str]]:
    cues, cut = read_cues(data)
    assert not cut
    return [(cue.start, cue.end, cue.text) for cue in cues]


def test_webvtt() -> None:
    assert said(WORDS) == [
        (1.0, 3.5, "Anna: The lamp & the sea"),
        (4.0, 6.0, "Two lines\nof the keeper"),
        (8.0, 11.0, "Good night"),
    ]


def test_subrip() -> None:
    assert said(SUBRIP) == [(2.5, 4.0, "La lampe")]
    windows = "1\r\n01:00:02,5 --> 01:00:04,25\r\nМаяк\r\n".encode("cp1251")
    assert said(windows) == [(3602.5, 3604.25, "Маяк")]


def test_captions_that_roll_say_every_line_once() -> None:
    """YouTube shows each line again over the next one."""
    cues = said(ROLLING)
    assert [text for _, _, text in cues] == ["лампа горит", "всю ночь"]
    assert cues[0][0] == 0.16 and cues[1][:2] == (2.399, 4.01)


def test_a_line_that_is_said_twice_stays() -> None:
    twice = b"WEBVTT\n\n00:01.000 --> 00:02.000\nNo\n\n00:02.000 --> 00:03.000\nNo\n"
    assert [text for _, _, text in said(twice)] == ["No", "No"]


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"WEBVTT",
        b"\x00\xff\xfe\x00",
        b"[Script Info]\nTitle: x",
        b"WEBVTT\n\n00:01.000 --> 00:02.000\n\n",
        b"WEBVTT\n\n00:xx.000 --> 00:02.000\nwords",
    ],
)
def test_what_has_no_words(data: bytes) -> None:
    assert said(data) == []


def test_cues_come_in_their_order_and_never_end_before_they_begin() -> None:
    data = b"00:09.000 --> 00:08.000\nlate\n\n00:01.000 --> 00:02.000\nsoon\n"
    assert said(data) == [(1.0, 2.0, "soon"), (9.0, 9.0, "late")]


def test_signs_that_look_like_tags_are_words() -> None:
    data = b"WEBVTT\n\n00:01.000 --> 00:02.000\n1 < 2 &lt;b&gt; <c.red>red</c> <00:01.500>now\n"
    assert said(data) == [(1.0, 2.0, "1 < 2 <b> red now")]


def test_a_very_long_file_is_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    line = "00:{:02}.000 --> 00:{:02}.500\nword {}\n\n"
    data = "".join(line.format(n, n, n) for n in range(9)).encode()
    monkeypatch.setattr(subtitles, "MAX_CUES", 4)
    cues, cut = read_cues(data)
    assert cut and [cue.text for cue in cues] == ["word 0", "word 1", "word 2", "word 3"]
    monkeypatch.setattr(subtitles, "MAX_BYTES", 60)
    cues, cut = read_cues(data)
    assert cut and cues[0].text == "word 0"
