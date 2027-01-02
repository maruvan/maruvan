"""The words of subtitle files with their times (FR-VIEW-50, ADR-0072): WebVTT and SubRip.

The interface gets them as data, like every other text of a capture (NFR-SEC-02), and makes the
subtitles of the player and the text beside it from them.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import islice

from .encoding import decode, text_encoding

MAX_BYTES = 8_000_000
MAX_CUES = 50_000
"""More than a day of speech."""
EXTENSIONS = frozenset({"vtt", "srt"})
MIMES = frozenset({"text/vtt", "application/x-subrip", "text/srt"})
_TIME = r"(?:(\d{1,4}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})"
_TIMES = re.compile(rf"\s*{_TIME}\s*-->\s*{_TIME}")
_VOICE = re.compile(r"<v(?:\.[^\s>]*)?\s+([^>]+)>")
_TAG = re.compile(r"</?[A-Za-z0-9][^>]*>|</?>")
_PLACE = re.compile(r"\{\\[^}]*\}")
"""``{\\an8}`` of SubRip says where the words stand."""
_ROLLING = re.compile(r"<c[.>]|<(?:\d+:)?\d{1,2}:\d{2}\.\d{3}>")
"""Words with times of their own: captions of a machine, which come word by word."""


@dataclass
class Cue:
    start: float
    """Seconds from the beginning of the video."""
    end: float
    text: str


def read_cues(data: bytes) -> tuple[list[Cue], bool]:
    """What is said and when, and whether there is more than that."""
    part = data[:MAX_BYTES]
    text = decode(part, text_encoding(part))
    found = list(islice(_cues(text), MAX_CUES + 1))
    cut = len(found) > MAX_CUES or len(data) > MAX_BYTES
    return sorted(found[:MAX_CUES], key=lambda cue: cue.start), cut


def _cues(text: str) -> Iterator[Cue]:
    """Captions of a machine show the line before over the new one, and again alone when it is
    complete: here every line comes once."""
    rolling = _ROLLING.search(text) is not None
    last: Cue | None = None
    shown: list[str] = []
    for start, end, lines in _blocks(text):
        fresh = lines
        if rolling:
            same = next((n for n in range(len(lines), 0, -1) if shown[-n:] == lines[:n]), 0)
            fresh = lines[same:]
            shown = lines
            if not fresh and last is not None:
                last.end = max(last.end, end)
        if fresh:
            if last is not None:
                yield last
            last = Cue(start, max(start, end), "\n".join(fresh))
    if last is not None:
        yield last


def _blocks(text: str) -> Iterator[tuple[float, float, list[str]]]:
    times: tuple[float, float] | None = None
    lines: list[str] = []
    for line in [*text.splitlines(), ""]:
        found = _TIMES.match(line)
        if found is None and line:
            if times is not None and (words := _plain(line)):
                lines.append(words)
            continue
        if times is not None and lines:
            yield (*times, lines)
        parts = found.groups() if found is not None else None
        times = (_seconds(*parts[:4]), _seconds(*parts[4:])) if parts is not None else None
        lines = []


def _seconds(hours: str | None, minutes: str, seconds: str, rest: str) -> float:
    whole = int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)
    return whole + int(rest.ljust(3, "0")) / 1000


def _plain(line: str) -> str:
    named = _VOICE.sub(lambda found: f"{found.group(1).strip()}: ", line)
    return " ".join(html.unescape(_TAG.sub("", _PLACE.sub("", named))).split())


__all__ = ["EXTENSIONS", "MAX_CUES", "MIMES", "Cue", "read_cues"]
