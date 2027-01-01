"""Entities of Telegram captures, built from their raw files (FR-ENT-07).

Both strategies write what they read from Telegram to ``data/raw/`` and leave the entities
to the normalizers here, during the capture and later in ``maruvan normalize``. The
entities of both have the same shape, so they show alike in the HTML view of
``maruvan export``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.warc import mask_url

from .client import ChatInfo, TextEntity
from .parse import channel_ref
from .richtext import to_html

PREVIEW_RAW = "raw/telegram_preview"
MTPROTO_RAW = "raw/telegram"
MAX_TEXT = 1_000_000

Entity = dict[str, Any]


def telegram_entity(
    capture: CaptureReader, entity_id: str, kind: str, native_id: str, **fields: Any
) -> Entity:
    """An entity of any Telegram strategy."""
    content = json.dumps(fields.get("extra"), sort_keys=True, ensure_ascii=False)
    content += str(fields.get("text") or "") + str(fields.get("title") or "")
    return {
        "id": entity_id,
        "project_id": capture.project_id,
        "kind": kind,
        "platform": "telegram",
        "native_id": native_id,
        "first_seen_capture_id": capture.capture_id,
        "last_seen_capture_id": capture.capture_id,
        "deleted_detected_at": None,
        **fields,
        "content_hash": "sha256:" + hashlib.sha256(content.encode()).hexdigest(),
    }


class PreviewNormalizer:
    """``telegram.channel.preview``: the messages read from the pages of ``t.me/s/``."""

    id: ClassVar[str] = "telegram.preview"
    version: ClassVar[str] = "1.1"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"telegram.channel.preview"})

    def normalize(self, capture: CaptureReader) -> Iterator[Entity]:
        ref = channel_ref(capture.url)
        if ref is None:
            raise MaruvanError(f"{capture.url} is not a channel link")
        channel = capture.json(f"{PREVIEW_RAW}/channel.json")
        preview = channel.get("preview") or {}
        channel_id = capture.ids.of("channel", ref.name)
        yield telegram_entity(
            capture,
            channel_id,
            "channel",
            ref.name,
            url=ref.public_url,
            title=channel.get("title") or preview.get("title"),
            text=channel.get("description") or preview.get("description"),
            extra={
                "username": ref.name,
                "subscribers": channel.get("subscribers") or preview.get("subscribers_approx"),
                "counters": preview.get("counters") or {},
                "verified": bool(channel.get("verified") or preview.get("verified")),
                "photo": channel.get("photo") or preview.get("photo"),
            },
            raw_ref=capture.raw_ref(f"{PREVIEW_RAW}/channel.json"),
        )
        by_id: dict[int, str] = {}
        for line, message in capture.rows(f"{PREVIEW_RAW}/messages.jsonl"):
            native = f"{ref.name}/{message['id']}"
            message_id = by_id[int(message["id"])] = capture.ids.of("message", native)
            attachments = []
            items = message.get("media") or []
            for n, (item, row) in enumerate(
                zip(items, message.get("files") or [], strict=False), 1
            ):
                if row is None or row["state"] not in ("saved", "truncated"):
                    continue
                media = telegram_entity(
                    capture,
                    capture.ids.of("media", f"{native}/{n}"),
                    "media",
                    f"{native}/{n}",
                    url=mask_url(str(item["url"])),
                    parent_id=message_id,
                    file=_file(row),
                    extra={"type": item["type"], "truncated": row["state"] == "truncated"},
                    raw_ref=capture.raw_ref(
                        row["warc"].removeprefix("data/"), f"offset:{row['offset']}"
                    ),
                )
                attachments.append({"entity_id": media["id"], "role": item["type"]})
                yield media
            yield self._message(
                capture, ref.name, message, line, by_id, attachments=attachments, parent=channel_id
            )

    def _message(
        self,
        capture: CaptureReader,
        channel: str,
        message: Entity,
        line: int,
        by_id: dict[int, str],
        *,
        attachments: list[Entity],
        parent: str,
    ) -> Entity:
        reply = message.get("reply_to") or {}
        return telegram_entity(
            capture,
            by_id[int(message["id"])],
            "message",
            f"{channel}/{message['id']}",
            url=message["url"],
            parent_id=parent,
            reply_to_id=by_id.get(int(reply["id"])) if reply.get("id") else None,
            author={
                "native_id": channel,
                "name": message.get("signature") or message.get("author"),
            },
            created_at=message.get("date"),
            text=str(message.get("text") or "")[:MAX_TEXT] or None,
            content_html=message.get("html") or None,
            attachments=attachments,
            metrics={"views": message["views_count"]} if message.get("views_count") else {},
            extra={
                key: message[key]
                for key in (
                    "views",
                    "edited",
                    "service",
                    "signature",
                    "forwarded_from",
                    "reply_to",
                    "link_preview",
                    "poll",
                    "unavailable_media",
                )
                if message.get(key)
            },
            raw_ref=capture.raw_ref(f"{PREVIEW_RAW}/messages.jsonl", f"line:{line}"),
        )


class MtprotoNormalizer:
    """``telegram.channel.mtproto``: the objects of the client, saved without loss."""

    id: ClassVar[str] = "telegram.mtproto"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"telegram.channel.mtproto"})

    def normalize(self, capture: CaptureReader) -> Iterator[Entity]:
        """A generator: a large chat is never held in memory."""
        doc = capture.json(f"{MTPROTO_RAW}/channel.json")
        builder = _ChatEntities(capture, doc)
        yield from builder.channel(doc)
        for line, peer in capture.rows(f"{MTPROTO_RAW}/accounts.jsonl", optional=True):
            yield builder.account(peer, line)
        messages = f"{MTPROTO_RAW}/messages.jsonl"
        # a message may answer one that comes later in the file
        builder.messages = {int(record["id"]) for _, record in capture.rows(messages)}
        for line, record in capture.rows(messages):
            yield from builder.message(record, line)
        comments = f"{MTPROTO_RAW}/comments.jsonl"
        builder.comments = {
            (int(record["post_id"]), int(record["id"]))
            for _, record in capture.rows(comments, optional=True)
        }
        for line, record in capture.rows(comments, optional=True):
            yield from builder.comment(record, line)


class _ChatEntities:
    def __init__(self, capture: CaptureReader, doc: dict[str, Any]) -> None:
        self.capture = capture
        self.chat = ChatInfo(
            id=int(doc["id"]), kind=doc["kind"], title=doc["title"], username=doc.get("username")
        )
        self.channel_id = capture.ids.of("channel", self.chat.prefix)
        self.accounts: set[str] = set()
        self.messages: set[int] = set()
        self.comments: set[tuple[int, int]] = set()

    def message_id(self, message: Any) -> str | None:
        """The entity of a message of the chat, ``None`` when the capture does not have it."""
        if not message or int(message) not in self.messages:
            return None
        return self.capture.ids.of("message", f"{self.chat.prefix}/{int(message)}")

    def comment_id(self, post: int, comment: Any) -> str | None:
        if not comment or (post, int(comment)) not in self.comments:
            return None
        return self.capture.ids.of("comment", self._comment_native(post, int(comment)))

    def _comment_native(self, post: int, comment: int) -> str:
        return f"{self.chat.prefix}/{post}/comment/{comment}"

    def channel(self, doc: dict[str, Any]) -> Iterator[Entity]:
        attachments = []
        raw = self.capture.raw_ref(f"{MTPROTO_RAW}/channel.json")
        photo = doc.get("photo")
        if photo:
            native = f"{self.chat.prefix}/photo"
            avatar = telegram_entity(
                self.capture,
                self.capture.ids.of("media", native),
                "media",
                native,
                parent_id=self.channel_id,
                # Telegram gives chat photos as JPEG, and the strategy saves them as such
                file={
                    **self.capture.file_info(str(photo).removeprefix("data/")),
                    "mime": "image/jpeg",
                },
                extra={"type": "photo", "role": "avatar"},
                raw_ref=raw,
            )
            attachments.append({"entity_id": avatar["id"], "role": "photo"})
            yield avatar
        yield telegram_entity(
            self.capture,
            self.channel_id,
            "channel",
            self.chat.prefix,
            url=self.chat.url,
            title=doc.get("title"),
            text=doc.get("about"),
            attachments=attachments,
            metrics={"members": doc["participants"]} if doc.get("participants") else {},
            extra={
                "username": self.chat.username,
                "chat_id": self.chat.id,
                "chat_kind": self.chat.kind,
                "subscribers": doc.get("participants"),
                "linked_chat_id": doc.get("linked_chat_id"),
                "pinned_id": doc.get("pinned_id"),
                "total_messages": doc.get("total_messages"),
                "photo": photo,
            },
            raw_ref=raw,
        )

    def account(self, peer: dict[str, Any], line: int) -> Entity:
        key = f"{peer['kind']}/{peer['id']}"
        self.accounts.add(key)
        username = peer.get("username")
        return telegram_entity(
            self.capture,
            self.capture.ids.of("account", key),
            "account",
            key,
            url=f"https://t.me/{username}" if username else None,
            title=peer.get("name") or (f"@{username}" if username else None),
            extra={k: peer.get(k) for k in ("id", "kind", "username", "bot")},
            raw_ref=self.capture.raw_ref(f"{MTPROTO_RAW}/accounts.jsonl", f"line:{line}"),
        )

    def author(self, record: dict[str, Any]) -> dict[str, Any]:
        sender = record.get("sender")
        if sender and not (sender.get("kind") != "user" and sender.get("id") == self.chat.id):
            key = f"{sender['kind']}/{sender['id']}"
            return {
                "native_id": key,
                "name": sender.get("name") or sender.get("username"),
                "entity_id": self.capture.ids.of("account", key) if key in self.accounts else None,
            }
        return {
            "native_id": self.chat.prefix,
            "name": record.get("post_author") or self.chat.title,
            "entity_id": self.channel_id,
        }

    def attachments(
        self, record: dict[str, Any], parent: str, native: str, raw: dict[str, Any]
    ) -> tuple[list[Entity], list[dict[str, Any]], dict[str, Any] | None]:
        """The media entity of a message, its place in ``attachments``, or why it is absent."""
        row = next(iter(record.get("files") or []), None)
        info = record.get("media") or {}
        if row is None or row.get("state") != "saved":
            state = None
            if info and info.get("downloadable"):
                state = {"type": info.get("type"), "state": (row or {}).get("state", "not_saved")}
                if row and row.get("reason"):
                    state["reason"] = row["reason"]
            return [], [], state
        media = telegram_entity(
            self.capture,
            self.capture.ids.of("media", f"{native}/1"),
            "media",
            f"{native}/1",
            parent_id=parent,
            file=_file(row),
            extra={key: info.get(key) for key in ("type", "name", "duration")},
            raw_ref=raw,
        )
        return [media], [{"entity_id": media["id"], "role": str(info.get("type"))}], None

    def fields(self, record: dict[str, Any]) -> dict[str, Any]:
        text = str(record.get("text") or "")[:MAX_TEXT]
        entities = [TextEntity(**e) for e in record.get("entities") or []]
        info = record.get("media") or {}
        extra: dict[str, Any] = {
            "edited": record.get("edit_date") is not None,
            "service": record.get("service"),
            "signature": record.get("post_author"),
            "grouped_id": record.get("grouped_id"),
            "pinned": record.get("pinned") or None,
            "noforwards": record.get("noforwards") or None,
        }
        forward = record.get("forward")
        if forward:
            username = forward.get("from_username")
            post = forward.get("channel_post")
            url = f"https://t.me/{username}/{post}" if username and post else None
            extra["forwarded_from"] = {"name": forward.get("from_name"), "url": url, **forward}
        if record.get("reply_to_id"):
            extra["reply_to"] = {
                "id": record["reply_to_id"],
                "top_id": record.get("reply_to_top_id"),
            }
        if info.get("type") == "webpage":
            extra["link_preview"] = info.get("details")
        elif info.get("type") == "poll":
            extra["poll"] = info.get("details")
        elif info and not info.get("downloadable"):
            extra["media"] = {"type": info.get("type"), **(info.get("details") or {})}
        metrics = {key: record[key] for key in ("views", "forwards", "replies") if record.get(key)}
        if record.get("reactions"):
            metrics["reactions"] = record["reactions"]
        return {
            "created_at": record.get("date"),
            "edited_at": record.get("edit_date"),
            "text": text or None,
            "content_html": to_html(text, entities) or None,
            "metrics": metrics,
            "extra": {k: v for k, v in extra.items() if v not in (None, False)},
        }

    def message(self, record: dict[str, Any], line: int) -> Iterator[Entity]:
        message_id = int(record["id"])
        native = f"{self.chat.prefix}/{message_id}"
        entity_id = self.capture.ids.of("message", native)
        raw = self.capture.raw_ref(f"{MTPROTO_RAW}/messages.jsonl", f"line:{line}")
        media, attachments, media_state = self.attachments(record, entity_id, native, raw)
        yield from media
        fields = self.fields(record)
        if media_state:
            fields["extra"]["media"] = media_state
        yield telegram_entity(
            self.capture,
            entity_id,
            "message",
            native,
            url=self.chat.message_url(message_id),
            parent_id=self.channel_id,
            reply_to_id=self.message_id(record.get("reply_to_id")),
            author=self.author(record),
            attachments=attachments,
            raw_ref=raw,
            **fields,
        )

    def comment(self, record: dict[str, Any], line: int) -> Iterator[Entity]:
        post, comment = int(record["post_id"]), int(record["id"])
        native = self._comment_native(post, comment)
        entity_id = self.capture.ids.of("comment", native)
        raw = self.capture.raw_ref(f"{MTPROTO_RAW}/comments.jsonl", f"line:{line}")
        media, attachments, media_state = self.attachments(record, entity_id, native, raw)
        yield from media
        fields = self.fields(record)
        if media_state:
            fields["extra"]["media"] = media_state
        fields["extra"]["post_id"] = post
        thread = self.message_id(post)
        yield telegram_entity(
            self.capture,
            entity_id,
            "comment",
            native,
            url=self.chat.message_url(post, comment=comment),
            parent_id=thread or self.channel_id,
            thread_id=thread,
            reply_to_id=self.comment_id(post, record.get("reply_to_id")),
            author=self.author(record),
            attachments=attachments,
            raw_ref=raw,
            **fields,
        )


def _file(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "path": row["path"],
        "size": int(row["size"]),
        "mime": row.get("mime"),
        "sha256": row["sha256"],
    }


__all__ = [
    "MTPROTO_RAW",
    "PREVIEW_RAW",
    "MtprotoNormalizer",
    "PreviewNormalizer",
    "telegram_entity",
]
