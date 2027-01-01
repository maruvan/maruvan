"""A message of an export of Telegram Desktop, in the terms of the other Telegram strategies.

The exporter has changed since 2018. Until version 2.7 people and chats are numbers, later
``user123``, ``channel123`` and ``chat123``; until 3.1 a message has only the time of the computer
that exported it; the newest versions write long messages as ``rich_message``.
"""

from __future__ import annotations

import datetime as dt
import mimetypes
import re
from bisect import bisect_right
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from ..telegram.client import TextEntity
from .export import OLD_CHANNEL, OLD_GROUP, words

Message = Mapping[str, Any]

MEDIA_KINDS = {
    "sticker": "sticker",
    "video_message": "round",
    "voice_message": "voice",
    "animation": "animation",
    "video_file": "video",
    "audio_file": "audio",
}
"""The kinds of files of the other Telegram strategies by ``media_type``; without it a document."""
RICH_KINDS = {"video": "video", "audio": "audio"}
SERVICE = {
    "create_group": "chat_create",
    "edit_group_title": "chat_edit_title",
    "edit_group_photo": "chat_edit_photo",
    "delete_group_photo": "chat_delete_photo",
    "invite_members": "chat_add_user",
    "remove_members": "chat_delete_user",
    "join_group_by_link": "chat_joined_by_link",
    "join_group_by_request": "chat_joined_by_request",
    "create_channel": "channel_create",
    "migrate_to_supergroup": "chat_migrate_to",
    "migrate_from_group": "channel_migrate_from",
    "clear_history": "history_clear",
    "score_in_game": "game_score",
    "send_payment": "payment_sent",
    "set_messages_ttl": "set_messages_t_t_l",
    "edit_chat_theme": "set_chat_theme",
    "topic_created": "topic_create",
}
"""The names of MTProto for the actions that have another one in an export."""
REASONS = {
    "unavailable": "unavailable",
    "exceeds maximum size": "file_size",
    "not included": "file_type",
}
_LEFT_OUT = re.compile(r"\((?:File|Photo) (unavailable|exceeds maximum size|not included)[^()]*\)$")
"""What stands in the place of a path when the export does not have the file."""
_PEER = re.compile(r"(user|chat|channel)(\d{1,18})")
_PEER_KINDS = {"user": "user", "chat": "group", "channel": "channel"}
_TEXT_KINDS = {
    "bold": "bold",
    "italic": "italic",
    "underline": "underline",
    "strikethrough": "strike",
    "strike": "strike",
    "code": "code",
    "fixed": "code",
    "pre": "pre",
    "blockquote": "blockquote",
    "link": "url",
    "auto_url": "url",
    "text_link": "text_url",
    "url": "text_url",
    "email": "email",
    "auto_email": "email",
    "mention": "mention",
}
"""The entities of :mod:`..telegram.richtext` by the parts of a text. Other parts are plain."""
_RICH_TEXT = frozenset({"text", "title", "caption", "credit", "author", "blocks", "block", "items"})
_RICH_MORE = frozenset({"articles", "rows", "cells", "content", "channel", "description"})
_RICH_PHOTOS = ("photo", "poster_photo", "author_photo")
EARLIEST = dt.datetime(2013, 1, 1)
"""Telegram is no older. An earlier time is none: old exports give 1970 for "never"."""


class Peer(NamedTuple):
    """A person, a bot, a channel or a group."""

    kind: str
    id: int

    @property
    def key(self) -> str:
        return f"{self.kind}/{self.id}"


@dataclass(frozen=True)
class FileRef:
    """A file that a message names."""

    role: str
    """``media``, or for what is no file of its own in the chat: ``thumbnail``, ``vcard``,
    ``emoji``."""
    source: str | None
    """Its path in the export, ``None`` when it was left out."""
    reason: str | None = None
    type: str = "document"
    name: str | None = None
    size: int | None = None
    mime: str | None = None
    duration: float | None = None


