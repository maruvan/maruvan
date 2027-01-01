"""Entities of a chat that Telegram Desktop exported, from the files of the package (FR-ENT-07).

They have the shape and the ``native_id`` of those of ``telegram.channel.mtproto``: the viewer shows
both, and the history compares an export with a capture of the same chat.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.drafts import slugify
from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION

from ..telegram.absent import media_line
from ..telegram.client import ChatInfo, chat_ref
from ..telegram.normalize import MAX_TEXT, telegram_entity
from ..telegram.richtext import to_html
from .export import Messages, chats_in
from .messages import (
    Clock,
    Message,
    Peer,
    files_of,
    message_number,
    moment,
    poll_of,
    reactions_of,
    sender,
    service_of,
    text_of,
    unsaved_kind,
    words,
)
from .messages import peer as peer_of

RAW = "raw/telegram_desktop"
EXPORT = f"{RAW}/result.json"
"""The chat as Telegram Desktop wrote it."""
IMPORT = f"{RAW}/import.json"
"""Where it came from, and the time zone of its times."""
FILES = f"{RAW}/files.jsonl"
"""One line per file that a message names, in the order of the messages."""

Entity = dict[str, Any]
Row = dict[str, Any]


def username_in(url: str) -> str | None:
    """The public name in the address of a project: an export does not have it."""
    found = chat_ref(url)
    return found.value if found is not None and found.kind == "username" else None


def prefix_of(chat: ChatInfo) -> str:
    """What the ``native_id`` of everything in the chat begins with. An export of 2018 has no
    number of the chat: its name has to do."""
    if chat.id or chat.username:
        return chat.prefix
    return f"export/{slugify(chat.title or '') or 'chat'}"


def clock_of(doc: Row) -> Clock:
    return Clock(
        [
            (dt.datetime.fromisoformat(str(one["from"])), int(one["minutes"]))
            for one in doc.get("utc_offsets") or []
        ]
    )


class TelegramDesktopNormalizer:
    """``import.telegram_desktop``: the messages of ``result.json``, one at a time."""

    id: ClassVar[str] = "telegram.desktop"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"import.telegram_desktop"})

    def normalize(self, capture: CaptureReader) -> Iterator[Entity]:
        reader = _ChatReader(capture)
        yield reader.channel()
        for offset, message, rows in reader.messages():
            yield from reader.message(offset, message, rows)


def unsaved_files(capture: CaptureReader) -> Iterator[Row]:
    """Lines of ``checked`` for the files of messages that the export does not have."""
    reader = _ChatReader(capture)
    for _, message, rows in reader.messages():
        native = f"{reader.prefix}/{message_number(message)}"
        for n, row in enumerate(_media(rows), 1):
            if row["state"] != "saved":
                yield media_line("message", native, n, str(row["reason"]))


def _media(rows: list[Row]) -> list[Row]:
    return [row for row in rows if row["role"] == "media"]


class _ChatReader:
    def __init__(self, capture: CaptureReader) -> None:
        self.capture = capture
        doc = capture.json(IMPORT)
        self.clock = clock_of(doc)
        self.type = str(doc["chat"].get("type") or "")
        with capture.path(EXPORT).open("rb") as stream:
            found = next(chats_in(stream), None)
        if found is None:
            raise MaruvanError(f"data/{EXPORT} has no chat")
        self.source = found
        self.chat = found.info(old=bool(doc.get("old_numbers")), username=username_in(capture.url))
        self.prefix = prefix_of(self.chat)
        self.channel_id = capture.ids.of("channel", self.prefix)
        self.accounts: set[str] = set()
        self.seen: set[int] = set()

    def messages(self) -> Iterator[tuple[int, Message, list[Row]]]:
        """Every message with its place in the file and the lines of its files."""
        rows = (row for _, row in self.capture.rows(FILES, optional=True))
        row = next(rows, None)
        self.seen.clear()
        with self.capture.path(EXPORT).open("rb") as stream:
            for offset, message in Messages(stream, self.source):
                number = message_number(message)
                if number is None or number in self.seen:
                    continue
                self.seen.add(number)
                own = []
                while row is not None and row["offset"] <= offset:
                    own.append(row)
                    row = next(rows, None)
                yield offset, message, own

    def channel(self) -> Entity:
        extra: dict[str, Any] = {
            "username": self.chat.username,
            "chat_kind": self.chat.kind,
            "chat_type": self.type or None,
        }
        if self.chat.id:
            extra["chat_id"] = self.chat.id
        return telegram_entity(
            self.capture,
            self.channel_id,
            "channel",
            self.prefix,
            url=self.chat.url if self.chat.id or self.chat.username else None,
            title=self.chat.title,
            text=None,
            extra=extra,
            raw_ref=self.capture.raw_ref(EXPORT, "offset:0"),
        )

    def message(self, offset: int, message: Message, rows: list[Row]) -> Iterator[Entity]:
        number = message_number(message)
        native = f"{self.prefix}/{number}"
        entity_id = self.capture.ids.of("message", native)
        raw = self.capture.raw_ref(EXPORT, f"offset:{offset}")
        peer, name = sender(message)
        if peer is not None and not self._is_chat(peer) and peer.key not in self.accounts:
            self.accounts.add(peer.key)
            yield self._account(peer, name, raw)
        attachments, unsaved = [], []
        refs = [ref for ref in files_of(message) if ref.role == "media"]
        media = _media(rows)
        thumbnails = [row["path"] for row in rows if row["role"] == "thumbnail" and "path" in row]
        for n, (ref, row) in enumerate(zip(refs, media, strict=False), 1):
            if row["state"] != "saved":
                unsaved.append({"type": ref.type, "state": row["state"], "reason": row["reason"]})
                if ref.name:
                    unsaved[-1]["name"] = ref.name
                continue
            extra: dict[str, Any] = {
                "type": ref.type,
                "name": ref.name,
                "duration": ref.duration,
            }
            if thumbnails and len(media) == 1:
                extra["thumbnail"] = thumbnails[0]
            entity = telegram_entity(
                self.capture,
                self.capture.ids.of("media", f"{native}/{n}"),
                "media",
                f"{native}/{n}",
                parent_id=entity_id,
                file={key: row.get(key) for key in ("path", "size", "mime", "sha256")},
                extra=extra,
                raw_ref=raw,
            )
            attachments.append({"entity_id": entity["id"], "role": ref.type})
            yield entity
        yield telegram_entity(
            self.capture,
            entity_id,
            "message",
            native,
            url=self._url(number),
            parent_id=self.channel_id,
            author=self._author(message, peer, name),
            attachments=attachments,
            raw_ref=raw,
            **self._fields(message, unsaved),
        )

    def _url(self, number: int | None) -> str | None:
        # the messages of the group that became this supergroup have numbers below zero
        known = self.chat.id or self.chat.username
        return self.chat.message_url(number) if known and number and number > 0 else None

    def _is_chat(self, peer: Peer) -> bool:
        return peer.kind != "user" and peer.id == self.chat.id

    def _account(self, peer: Peer, name: str | None, raw: dict[str, Any]) -> Entity:
        return telegram_entity(
            self.capture,
            self.capture.ids.of("account", peer.key),
            "account",
            peer.key,
            url=None,
            title=name,
            extra={"id": peer.id, "kind": peer.kind},
            raw_ref=raw,
        )

    def _author(self, message: Message, peer: Peer | None, name: str | None) -> dict[str, Any]:
        if peer is not None and not self._is_chat(peer):
            entity_id = self.capture.ids.of("account", peer.key)
            return {"native_id": peer.key, "name": name, "entity_id": entity_id}
        if peer is None and (name or self.chat.kind != "channel"):
            return {"native_id": None, "name": name}
        signature = words(message.get("author"))
        return {
            "native_id": self.prefix,
            "name": signature or self.chat.title,
            "entity_id": self.channel_id,
        }

    def _fields(self, message: Message, unsaved: list[dict[str, Any]]) -> dict[str, Any]:
        text, entities = text_of(message)
        edited = moment(message, self.clock, "edited")
        reply = message.get("reply_to_message_id")
        elsewhere = peer_of(message.get("reply_to_peer_id"))
        extra: dict[str, Any] = {
            "edited": edited is not None,
            "service": service_of(message),
            "signature": words(message.get("author")) or None,
            "forwarded_from": self._forward(message),
            "via_bot": words(message.get("via_bot")) or None,
            "poll": poll_of(message),
            "media": unsaved.pop() if len(unsaved) == 1 else unsaved_kind(message),
            "unavailable_media": unsaved or None,
        }
        if type(reply) is int:
            extra["reply_to"] = {"id": reply, **({"chat": elsewhere.key} if elsewhere else {})}
        here = type(reply) is int and elsewhere is None and reply in self.seen
        reactions = reactions_of(message)
        text = text[:MAX_TEXT]
        return {
            "reply_to_id": self.capture.ids.of("message", f"{self.prefix}/{reply}")
            if here
            else None,
            "created_at": moment(message, self.clock),
            "edited_at": edited,
            "text": text or None,
            "content_html": to_html(text, entities) or None,
            "metrics": {"reactions": reactions} if reactions else {},
            "extra": {key: one for key, one in extra.items() if one not in (None, False)},
        }

    def _forward(self, message: Message) -> dict[str, Any] | None:
        if "forwarded_from" not in message and "forwarded_from_id" not in message:
            return None
        origin = peer_of(message.get("forwarded_from_id"))
        kinds = {"group": "chat"}
        return {
            "name": words(message.get("forwarded_from")) or None,
            "url": None,
            **(
                {"from_id": origin.id, "from_type": kinds.get(origin.kind, origin.kind)}
                if origin
                else {}
            ),
        }


__all__ = [
    "EXPORT",
    "FILES",
    "IMPORT",
    "RAW",
    "TelegramDesktopNormalizer",
    "prefix_of",
    "unsaved_files",
    "username_in",
]
