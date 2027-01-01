"""The file of an export of Telegram Desktop, ``result.json`` (FR-IMP-03, ADR-0060).

The export of one chat is an object with ``name``, ``type``, ``id`` and ``messages``. That of an
account has such objects in ``chats.list`` and ``left_chats.list``, after contacts, sessions and
other data, which nothing here reads. A file may have gigabytes: a chat is found by the beginning of
its object, and its messages are read one at a time. A damaged place costs the message it is in.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, Any

from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.exitcodes import ExitCode

from ..telegram.client import ChatInfo

RESULT = "result.json"
HTML_PAGES = ("messages.html", "export_results.html")
"""What the same export has when only HTML was chosen."""
CHUNK = 1 << 20
BLOCK = 4 << 20
OVERLAP = 64 << 10
"""The name of a chat and what else stands before its messages is never longer."""
MAX_MESSAGE = 64 << 20
"""A longer message is none: its end was lost."""
KINDS = {
    "private_group": "group",
    "private_supergroup": "supergroup",
    "public_supergroup": "supergroup",
    "private_channel": "channel",
    "public_channel": "channel",
}
"""The kinds of :class:`ChatInfo` by the types of an export; any other is a dialog."""
TITLES = {
    "saved_messages": "Saved Messages",
    "replies": "Replies",
    "verification_codes": "Verification Codes",
}
"""Chats that an export gives no name."""
OLD_GROUP, OLD_CHANNEL = 1 << 32, 2 << 32
"""Until version 2.7 the number of a chat had its kind above the lower 32 bits."""

TYPES = frozenset({*KINDS, *TITLES, "personal_chat", "bot_chat"})
_MESSAGES = re.compile(rb'"messages"\s*:\s*\[')
"""Every chat has it. A text cannot: its quotes are escaped."""
_MESSAGE = re.compile(rb'\{\s*"id":\s*-?\d+,\s*"type":\s*"(?:message|service|unsupported)"')
_GAP = re.compile(r"[\s,]*", re.ASCII)
_END = re.compile(rb"\]\s*\}?")
_JSON = json.JSONDecoder(strict=False)


class DamagedExport(MaruvanError):
    """A file that is no export of Telegram Desktop, or nothing of it can be read."""

    exit_code = ExitCode.INVALID
    error_class = "invalid"


@dataclass(frozen=True)
class Chat:
    """A chat in the file of an export."""

    start: int
    """The byte where its object begins."""
    messages: int
    """The byte after the ``[`` of its messages."""
    limit: int
    """The next chat, or the end of the file: nothing of this chat is there any more."""
    name: str | None
    type: str
    number: int | None
    """``id`` as the file has it; the oldest exports have none."""

    @property
    def size(self) -> int:
        return self.limit - self.start

    @property
    def title(self) -> str:
        return self.name or TITLES.get(self.type) or "Telegram chat"

    def info(self, *, old: bool, username: str | None = None) -> ChatInfo:
        """The chat as the other Telegram strategies know it. ``old``: see :data:`OLD_CHANNEL`."""
        kind = KINDS.get(self.type, "user")
        number = self.number or 0
        shift = {"group": OLD_GROUP, "channel": OLD_CHANNEL, "supergroup": OLD_CHANNEL}.get(kind)
        if old and shift is not None and number >= shift:
            number -= shift
        return ChatInfo(number, kind, self.title, username)  # type: ignore[arg-type]


def words(value: Any) -> str:
    """A text of the file, without what no other file can hold; empty for anything else."""
    if not isinstance(value, str):
        return ""
    try:
        value.encode()
    except UnicodeEncodeError:  # damaged bytes, or half of a pair
        return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return value


def find_export(path: Path) -> Path | None:
    """The JSON file of the export at ``path``, a folder or the file itself; ``None`` when there
    is none. An export that has only HTML is an error that says what to do."""
    if path.is_dir():
        file = path / RESULT
        if file.is_file():
            return file if _has_chats(file) else None
        if any((path / name).is_file() for name in HTML_PAGES):
            raise UsageError(
                f"{path} has only the HTML pages of a Telegram export: export it again in "
                "Telegram Desktop with the format “Machine-readable JSON”"
            )
        return None
    if path.suffix.lower() != ".json" or not path.is_file():
        return None
    return path if _has_chats(path) else None


def _has_chats(file: Path) -> bool:
    with file.open("rb") as stream:
        return next(chats_in(stream), None) is not None


def export_at(path: Path) -> Path:
    """:func:`find_export`, and an error when there is none."""
    file = find_export(path)
    if file is None:
        there = path / RESULT if path.is_dir() else path
        if there.is_file():
            raise DamagedExport(f"{there} has no chats that Telegram Desktop exported")
        raise UsageError(
            f"{path} has no {RESULT}: import.telegram_desktop takes the folder that Telegram "
            "Desktop exported with the format “Machine-readable JSON”, or that file in it"
        )
    return file


def chats_of(file: Path) -> list[Chat]:
    """Every chat of an export, in the order of the file."""
    with file.open("rb") as stream:
        found = list(chats_in(stream))
    if not found:
        raise DamagedExport(f"{file} has no chats that Telegram Desktop exported")
    return found


def chats_in(stream: IO[bytes]) -> Iterator[Chat]:
    """The chats of an open file."""
    size = stream.seek(0, 2)
    before: Chat | None = None
    for at, match in _find(stream, _MESSAGES, 0, size):
        stream.seek(max(0, at - OVERLAP))
        found = _head(stream.read(min(at, OVERLAP)))
        if found is None:
            continue
        length, head = found
        number = head.get("id")
        chat = Chat(
            start=at - length,
            messages=at + match.end() - match.start(),
            limit=size,
            name=words(head.get("name")) or None,
            type=words(head.get("type")),
            number=number if type(number) is int else None,
        )
        if before is not None:
            yield replace(before, limit=chat.start)
        before = chat
    if before is not None:
        yield before


def _head(before: bytes) -> tuple[int, dict[str, Any]] | None:
    """What a chat has before its messages, and its length. A file with messages of another
    program has none of the types of Telegram."""
    at = len(before)
    while (at := before.rfind(b"{", 0, at)) >= 0:
        text = before[at:].decode("utf-8", "surrogateescape").rstrip().rstrip(",")
        try:
            head = json.loads(text + "}", strict=False)
        except ValueError:
            continue  # a brace in the name
        known = "type" in head and (head["type"] is None or head["type"] in TYPES)
        return (len(before) - at, head) if known else None
    return None


def _find(
    stream: IO[bytes], pattern: re.Pattern[bytes], start: int, limit: int
) -> Iterator[tuple[int, re.Match[bytes]]]:
    """Every match between two places of a file, which is read in parts."""
    at = start
    while at < limit:
        stream.seek(at)
        block = stream.read(min(BLOCK + OVERLAP, limit - at))
        if not block:
            return
        last = at + len(block) >= limit
        for match in pattern.finditer(block):
            if match.start() >= BLOCK and not last:
                break  # the next part has it whole
            yield at + match.start(), match
        if last:
            return
        at += BLOCK


class Messages:
    """The messages of a chat with the bytes where they begin. What follows is known after the
    last one: ``end``, the byte after the chat, and ``damage``, the bytes that are not JSON."""

    def __init__(self, stream: IO[bytes], chat: Chat) -> None:
        self.stream = stream
        self.chat = chat
        self.end: int | None = None
        """``None`` for a chat that is cut off."""
        self.damage: list[int] = []

    def __iter__(self) -> Iterator[tuple[int, dict[str, Any]]]:
        at, size, limit = self.chat.messages, CHUNK, self.chat.limit
        while True:
            self.stream.seek(at)
            part = self.stream.read(min(size, limit - at))
            whole = at + len(part) >= limit or not part
            text = part.decode("utf-8", "surrogateescape")
            position, moved = 0, False
            while True:
                gap = _GAP.match(text, position)
                assert gap is not None
                at += gap.end() - position  # white space and commas have one byte each
                position = gap.end()
                if position == len(text):
                    break
                if text[position] == "]":
                    self.stream.seek(at)
                    end = _END.match(self.stream.read(OVERLAP))
                    assert end is not None
                    self.end = at + end.end()
                    return
                try:
                    value, stop = _JSON.raw_decode(text, position)
                except (ValueError, RecursionError):
                    break  # damaged, or its end is not read yet
                if isinstance(value, dict):
                    yield at, value
                else:
                    self.damage.append(at)
                at += _bytes(text[position:stop])
                position, moved = stop, True
            if position == len(text):
                if whole:
                    self.damage.append(at)  # the file ends in the chat
                    return
                size = CHUNK
            elif moved:
                size = CHUNK
            elif whole or size >= MAX_MESSAGE or _MESSAGE.search(part, position + 1):
                # nothing was read of this part, so ``position`` counts bytes too
                self.damage.append(at)
                found = next(_find(self.stream, _MESSAGE, at + 1, limit), None)
                if found is None:
                    return
                at, size = found[0], CHUNK
            else:
                size *= 2


def _bytes(text: str) -> int:
    return len(text) if text.isascii() else len(text.encode("utf-8", "surrogateescape"))


__all__ = [
    "RESULT",
    "Chat",
    "DamagedExport",
    "Messages",
    "chats_in",
    "chats_of",
    "export_at",
    "find_export",
    "words",
]