@dataclass
class Clock:
    """The time zone of the computer that made an old export, as the moments of its local time
    at which its distance from UTC changes: so the package needs no list of time zones."""

    changes: list[tuple[dt.datetime, int]] = field(default_factory=list)
    """Local time and the minutes from UTC since then, in order."""

    def utc(self, local: dt.datetime) -> dt.datetime:
        at = bisect_right(self.changes, local, key=lambda one: one[0])
        minutes = self.changes[max(0, at - 1)][1] if self.changes else 0
        return (local - dt.timedelta(minutes=minutes)).replace(tzinfo=dt.UTC)


# --- small fields ----------------------------------------------------------------------------


def number(value: Any) -> int | None:
    return value if type(value) is int else None


def message_number(message: Message) -> int | None:
    return number(message.get("id"))


def old_numbers(message: Message) -> bool:
    """Whether the export has the numbers of a version until 2.6."""
    return type(message.get("from_id", message.get("actor_id"))) is int


def peer(value: Any) -> Peer | None:
    """``from_id`` and the like of any version."""
    if type(value) is int and value > 0:
        if value >= OLD_CHANNEL:
            return Peer("channel", value - OLD_CHANNEL)
        return Peer("group", value - OLD_GROUP) if value >= OLD_GROUP else Peer("user", value)
    match = _PEER.fullmatch(value) if isinstance(value, str) else None
    return Peer(_PEER_KINDS[match[1]], int(match[2])) if match else None


def sender(message: Message) -> tuple[Peer | None, str | None]:
    """Who wrote a message or did what it tells, and the name."""
    label = "actor" if message.get("type") == "service" else "from"
    return peer(message.get(f"{label}_id")), words(message.get(label)) or None


def local_time(message: Message, name: str = "date") -> dt.datetime | None:
    """The time of an old export, which has no other."""
    if message.get(f"{name}_unixtime"):
        return None
    try:
        found = dt.datetime.fromisoformat(words(message.get(name)))
    except ValueError:
        return None
    return found if found.tzinfo is None and found >= EARLIEST else None


