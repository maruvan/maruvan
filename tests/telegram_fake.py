"""A fake Telegram behind :class:`TelegramClientPort`: no network, no Telethon, no account.

``World`` holds chats, messages, comments and files and scripts FloodWaits and failures;
``FakeClient`` implements the port over it. Tests install it with :func:`install`, which
replaces ``maruvan_strategies.telegram.client.open_client``.

The login of the fake accepts the phone ``PHONE``, the code ``CODE`` and the 2FA password
``PASSWORD``; a logged-in session is a marker file in the session folder.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from maruvan_core.credentials import CredentialStore, TelegramSession
from maruvan_strategies.telegram import client as port
from maruvan_strategies.telegram.client import (
    ChatDetails,
    ChatInfo,
    ChatNotFound,
    ChatPrivate,
    ChatRef,
    ClientInfo,
    InviteInfo,
    LoginFailed,
    MediaInfo,
    MediaTooLarge,
    Peer,
    RateLimited,
    RawMessage,
    SessionInvalid,
    TextEntity,
    UserPrompt,
)

PHONE = "+15550000001"
CODE = "24680"
PASSWORD = "fake-2fa-password"
API_ID = 123456
API_HASH = "0123456789abcdef0123456789abcdef"
MARKER = "fake.session"
CHANNEL = "archivetest"
CHANNEL_ID = 1001
DISCUSSION_ID = 2002
CLOSED_ID = 3003
INVITE = "AbCdEf123456"
GROUP = "testgroup"
GROUP_ID = 4004
MISSING = {13, 14, 30}
IDS = [n for n in range(1, 46) if n not in MISSING]
SECRET_TEXT = "Секретный текст канала"
ALICE = Peer(501, "user", "Alice Example", "alice_example")
BOB = Peer(502, "user", "Bob Example", None)
BIG = 200_000_000


def date(n: int) -> dt.datetime:
    """Five messages a day from 2026-03-01."""
    start = dt.datetime(2026, 3, 1, 8, 15, tzinfo=dt.UTC)
    return start + dt.timedelta(days=(n - 1) // 5, hours=n % 10)


def payload(key: str, size: int) -> bytes:
    seed = hashlib.sha256(key.encode()).digest()
    return (seed * (size // len(seed) + 1))[:size]


@dataclass
class FakeFile:
    key: str
    size: int

    @property
    def data(self) -> bytes:
        return payload(self.key, self.size)


@dataclass
class Chat:
    info: ChatInfo
    details: ChatDetails
    messages: dict[int, RawMessage] = field(default_factory=dict)
    comments: dict[int, list[RawMessage]] = field(default_factory=dict)
    photo: bytes | None = None
    unlisted: set[int] = field(default_factory=set)
    """Messages that Telegram gives by their number, but leaves out of the history."""


def message(
    chat_id: int,
    n: int,
    text: str = "",
    *,
    media: MediaInfo | None = None,
    sender: Peer | None = None,
    **fields: Any,
) -> RawMessage:
    raw = {"_": "Message", "id": n, "peer_id": {"_": "PeerChannel", "channel_id": chat_id}}
    raw.update(message=text, date=date(n).isoformat())
    if media is not None:
        raw["media"] = {"_": f"FakeMedia{media.type}", "size": media.size}
    return RawMessage(
        id=n,
        chat_id=chat_id,
        date=fields.pop("date", date(n)),
        raw=raw,
        text=text,
        media=media,
        sender=sender,
        **fields,
    )


def channel_messages() -> dict[int, RawMessage]:
    messages: dict[int, RawMessage] = {}
    for n in IDS:
        text = f"Сообщение {n}"
        extra: dict[str, Any] = {"views": 100 + n, "forwards": n % 3}
        media = None
        if n == 1:
            text, extra = "", {"service": "channel_create"}
        elif n == 2:
            text = f"{SECRET_TEXT}: курсив и ссылка 😀"
            extra["entities"] = [
                TextEntity("italic", len(SECRET_TEXT) + 2, 6),
                TextEntity("text_url", len(SECRET_TEXT) + 11, 6, url="https://example.org/"),
                TextEntity("text_url", 0, 6, url="javascript:alert(1)"),
            ]
            extra["reactions"] = {"👍": 5, "custom:99": 1}
            extra["edit_date"] = date(n) + dt.timedelta(minutes=5)
        elif n == 3:
            media = MediaInfo("photo", True, size=68, mime="image/jpeg")
        elif n in (7, 8):
            media = MediaInfo("photo", True, size=40 + n, mime="image/jpeg")
            extra["grouped_id"] = 777
        elif n == 10:
            media = MediaInfo("video", True, size=3000, mime="video/mp4", duration=5.0)
        elif n == 12:
            extra["forward"] = {
                "from_name": "Other Channel",
                "from_username": "otherchan",
                "channel_post": 9,
                "from_id": 9009,
                "from_type": "channel",
                "date": None,
                "post_author": None,
            }
        elif n == 15:
            extra["reply_to_id"] = 12
        elif n == 20:
            media = MediaInfo("video", True, size=BIG, mime="video/mp4", name="big.mp4")
        elif n == 25:
            media = MediaInfo(
                "document", True, size=2100, mime="application/pdf", name="report.pdf"
            )
        elif n == 31:
            media = MediaInfo(
                "webpage", False, details={"url": "https://example.org/", "title": "Example"}
            )
        elif n == 33:
            media = MediaInfo(
                "poll",
                False,
                details={"question": "Да?", "options": [{"text": "Да", "voters": 3}]},
            )
        elif n == 35:
            media = MediaInfo("voice", True, size=900, mime="audio/ogg")
        elif n == 40:
            extra.update(replies=3, comments=True)
        elif n == 41:
            extra.update(replies=0, comments=True)
        extra.setdefault("post_author", "Редактор" if n == 4 else None)
        messages[n] = message(CHANNEL_ID, n, text, media=media, **extra)
    return messages


def comments() -> list[RawMessage]:
    """Comments of post 40 in the discussion group, IDs of the group."""
    return [
        message(DISCUSSION_ID, 501, "Первый комментарий", sender=ALICE, reply_to_id=500),
        message(
            DISCUSSION_ID,
            502,
            "Ответ с фото",
            sender=BOB,
            reply_to_id=501,
            media=MediaInfo("photo", True, size=55, mime="image/jpeg"),
        ),
        message(DISCUSSION_ID, 503, "Ещё", sender=ALICE, reply_to_id=500),
    ]


class World:
    """Everything the fake Telegram knows, and what tests make it do."""

    def __init__(self) -> None:
        self.chats: dict[int, Chat] = {}
        self.usernames: dict[str, int] = {}
        self.invites: dict[str, int] = {INVITE: CLOSED_ID}
        self.member: set[int] = {CHANNEL_ID, DISCUSSION_ID, GROUP_ID}
        self.joined: list[int] = []
        self.floods: dict[str, list[float]] = {}
        """FloodWaits to raise, in order, at the next calls of a method."""
        self.fail_download: dict[str, int] = {}
        """Raise RuntimeError after writing this many bytes of a file (an interruption)."""
        self.errors: dict[str, list[Exception | None]] = {}
        """What the next calls of a method raise, in order; ``None`` lets one through."""
        self.half: set[str] = set()
        """The methods that write a half of the file before they raise one of ``errors``."""
        self.unavailable: set[str] = set()
        self.calls: list[str] = []
        self.offsets: list[tuple[str, int]] = []
        self.logged_out: list[str] = []
        self.revoked: set[str] = set()
        self._build()

    def _build(self) -> None:
        channel = ChatInfo(CHANNEL_ID, "channel", "Archive Test", CHANNEL, {"_": "Channel"})
        self.add(
            Chat(
                channel,
                ChatDetails(
                    about="Канал для тестов архивации",
                    participants=1234,
                    linked_chat_id=DISCUSSION_ID,
                    pinned_id=12,
                    total_messages=len(IDS),
                    newest_id=max(IDS),
                    has_photo=True,
                    raw={"_": "ChannelFull", "id": CHANNEL_ID},
                ),
                channel_messages(),
                {40: comments()},
                photo=payload("avatar", 120),
            )
        )
        closed = ChatInfo(CLOSED_ID, "channel", "Closed Channel", None, {"_": "Channel"})
        self.add(
            Chat(
                closed,
                ChatDetails(participants=7, total_messages=5, newest_id=5),
                {n: message(CLOSED_ID, n, f"Закрытое {n}") for n in range(1, 6)},
            )
        )
        group = ChatInfo(GROUP_ID, "supergroup", "Test Group", GROUP, {"_": "Channel"})
        self.add(
            Chat(
                group,
                ChatDetails(participants=3, total_messages=3, newest_id=3),
                {
                    1: message(GROUP_ID, 1, "Привет", sender=ALICE),
                    2: message(GROUP_ID, 2, "Привет!", sender=BOB, reply_to_id=1),
                    3: message(GROUP_ID, 3, "Пока", sender=ALICE),
                },
            )
        )

    def add(self, chat: Chat) -> None:
        self.chats[chat.info.id] = chat
        if chat.info.username:
            self.usernames[chat.info.username.lower()] = chat.info.id

    def flood(self, method: str, *seconds: float) -> None:
        self.floods.setdefault(method, []).extend(seconds)

    def fail(self, method: str, *errors: Exception | None) -> None:
        self.errors.setdefault(method, []).extend(errors)

    def check(self, method: str) -> None:
        self.calls.append(method)
        pending = self.floods.get(method)
        if pending:
            raise RateLimited(pending.pop(0))
        if method not in self.half:
            self.raise_error(method)

    def raise_error(self, method: str) -> None:
        errors = self.errors.get(method)
        error = errors.pop(0) if errors else None
        if error is not None:
            raise error

    def chat(self, chat_id: int) -> Chat:
        if chat_id not in self.member:
            raise ChatPrivate(f"chat {chat_id}: not a member")
        return self.chats[chat_id]


class FakeClient:
    """:class:`TelegramClientPort` over a :class:`World`."""

    def __init__(self, session: TelegramSession, world: World) -> None:
        self.session = session
        self.world = world
        session.api()  # like the real adapter: no api.json, no client

    @property
    def info(self) -> ClientInfo:
        return ClientInfo("fake-telegram", "0.0.1", 999, 2)

    def _marker(self) -> Path:
        return self.session.client_file(MARKER)

    async def connect(self) -> None:
        self.world.check("connect")
        if not self._marker().exists() or self.session.name in self.world.revoked:
            raise SessionInvalid(f"{self.session.ref} is not logged in")

    async def disconnect(self) -> None:
        self.world.calls.append("disconnect")

    async def login(self, phone: str, ask: UserPrompt) -> None:
        if phone != PHONE:
            raise LoginFailed("PHONE_NUMBER_INVALID")
        if await ask("code") != CODE:
            raise LoginFailed("the login code was not accepted")
        if await ask("password") != PASSWORD:
            raise LoginFailed("the 2FA password was not accepted")
        self._marker().write_text("auth-key-of-the-fake", encoding="utf-8")

    async def logout(self) -> None:
        self.world.check("logout")
        if not self._marker().exists():
            raise SessionInvalid("not logged in")
        self._marker().unlink()
        self.world.logged_out.append(self.session.name)

    async def resolve(self, ref: ChatRef) -> ChatInfo:
        self.world.check("resolve")
        if ref.kind == "username":
            chat_id = self.world.usernames.get(ref.value.lower())
            if chat_id is None:
                raise ChatNotFound(f"{ref}: not found")
        else:
            chat_id = int(ref.value)
            if chat_id not in self.world.chats:
                raise ChatNotFound(f"{ref}: not found")
        return self.world.chat(chat_id).info

    async def check_invite(self, invite: str) -> InviteInfo:
        self.world.check("check_invite")
        chat_id = self.world.invites.get(invite)
        if chat_id is None:
            raise ChatNotFound("invite link expired")
        chat = self.world.chats[chat_id]
        if chat_id in self.world.member:
            return InviteInfo(True, chat.info.title, None, chat.info.kind, chat.info)
        return InviteInfo(False, chat.info.title, chat.details.participants, chat.info.kind)

    async def join_by_invite(self, invite: str) -> ChatInfo:
        self.world.check("join_by_invite")
        chat_id = self.world.invites[invite]
        self.world.member.add(chat_id)
        self.world.joined.append(chat_id)
        return self.world.chats[chat_id].info

    async def full_info(self, chat: ChatInfo) -> ChatDetails:
        self.world.check("full_info")
        return self.world.chat(chat.id).details

    async def iter_messages(
        self,
        chat: ChatInfo,
        *,
        min_id: int = 0,
        max_id: int = 0,
        offset_date: dt.datetime | None = None,
        limit: int | None = None,
        reverse: bool = False,
    ) -> AsyncIterator[RawMessage]:
        self.world.check("iter_messages")
        there = self.world.chat(chat.id)
        found = [
            m
            for m in there.messages.values()
            if m.id > max(min_id, there.details.raw.get("available_min_id", 0))
            and m.id not in there.unlisted
            and (not max_id or m.id < max_id)
            and (offset_date is None or max_id or (m.date is not None and m.date < offset_date))
        ]
        found.sort(key=lambda m: m.id, reverse=not reverse)
        for item in found[:limit]:
            yield item

    async def get_messages(self, chat: ChatInfo, ids: list[int]) -> list[RawMessage | None]:
        self.world.check("get_messages")
        there = self.world.chat(chat.id)
        hidden = there.details.raw.get("available_min_id", 0)
        return [there.messages.get(i) if i > hidden else None for i in ids]

    async def iter_replies(
        self, chat: ChatInfo, post_id: int, *, max_id: int = 0, limit: int | None = None
    ) -> AsyncIterator[RawMessage]:
        self.world.check("iter_replies")
        found = [
            c
            for c in self.world.chat(chat.id).comments.get(post_id, [])
            if not max_id or c.id < max_id
        ]
        found.sort(key=lambda c: c.id, reverse=True)
        for item in found[:limit]:
            yield item

    async def download_media(
        self, message: RawMessage, dest: Path, *, resume: bool = True, max_bytes: int | None = None
    ) -> int:
        key = f"{message.chat_id}/{message.id}"
        self.world.check("download_media")
        await asyncio.sleep(0)  # like a request: a failure cancels the downloads next to it
        assert message.media is not None and message.media.size is not None
        if key in self.world.unavailable:
            raise port.MediaUnavailable("FILE_REFERENCE_EXPIRED twice")
        data = payload(key, message.media.size)
        offset = dest.stat().st_size if resume and dest.exists() else 0
        self.world.offsets.append((key, offset))
        stop = self.world.fail_download.pop(key, None)
        with dest.open("ab" if offset else "wb") as fh:
            if stop is not None:
                fh.write(data[offset:stop])
                raise RuntimeError(f"connection lost while downloading {key}")
            if "download_media" in self.world.half and self.world.errors.get("download_media"):
                fh.write(data[offset : len(data) // 2])
                fh.flush()
                self.world.raise_error("download_media")
                offset = max(offset, len(data) // 2)
            fh.write(data[offset:])
        if max_bytes is not None and len(data) > max_bytes:
            raise MediaTooLarge(f"{len(data)} bytes")
        return len(data)

    async def download_chat_photo(self, chat: ChatInfo, dest: Path) -> bool:
        self.world.check("download_chat_photo")
        photo = self.world.chat(chat.id).photo
        if photo is None:
            return False
        if "download_chat_photo" in self.world.half:
            dest.write_bytes(photo[: len(photo) // 2])
            self.world.raise_error("download_chat_photo")
        dest.write_bytes(photo)
        return True


def install(monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    monkeypatch.setattr(port, "open_client", lambda session: FakeClient(session, world))


def logged_in(store: CredentialStore, name: str = "main") -> TelegramSession:
    """A session as ``maruvan auth login telegram`` leaves it, for the fake."""
    session = store.create_telegram_session(name)
    session.save_api(API_ID, API_HASH)
    session.client_file(MARKER).write_text("auth-key-of-the-fake", encoding="utf-8")
    session.update_info(client="fake-telegram", created_at="2026-12-01T00:00:00Z")
    return session
