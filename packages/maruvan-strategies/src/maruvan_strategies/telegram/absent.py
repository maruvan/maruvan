"""What Telegram says of the messages that a capture does not have and those before had
(FR-VER-04, ADR-0049).

That a number is missing in what a capture read does not prove that the message was deleted:

- the web preview shows an album as one post, under the number of its first message;
- Telegram may leave messages out of the history of a chat, and the history of a supergroup may
  be hidden from an account that joined later;
- a limit or a period ends a capture before the oldest message;
- the public name may belong to another chat now, whose messages have the same numbers.

So Telegram is asked about each such number, and only its answer about that number counts. An
answer without the witness, a message that this capture has just read, proves nothing.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from maruvan_core.checked import GONE, PRESENT
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import UNFINISHED
from maruvan_core.previous import Previous

from .client import ChatInfo, RawMessage
from .normalize import MTPROTO_RAW, PREVIEW_RAW

AT_ONCE = 99
"""Messages asked about in one request: with the witness as many as Telegram gives at once."""
WITNESSES = 3
"""How many messages are tried as the witness: one may have been deleted a moment ago."""
NO_MESSAGE = "no_message"
"""The reason of a line ``gone``: Telegram has no message with this number."""
NOT_LISTED = "not_in_the_history"
"""Telegram shows the message, but its history did not have it: the capture lacks it."""

Line = dict[str, Any]


class NoAnswer(Exception):
    """Telegram did not say anything that proves something."""


# --- what was known --------------------------------------------------------------------------


@dataclass
class Known:
    """What the captures before saw of a chat."""

    messages: list[int] = field(default_factory=list)
    comments: list[tuple[int, int]] = field(default_factory=list)
    """The number of the post and that of the comment, which is one of the discussion group."""
    elsewhere: bool = False
    """There are messages of another chat too, or of this one when it had another name."""


def known_messages(previous: Previous, prefix: str) -> Known:
    """The messages of the chat whose ``native_id`` begin with ``prefix``."""
    known = Known()
    start = f"{prefix}/"
    for kind, native_id in previous.known():
        if kind not in ("message", "comment"):
            continue
        parts = native_id.removeprefix(start).split("/") if native_id.startswith(start) else []
        numbers = [int(one) for one in parts if one.isascii() and one.isdigit()]
        if kind == "message" and len(parts) == len(numbers) == 1:
            known.messages.append(numbers[0])
        elif kind == "comment" and len(numbers) == 2 and parts[1:-1] == ["comment"]:
            known.comments.append((numbers[0], numbers[1]))
        else:
            known.elsewhere = True
    return known


def finished_captures(captures_dir: Path | None) -> Iterator[Path]:
    """The finished captures of the project, the latest first."""
    if captures_dir is None or not captures_dir.is_dir():
        return
    for path in sorted(captures_dir.iterdir(), reverse=True):
        if path.is_dir() and not path.name.endswith(UNFINISHED):
            yield path


def other_chat(captures_dir: Path | None, chat: ChatInfo, group: int | None) -> tuple[bool, bool]:
    """Whether the name of ``chat`` was that of another one in an earlier capture, and whether
    the comments there are of another discussion group than ``group``."""
    another = regrouped = False
    for capture in finished_captures(captures_dir):
        raw = capture / "data" / MTPROTO_RAW
        try:
            doc = json.loads((raw / "channel.json").read_text(encoding="utf-8"))
            before = ChatInfo(int(doc["id"]), doc["kind"], None, doc.get("username"))
            linked = doc.get("linked_chat_id")
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            continue  # another strategy, or a damaged capture, of which the history knows nothing
        if before.prefix == chat.prefix:
            another = another or before.id != chat.id
            commented = linked is not None and (raw / "comments.jsonl").exists()
            regrouped = regrouped or (commented and linked != group)
    return another, regrouped


def other_channel(captures_dir: Path | None, messages: Mapping[int, Mapping[str, Any]]) -> bool:
    """Whether a message in an earlier capture of the web preview has another date than the one
    with the same name and number in ``messages``: the name belongs to another channel now."""
    for capture in finished_captures(captures_dir):
        try:
            with (capture / "data" / PREVIEW_RAW / "messages.jsonl").open(encoding="utf-8") as fh:
                for line in fh:
                    before = json.loads(line)
                    now = messages.get(before["id"])
                    if now is None or before["post"] != now["post"]:
                        continue
                    dates = _date(before.get("date")), _date(now.get("date"))
                    if None in dates:
                        continue
                    if dates[0] != dates[1]:
                        return True
                    break  # one message is enough to know the channel
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            continue
    return False


def _date(value: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


# --- the questions ---------------------------------------------------------------------------


async def ask_by_number(
    ask: Callable[[list[int]], Awaitable[list[RawMessage | None]]],
    numbers: list[int],
    witnesses: list[int],
) -> AsyncIterator[tuple[list[int], list[RawMessage]]]:
    """Of each part of ``numbers`` those that have no message, and the messages of the others.
    :class:`NoAnswer` when an answer is not one for each number, or has none of the witnesses."""
    left = list(witnesses)
    for at in range(0, len(numbers), AT_ONCE):
        batch = numbers[at : at + AT_ONCE]
        while True:
            if not left:
                raise NoAnswer("the answer lacks a message that Telegram has just shown")
            asked = [*batch, left[0]]
            found = await ask(asked)
            if len(found) != len(asked) or any(
                one is not None and one.id != number
                for one, number in zip(found, asked, strict=True)
            ):
                raise NoAnswer("the answer does not tell of each message that was asked about")
            if found.pop() is not None:
                break
            left.pop(0)
        there = [one for one in found if one is not None]
        yield [number for one, number in zip(found, batch, strict=True) if one is None], there


# --- the account of a capture ----------------------------------------------------------------


def message_line(
    prefix: str, message: int, state: str, reason: str, *, post: int | None = None
) -> Line:
    """A line of ``checked`` for a message, or for a comment of ``post``."""
    if post is None:
        return {
            "kind": "message",
            "native_id": f"{prefix}/{message}",
            "state": state,
            "reason": reason,
        }
    return {
        "kind": "comment",
        "native_id": f"{prefix}/{post}/comment/{message}",
        "state": state,
        "reason": reason,
    }


def media_line(kind: str, parent: str, number: int, reason: str) -> Line:
    """A line for a file of a message that was not saved: without it the message would look like
    another version that has no file."""
    return {
        "kind": "media",
        "native_id": f"{parent}/{number}",
        "state": PRESENT,
        "reason": reason,
        "parent": {"kind": kind, "native_id": parent},
    }


def unsaved_media(capture: CaptureReader, prefix: str) -> Iterator[Line]:
    """Lines for the files that ``telegram.channel.mtproto`` left out, read from its raw layer:
    a generator, because a large chat has many."""
    for name in ("messages", "comments"):
        for _, record in capture.rows(f"{MTPROTO_RAW}/{name}.jsonl", optional=True):
            if not (record.get("media") or {}).get("downloadable"):
                continue
            row = next(iter(record.get("files") or []), None) or {}
            if row.get("state") == "saved":
                continue
            reason = row.get("reason") if row.get("state") == "skipped" else "failed"
            post = record.get("post_id")
            kind = "message" if post is None else "comment"
            above = f"{prefix}/" if post is None else f"{prefix}/{post}/comment/"
            yield media_line(kind, f"{above}{record['id']}", 1, str(reason))


def area(prefix: str, *kinds: str) -> dict[str, Any]:
    """What a capture says when it did not ask about all that was known: it proves nothing of
    what it does not name."""
    return {"kinds": list(kinds), "of": prefix, "by": "part"}


__all__ = [
    "AT_ONCE",
    "GONE",
    "NOT_LISTED",
    "NO_MESSAGE",
    "PRESENT",
    "WITNESSES",
    "Known",
    "NoAnswer",
    "area",
    "ask_by_number",
    "finished_captures",
    "known_messages",
    "media_line",
    "message_line",
    "other_channel",
    "other_chat",
    "unsaved_media",
]