def moment(message: Message, clock: Clock, name: str = "date") -> str | None:
    """A time of a message in UTC: ``date`` or ``edited``."""
    found = None
    try:
        unix = int(message.get(f"{name}_unixtime") or 0)
        if unix > 0:
            found = dt.datetime.fromtimestamp(unix, dt.UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    if found is None and (local := local_time(message, name)) is not None:
        found = clock.utc(local)
    return found.strftime("%Y-%m-%dT%H:%M:%SZ") if found is not None else None


# --- files -----------------------------------------------------------------------------------


def files_of(message: Message) -> Iterator[FileRef]:
    """The files of a message: first those a reader sees, then what belongs to them."""
    later: list[FileRef] = []
    if "photo" in message:
        yield _photo(message, "photo", message.get("photo_file_size"))
    if "file" in message:
        yield _document(message, MEDIA_KINDS.get(words(message.get("media_type")), "document"))
    for node in _nodes(message.get("rich_message")):
        kind = words(node.get("type"))
        for name in _RICH_PHOTOS:
            if name in node or f"{name}_skip_reason" in node:
                yield _photo(node, name, node.get(f"{name}_file_size"))
        if "file" in node or "file_skip_reason" in node:
            shown = MEDIA_KINDS.get(words(node.get("media_type"))) or RICH_KINDS.get(kind)
            yield _document(node, shown or "document")
        if "thumbnail" in node:
            later.append(_ref(node, "thumbnail", "thumbnail"))
    if "thumbnail" in message:
        later.append(_ref(message, "thumbnail", "thumbnail"))
    if "contact_vcard" in message:
        later.append(_ref(message, "contact_vcard", "vcard"))
    yield from later
    yield from _emoji(message)


def _ref(node: Message, key: str, role: str, **known: Any) -> FileRef:
    value = words(node.get(key))
    left_out = _LEFT_OUT.search(value)
    if left_out:
        return FileRef(role, None, REASONS[left_out[1]], **known)
    if not value:
        return FileRef(role, None, words(node.get(f"{key}_skip_reason")) or "unavailable", **known)
    return FileRef(role, value, **known)


def _photo(node: Message, key: str, size: Any) -> FileRef:
    return _ref(node, key, "media", type="photo", size=number(size), mime="image/jpeg")


def _document(node: Message, kind: str) -> FileRef:
    seconds = node.get("duration_seconds")
    return _ref(
        node,
        "file",
        "media",
        type=kind,
        name=words(node.get("file_name")) or None,
        size=number(node.get("file_size")),
        mime=words(node.get("mime_type")) or None,
        duration=seconds if type(seconds) in (int, float) else None,
    )


def _emoji(message: Message) -> Iterator[FileRef]:
    """The pictures of own emoji, which an export has as files when stickers are chosen."""
    parts = [*_parts(message), *_dicts(message.get("reactions"))]
    for part in parts:
        source = words(part.get("document_id"))
        if "/" in source and not _LEFT_OUT.search(source):
            yield FileRef("emoji", source, type="sticker")


def mime_of(ref: FileRef, path: str) -> str | None:
    return ref.mime or mimetypes.guess_type(path)[0]


# --- text ------------------------------------------------------------------------------------


class _Text:
    """A text that grows, with its formatting in the units of the Telegram API."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.length = 0
        self.entities: list[TextEntity] = []

    def add(self, text: str) -> None:
        self.parts.append(text)
        self.length += len(text.encode("utf-16-le")) // 2

    def mark(self, start: int, part: Message) -> None:
        """The formatting of ``part`` for what was added since ``start``."""
        kind = _TEXT_KINDS.get(words(part.get("type")))
        if kind is None or self.length == start:
            return
        url = words(part.get("href")) or None
        if kind == "text_url" and url is None:
            return
        language = words(part.get("language")) or None
        if kind == "code" and language:
            kind = "pre"
        self.entities.append(TextEntity(kind, start, self.length - start, url, language))

    def line(self) -> None:
        if self.parts and not self.parts[-1].endswith("\n"):
            self.add("\n")

    def value(self) -> tuple[str, list[TextEntity]]:
        text = "".join(self.parts)
        return text.rstrip("\n"), self.entities


def text_of(message: Message) -> tuple[str, list[TextEntity]]:
    """The text of a message with its formatting."""
    text = _Text()
    rich = message.get("rich_message")
    if rich is not None:
        _add_rich(text, rich, block=True)
        return text.value()
    _add_parts(text, _parts(message))
    todo = message.get("todo_list")
    if not text.length and isinstance(todo, dict):
        text.add(plain(todo.get("title")))
        for item in _dicts(todo.get("answers")):
            text.add(f"\n• {plain(item.get('text'))}")
    return "".join(text.parts), text.entities


def plain(value: Any) -> str:
    """A text that may be one string or parts of it."""
    text = _Text()
    _add_parts(text, _as_parts(value))
    return "".join(text.parts)


def _parts(message: Message) -> list[dict[str, Any]]:
    return _as_parts(message.get("text_entities") or message.get("text"))


def _as_parts(value: Any) -> list[dict[str, Any]]:
    values = value if isinstance(value, list) else [value]
    return [
        one if isinstance(one, dict) else {"type": "plain", "text": one}
        for one in values
        if isinstance(one, dict | str)
    ]


def _add_parts(text: _Text, parts: list[dict[str, Any]]) -> None:
    for part in parts:
        start = text.length
        text.add(words(part.get("text")))
        text.mark(start, part)


def _add_rich(text: _Text, node: Any, *, block: bool) -> None:
    """A part of ``rich_message``: a block ends its line, a text has formatting inside."""
    if isinstance(node, str):
        text.add(words(node))
    elif isinstance(node, list):
        for one in node:
            _add_rich(text, one, block=block)
    elif isinstance(node, dict):
        start = text.length
        for key, value in node.items():
            if key in ("source", "formula"):
                text.add(words(value))
            elif key in _RICH_TEXT or key in _RICH_MORE:
                if key == "content" and isinstance(value, str):
                    continue  # the kind of a quote
                _add_rich(text, value, block=block and key != "text")
                if key in ("title", "author") and block:
                    text.line()
        text.mark(start, node)
        if block:
            text.line()


def _nodes(node: Any) -> Iterator[dict[str, Any]]:
    """Every object inside ``rich_message``."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _nodes(value)
    elif isinstance(node, list):
        for one in node:
            yield from _nodes(one)


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [one for one in value if isinstance(one, dict)] if isinstance(value, list) else []


# --- what has no file ------------------------------------------------------------------------


def poll_of(message: Message) -> dict[str, Any] | None:
    poll = message.get("poll")
    if not isinstance(poll, dict):
        return None
    return {
        "question": plain(poll.get("question")),
        "options": [
            {"text": plain(one.get("text")), "voters": number(one.get("voters"))}
            for one in _dicts(poll.get("answers"))
        ],
        "total_voters": number(poll.get("total_voters")),
        "closed": poll.get("closed") is True,
    }


def unsaved_kind(message: Message) -> dict[str, Any] | None:
    """What a message shows besides a text and a file: a place, a contact, a game."""
    if message.get("type") == "unsupported":
        return {"type": "unsupported"}
    if "location_information" in message or "place_name" in message:
        found = message.get("location_information")
        place = found if isinstance(found, dict) else {}
        details = {
            "lat": _degrees(place.get("latitude")),
            "long": _degrees(place.get("longitude")),
            "title": words(message.get("place_name")) or None,
            "address": words(message.get("address")) or None,
        }
        return {"type": "geo", **{key: one for key, one in details.items() if one is not None}}
    if "contact_information" in message:
        return {"type": "contact"}  # the phone stays in the raw layer only
    for key, kind in (
        ("todo_list", "todo"),
        ("game_title", "game"),
        ("invoice_information", "invoice"),
        ("giveaway_information", "giveaway"),
        ("giveaway_results", "giveaway_results"),
        ("paid_stars_amount", "paid_media"),
    ):
        if key in message:
            value = message[key]
            title = value.get("title") if isinstance(value, dict) else value
            found = {"type": "other", "kind": kind}
            return {**found, "title": plain(title)} if plain(title) else found
    return None


def _degrees(value: Any) -> float | None:
    return value if type(value) in (int, float) else None


def reactions_of(message: Message) -> dict[str, int]:
    found: dict[str, int] = {}
    for one in _dicts(message.get("reactions")):
        kind = words(one.get("type"))
        name = words(one.get("emoji")) if kind == "emoji" else kind
        if kind == "custom_emoji":
            picture = words(one.get("document_id"))
            own = picture and not _LEFT_OUT.search(picture)
            name = f"custom:{picture.rsplit('/', 1)[-1]}" if own else "custom:"
        if name:
            found[name] = found.get(name, 0) + (number(one.get("count")) or 0)
    return {name: count for name, count in found.items() if count > 0}


def service_of(message: Message) -> str | None:
    if message.get("type") != "service":
        return None
    action = words(message.get("action"))
    return SERVICE.get(action, action) or "custom_action"


__all__ = [
    "Clock",
    "FileRef",
    "Message",
    "Peer",
    "files_of",
    "local_time",
    "message_number",
    "mime_of",
    "moment",
    "old_numbers",
    "peer",
    "plain",
    "poll_of",
    "reactions_of",
    "sender",
    "service_of",
    "text_of",
    "unsaved_kind",
    "words",
]
