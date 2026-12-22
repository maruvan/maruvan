"""Strategy ``telegram.channel.mtproto``: channels, groups and chats with an account (catalog 1.6).

Telegram is read over MTProto through :class:`~.client.TelegramClientPort` (ADR-0003) with
the user's own session ``telegram:NAME``, created by ``maruvan auth login telegram``. The
history goes in batches of 100 from the newest message down, so that ``max_messages`` and
``date_from`` stop early; each batch is followed by its media and, with ``comments``, by
the comment threads of its posts. Nothing goes over HTTP, so there is no WARC: the client
objects are kept without loss in ``data/raw/telegram/`` and the client, its version, the
API layer and the data center go to the manifest (never the phone number, NFR-PRIV-04).

FloodWait is honoured: the job waits as long as Telegram asks, reporting ``wait`` events;
a wait longer than ``max_flood_wait`` stops the job with exit code 7 and keeps the partial
capture, which the same command continues later. The state lives in
``.tmp/telegram-mtproto.sqlite`` (``resumable``); ``incremental`` saves only messages newer
than the previous capture of the same chat.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import hashlib
import json
import math
import mimetypes
import os
import re
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any, ClassVar, TypeVar

from pydantic import BaseModel, ByteSize, ConfigDict, Field, model_validator

from maruvan_core.context import JobContext
from maruvan_core.credentials import NAME_PATTERN, TELEGRAM, TelegramSession
from maruvan_core.errors import AccessDenied, Blocked, MaruvanError, UsageError
from maruvan_core.events import utc_now
from maruvan_core.ids import new_id
from maruvan_core.package import PackageWriter, sha256_file
from maruvan_core.plugin_api import (
    NEEDS_ACCOUNT,
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
    Text,
)

from ..formats import TELEGRAM_MTPROTO_FORMATS, extra_schema
from . import client as port
from .client import (
    DEFAULT_MEDIA_TYPES,
    INSTALL_TELETHON,
    ChatInfo,
    ChatNotFound,
    ChatPrivate,
    ChatRef,
    MediaTooLarge,
    MediaType,
    MediaUnavailable,
    Peer,
    RateLimited,
    RawMessage,
    TelegramClientPort,
    TelegramError,
    chat_ref,
)
from .richtext import to_html

T = TypeVar("T")

STRATEGY_ID = "telegram.channel.mtproto"
RAW_DIR = "raw/telegram"
STATE_FILE = "telegram-mtproto.sqlite"
BATCH = 100
WAIT_STEP = 60.0
"""A long FloodWait is reported once a minute with the time left."""
MAX_TEXT = 1_000_000
SKIPPED_HEADER = ("time", "item", "reason")
DEFAULT_SUFFIX = {
    "photo": ".jpg",
    "video": ".mp4",
    "round": ".mp4",
    "animation": ".mp4",
    "voice": ".ogg",
    "audio": ".mp3",
    "sticker": ".webp",
}
ACCOUNT_RISK = (
    "telegram.channel.mtproto reads Telegram with the user's own account: heavy use can get "
    "the account limited or banned by Telegram, so use a separate account made for archiving "
    "(FR-AUTH-08). Maruvan uses the Telegram API: the Telegram API Terms of Service and the "
    "terms on content licensing and AI scraping apply (FR-STR-12, ADR-0003)"
)
ACCOUNT_RISK_RU = (
    "Работает через аккаунт пользователя: при активном использовании Telegram может "
    "ограничить или заблокировать аккаунт, лучше завести отдельный аккаунт для архивирования. "
    "Maruvan использует Telegram API, действуют условия Telegram API и условия о "
    "лицензировании контента и скрейпинге для ИИ"
)

_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
"""Waits of the strategy: batch pauses and FloodWait. Tests replace it."""


class TelegramMtprotoOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credential: str | None = Field(
        default=None,
        pattern=rf"^{TELEGRAM}:{NAME_PATTERN}$",
        description=(
            "Telegram login: telegram:NAME, created by `maruvan auth login telegram` and listed "
            "in the project's credentials. By default the only telegram: reference there."
        ),
    )
    max_messages: int | None = Field(
        default=None, ge=1, description="Stop after this many messages, newest first."
    )
    date_from: dt.date | None = Field(default=None, description="Oldest day to save (UTC).")
    date_to: dt.date | None = Field(default=None, description="Newest day to save (UTC).")
    comments: bool = Field(
        default=False,
        description="Save the comments of channel posts from the linked discussion group.",
    )
    media_types: list[MediaType] = Field(
        default_factory=lambda: list(DEFAULT_MEDIA_TYPES),
        description="Media to download; an empty list saves text only.",
    )
    max_media_bytes: ByteSize = Field(
        default=ByteSize(100_000_000), description="Larger media files are skipped."
    )
    media_concurrency: int = Field(
        default=2, ge=1, le=4, description="Media files downloaded at the same time."
    )
    batch_delay: float = Field(
        default=1.0, ge=0, le=60, description="Seconds between batches of 100 messages."
    )
    max_flood_wait: float = Field(
        default=3600,
        ge=0,
        le=86400,
        description=(
            "Longest FloodWait, in seconds, the job waits out; a longer one stops it with "
            "exit code 7 and the same command continues later."
        ),
    )
    join_invite: bool = Field(
        default=False,
        description=(
            "Join the chat of an invite link when the account is not a member yet. "
            "Only after the user agreed: joining is visible to the chat's members."
        ),
    )
    incremental: bool = Field(
        default=False,
        description="Save only messages newer than the previous capture of this chat.",
    )

    @model_validator(mode="after")
    def _period(self) -> TelegramMtprotoOptions:
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from is after date_to")
        return self


class TelegramChannelMtproto:
    id: ClassVar[str] = STRATEGY_ID
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Telegram с аккаунтом (MTProto)",
        "en": "Telegram with an account (MTProto)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Полная история канала, группы или чата через аккаунт пользователя: сообщения, "
            "медиа любого размера, правки, реакции, по желанию комментарии"
        ),
        "en": (
            "The full history of a channel, group or chat through the user's account: "
            "messages, media of any size, edits, reactions, optionally comments"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Полная история: документы и медиа любого размера, правки, реакции",
            "Закрытые каналы и группы, где состоит аккаунт; комментарии к постам",
        ),
        "en": (
            "The full history: documents and media of any size, edits, reactions",
            "Closed channels and groups the account is a member of; comments on posts",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Нужен аккаунт Telegram: вход `maruvan auth login telegram` в терминале",
            "Нет веб-копии (WARC): MTProto не HTTP",
        ),
        "en": (
            "Needs a Telegram account: `maruvan auth login telegram` in a terminal",
            "No web copy (WARC): MTProto is not HTTP",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset(
        {"telegram.channel", "telegram.group", "telegram.chat"}
    )
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {"resumable", "incremental", "needs_auth"}
    )
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ("telethon", "credential:telegram")
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:telegram"})
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"account", "channel", "comment", "media", "message"}),
        platform="telegram",
        extra_schema=extra_schema(STRATEGY_ID),
        formats=TELEGRAM_MTPROTO_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = TelegramMtprotoOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if chat_ref(candidate.canonical_url) is None:
            return Assessment(applicable=False)
        warnings: list[Text] = [{"ru": ACCOUNT_RISK_RU, "en": ACCOUNT_RISK}]
        access = NEEDS_ACCOUNT
        if not port.telethon_installed():
            warnings.append(
                {
                    "ru": f"Нужна библиотека Telethon: {INSTALL_TELETHON}",
                    "en": f"the Telethon library is not installed: {INSTALL_TELETHON}",
                }
            )
            access = NEEDS_ACCOUNT / 2
        estimate = dict(candidate.estimate)
        last = estimate.get("last_message_id")
        if isinstance(last, int):
            requests = -(-last // BATCH)
            pause = TelegramMtprotoOptions().batch_delay  # it paces the batches, not the rate
            estimate.update(requests=requests, duration_s=math.ceil(requests * pause))
        return Assessment(
            applicable=True,
            rating=Rating(completeness=1, speed=0.9, access=access, reliability=0.7),
            warnings=warnings,
            estimate=estimate,
            requires=["credential:telegram"],
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = TelegramMtprotoOptions.model_validate(options.model_dump())
        ref = _target(candidate.canonical_url)
        warnings = [ACCOUNT_RISK]
        plan: dict[str, Any] = {
            "chat": str(ref),
            "estimate": {"messages": None, "requests": None, "bytes": None},
            "warnings": warnings,
        }
        if not port.telethon_installed():
            warnings.append(f"the Telethon library is not installed: {INSTALL_TELETHON}")
            return plan
        try:
            session = ctx.credentials.telegram_session(_credential(ctx, opts))
        except MaruvanError as exc:
            warnings.append(str(exc))
            return plan
        plan["credential"] = session.ref
        with session.lock():
            client = port.open_client(session)
            try:
                await client.connect()
                chat, invite = await _find_chat(client, ref)
                if chat is None:
                    assert invite is not None
                    plan.update(title=invite.title, kind=invite.kind, members=invite.participants)
                    warnings.append(
                        f"the account is not a member of {invite.title!r}: join_invite: true joins "
                        "it with this account; set it only after the user agreed"
                    )
                    return plan
                details = await client.full_info(chat)
            except RateLimited as exc:
                warnings.append(
                    f"Telegram asks to wait {exc.seconds:.0f} s (FloodWait); retry later"
                )
                return plan
            except (AccessDenied, ChatNotFound, TelegramError) as exc:
                warnings.append(str(exc))
                return plan
            finally:
                await client.disconnect()
        total = details.total_messages
        messages = min(total, opts.max_messages) if total and opts.max_messages else total
        plan.update(
            title=chat.title,
            kind=chat.kind,
            members=details.participants,
            newest_id=details.newest_id,
            comments_available=details.linked_chat_id is not None,
        )
        plan["estimate"] = {
            "messages": messages,
            "requests": -(-messages // BATCH) if messages else None,
            "bytes": None,
        }
        plan["note"] = (
            "the count is Telegram's total for the chat; dates, media types and size limits "
            "narrow it, comments add requests"
        )
        if opts.comments and details.linked_chat_id is None:
            warnings.append("the chat has no discussion group: there are no comments to save")
        return plan

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = TelegramMtprotoOptions.model_validate(options.model_dump())
        ref = _target(candidate.canonical_url)
        session = ctx.credentials.telegram_session(_credential(ctx, opts))
        ctx.events.warning(ACCOUNT_RISK)
        with session.lock():
            client = port.open_client(session)
            capture = MtprotoCapture(ctx, ref, opts, client, session)
            try:
                await capture.call(client.connect)
                return await capture.run()
            finally:
                await client.disconnect()
                session.update_info(last_used_at=utc_now())


def _target(url: str) -> ChatRef:
    ref = chat_ref(url)
    if ref is None:
        raise UsageError(
            "not a Telegram chat link: use https://t.me/<name>, https://t.me/c/<id>, "
            "an invite link https://t.me/+<hash> or @name"
        )
    return ref


def _credential(ctx: JobContext, opts: TelegramMtprotoOptions) -> str:
    if opts.credential:
        return opts.credential
    refs = [ref for ref in ctx.credentials.refs if ref.startswith(f"{TELEGRAM}:")]
    if len(refs) == 1:
        return refs[0]
    if refs:
        raise UsageError(
            "several Telegram logins are listed in credentials: choose one with the option "
            "credential"
        )
    raise AccessDenied(
        "telegram.channel.mtproto needs a Telegram login listed in the project, such as "
        "`credentials: [telegram:main]`; the user creates it in their own terminal with "
        "`maruvan auth login telegram --label main`"
    )


async def _find_chat(
    client: TelegramClientPort, ref: ChatRef
) -> tuple[ChatInfo | None, port.InviteInfo | None]:
    """The chat of a link; for an invite link of a chat the account is not in, the invite."""
    if ref.kind != "invite":
        return await client.resolve(ref), None
    invite = await client.check_invite(ref.value)
    return (invite.chat, None) if invite.member and invite.chat else (None, invite)


class State:
    """Durable state of a capture in SQLite, autocommitted: it survives ``kill -9``."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, data TEXT)",
        "CREATE TABLE IF NOT EXISTS comments (post INTEGER, id INTEGER, data TEXT,"
        " PRIMARY KEY (post, id))",
        "CREATE TABLE IF NOT EXISTS threads (post INTEGER PRIMARY KEY, state TEXT)",
        "CREATE TABLE IF NOT EXISTS accounts (key TEXT PRIMARY KEY, data TEXT)",
        "CREATE TABLE IF NOT EXISTS media (key TEXT PRIMARY KEY, data TEXT)",
        "CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, data TEXT)",
    )

    def __init__(self, path: Path) -> None:
        self.path = path
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        for statement in self.SCHEMA:
            self.db.execute(statement)

    def get(self, key: str) -> Any:
        row = self.db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key: str, value: Any) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def count(self, table: str) -> int:
        assert table in ("messages", "comments", "accounts")  # table names are never input
        return int(self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def media(self, key: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT data FROM media WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put_media(self, key: str, data: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO media (key, data) VALUES (?, ?)",
            (key, json.dumps(data, ensure_ascii=False)),
        )

    def close(self) -> None:
        self.db.close()


def _iso(value: dt.datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(message: RawMessage) -> dict[str, Any]:
    """A message for the state and the raw layer: parsed fields and the lossless object."""
    return {
        "id": message.id,
        "chat_id": message.chat_id,
        "date": _iso(message.date),
        "edit_date": _iso(message.edit_date),
        "text": message.text,
        "entities": [asdict(e) for e in message.entities],
        "service": message.service,
        "views": message.views,
        "forwards": message.forwards,
        "replies": message.replies,
        "comments": message.comments,
        "reactions": message.reactions,
        "post_author": message.post_author,
        "grouped_id": message.grouped_id,
        "reply_to_id": message.reply_to_id,
        "reply_to_top_id": message.reply_to_top_id,
        "forward": message.forward,
        "sender": asdict(message.sender) if message.sender else None,
        "media": asdict(message.media) if message.media else None,
        "pinned": message.pinned,
        "noforwards": message.noforwards,
        "message": message.raw,
    }


def _human(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


class MtprotoCapture:
    state: State

    def __init__(
        self,
        ctx: JobContext,
        ref: ChatRef,
        opts: TelegramMtprotoOptions,
        client: TelegramClientPort,
        session: TelegramSession,
    ) -> None:
        self.ctx = ctx
        self.ref = ref
        self.opts = opts
        self.client = client
        self.session = session
        self.chat: ChatInfo
        self.flood_lock = asyncio.Lock()
        self.calls = 0
        self.flood_waits = 0
        self.waited = 0.0
        self.bytes = 0

    # --- requests and FloodWait --------------------------------------------------------------

    async def call(self, request: Callable[[], Awaitable[T]]) -> T:
        """One request to Telegram; a FloodWait is waited out and the request repeated."""
        while True:
            async with self.flood_lock:  # another task may be waiting out a FloodWait
                pass
            self.calls += 1
            try:
                return await request()
            except RateLimited as exc:
                await self.flood_wait(exc.seconds)

    async def page(self, request: Callable[[], AsyncIterator[RawMessage]]) -> list[RawMessage]:
        async def collect() -> list[RawMessage]:
            return [message async for message in request()]

        return await self.call(collect)

    async def flood_wait(self, seconds: float) -> None:
        async with self.flood_lock:
            if seconds > self.opts.max_flood_wait:
                resume_at = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=seconds)
                message = (
                    f"Telegram asks to wait {_human(seconds)} (FloodWait), longer than "
                    f"max_flood_wait ({_human(self.opts.max_flood_wait)}): the capture is "
                    f"paused and kept; run the same command after "
                    f"{resume_at.strftime('%Y-%m-%d %H:%M')} UTC to continue"
                )
                self.ctx.events.emit("blocked", level="warning", seconds=seconds, message=message)
                raise Blocked(message)
            self.flood_waits += 1
            self.waited += seconds
            self.ctx.events.state("waiting")
            remaining = seconds
            while remaining > 0:
                self.ctx.events.wait(
                    remaining, f"Telegram rate limit (FloodWait): {_human(remaining)} left"
                )
                step = min(remaining, WAIT_STEP)
                await _sleep(step)
                remaining -= step
            self.ctx.events.state("running")

    async def concurrently(self, jobs: list[Callable[[], Awaitable[None]]]) -> None:
        """Run jobs with at most ``media_concurrency`` at a time; the first failure wins."""
        if not jobs:
            return
        gate = asyncio.Semaphore(self.opts.media_concurrency)

        async def guarded(job: Callable[[], Awaitable[None]]) -> None:
            async with gate:
                await job()

        try:
            async with asyncio.TaskGroup() as group:
                for job in jobs:
                    group.create_task(guarded(job))
        except ExceptionGroup as failed:
            errors = list(failed.exceptions)
            first = next((e for e in errors if isinstance(e, MaruvanError)), errors[0])
            raise first from None

    # --- capture -----------------------------------------------------------------------------

    async def run(self) -> RunOutput:
        package = self.ctx.require_package()
        self.state = State(package.tmp / STATE_FILE)
        try:
            resuming = self.state.get("chat") is not None
            self.chat = await self._open_chat()
            if resuming:
                self.ctx.events.emit(
                    "log",
                    level="info",
                    message=f"resuming: {self.state.count('messages')} messages saved",
                )
            else:
                await self._start(package)
            await self._history(package)
            return self._finish(package)
        finally:
            self.state.close()

    async def _open_chat(self) -> ChatInfo:
        chat, invite = await self.call(lambda: _find_chat(self.client, self.ref))
        if chat is not None:
            return chat
        assert invite is not None
        if not self.opts.join_invite:
            raise AccessDenied(
                f"the account is not a member of {invite.title!r} "
                f"({invite.participants or '?'} members): join it in the Telegram app, or set "
                "join_invite: true once the user agreed to join with this account"
            )
        self.ctx.events.warning(
            f"joining {invite.title!r} by the invite link (join_invite: true); "
            "the members of the chat see the account join"
        )
        return await self.call(lambda: self.client.join_by_invite(self.ref.value))

    async def _start(self, package: PackageWriter) -> None:
        chat = self.chat
        details = await self.call(lambda: self.client.full_info(chat))
        floor, parent = 0, None
        if self.opts.incremental:
            previous = self._previous()
            if previous is None:
                self.ctx.events.emit(
                    "log",
                    level="info",
                    message="incremental: no earlier capture of this chat, saving all of it",
                )
            else:
                parent, floor = previous
                self.ctx.events.emit(
                    "log",
                    level="info",
                    message=f"incremental: messages newer than {floor} (capture {parent})",
                )
        info = self.client.info
        self.state.put(
            "chat",
            {
                "id": chat.id,
                "kind": chat.kind,
                "title": chat.title,
                "username": chat.username,
                "url": chat.url,
                "chat": chat.raw,
                "full": details.raw,
                "about": details.about,
                "participants": details.participants,
                "linked_chat_id": details.linked_chat_id,
                "pinned_id": details.pinned_id,
                "total_messages": details.total_messages,
                "newest_id": details.newest_id,
                "captured_at": utc_now(),
                "client": {"name": info.name, "version": info.version, "layer": info.layer},
            },
        )
        self.state.put("floor", floor)
        self.state.put("parent", parent)
        self.state.put("cursor", 0)
        if details.has_photo:
            await self._chat_photo(package)
        if self.opts.comments and details.linked_chat_id is None:
            self.ctx.events.warning("the chat has no discussion group: there are no comments")
        self.ctx.events.emit(
            "log",
            level="info",
            message=f"{chat.kind} {chat.title or chat.prefix}: "
            f"{details.total_messages if details.total_messages is not None else '?'} messages"
            + (f", {details.participants} members" if details.participants else ""),
        )

    def _previous(self) -> tuple[str, int] | None:
        """``(capture_id, newest message id)`` of the latest earlier capture of this chat."""
        folder = self.ctx.captures_dir
        if folder is None or not folder.is_dir():
            return None
        for path in sorted(folder.iterdir(), reverse=True):
            if not path.is_dir() or path.name.endswith((".partial", ".abandoned")):
                continue
            try:
                manifest = json.loads((path / "maruvan.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            coverage = manifest.get("coverage") or {}
            if (manifest.get("strategy") or {}).get("id") != STRATEGY_ID:
                continue
            if coverage.get("chat_id") != self.chat.id:
                continue
            newest = coverage.get("newest_id")
            if isinstance(newest, int):
                return str(manifest["capture_id"]), newest
        return None

    async def _chat_photo(self, package: PackageWriter) -> None:
        relpath = "media/_channel/photo.jpg"
        target = package.path(relpath)
        try:
            saved = await self.call(lambda: self.client.download_chat_photo(self.chat, target))
        except (MediaUnavailable, TelegramError) as exc:
            self._skip("chat photo", f"failed:{exc}")
            return
        if saved:
            size = target.stat().st_size
            row = {
                "type": "photo",
                "state": "saved",
                "path": f"data/{relpath}",
                "size": size,
                "sha256": sha256_file(target),
                "mime": "image/jpeg",
            }
            self.state.put_media("chat_photo", row)
            self.bytes += size

    async def _history(self, package: PackageWriter) -> None:
        opts = self.opts
        while not self.state.get("history_done"):
            cursor = int(self.state.get("cursor") or 0)
            floor = int(self.state.get("floor") or 0)
            offset_date = None
            if not cursor and opts.date_to:
                next_day = opts.date_to + dt.timedelta(days=1)
                offset_date = dt.datetime.combine(next_day, dt.time.min, dt.UTC)
            batch = await self.page(
                functools.partial(
                    self.client.iter_messages,
                    self.chat,
                    min_id=floor,
                    max_id=cursor,
                    offset_date=offset_date,
                    limit=BATCH,
                )
            )
            batch = [m for m in batch if m.id > floor and (not cursor or m.id < cursor)]
            if not batch:
                self.state.put("history_done", True)
                break
            saved, stop = self._save_batch(batch)
            await self._media_of(package, saved, "message")
            if opts.comments:
                await self._comments(package, saved)
            lowest = min(m.id for m in batch)
            done = stop is not None or len(batch) < BATCH or lowest <= floor + 1
            if stop is not None and stop != "date_from":
                self.state.put("stopped_by", stop)
            self.state.put("cursor", lowest)
            if done:
                self.state.put("history_done", True)
            total = (self.state.get("chat") or {}).get("total_messages")
            self.ctx.events.progress(
                "telegram",
                done=self.state.count("messages"),
                total=opts.max_messages or total,
                bytes_=self.bytes,
                current=f"message {lowest}",
            )
            if not done and opts.batch_delay:
                await _sleep(opts.batch_delay)

    def _save_batch(self, batch: list[RawMessage]) -> tuple[list[RawMessage], str | None]:
        opts = self.opts
        saved: list[RawMessage] = []
        total = self.state.count("messages")
        for message in sorted(batch, key=lambda m: -m.id):  # newest first
            day = message.date.astimezone(dt.UTC).date() if message.date else None
            if opts.date_to and day and day > opts.date_to:
                continue
            if opts.date_from and day and day < opts.date_from:
                return saved, "date_from"
            known = self.state.db.execute(
                "SELECT 1 FROM messages WHERE id = ?", (message.id,)
            ).fetchone()
            if known is None and opts.max_messages and total >= opts.max_messages:
                return saved, "max_messages"
            self.state.db.execute(  # a resumed batch replaces what it saved before
                "INSERT OR REPLACE INTO messages (id, data) VALUES (?, ?)",
                (message.id, json.dumps(_record(message), ensure_ascii=False)),
            )
            saved.append(message)
            total += known is None
            if self.chat.kind != "channel":
                self._account(message.sender)
        return saved, None

    def _account(self, peer: Peer | None) -> None:
        """Authors of group messages and comments: ``account`` entities (catalog 1.6)."""
        if peer is None or (peer.kind != "user" and peer.id == self.chat.id):
            return
        self.state.db.execute(
            "INSERT OR REPLACE INTO accounts (key, data) VALUES (?, ?)",
            (f"{peer.kind}/{peer.id}", json.dumps(asdict(peer), ensure_ascii=False)),
        )

    async def _comments(self, package: PackageWriter, posts: list[RawMessage]) -> None:
        for post in posts:
            if not (post.comments and post.replies):
                continue
            known = self.state.db.execute(
                "SELECT state FROM threads WHERE post = ?", (post.id,)
            ).fetchone()
            if known is not None:
                continue
            try:
                await self._thread(package, post)
                state = "saved"
            except (ChatPrivate, ChatNotFound, TelegramError) as exc:
                self._skip(f"comments of {post.id}", f"failed:{exc}")
                state = "failed"
            self.state.db.execute(
                "INSERT OR REPLACE INTO threads (post, state) VALUES (?, ?)", (post.id, state)
            )

    async def _thread(self, package: PackageWriter, post: RawMessage) -> None:
        cursor = 0
        while True:
            batch = await self.page(
                functools.partial(
                    self.client.iter_replies, self.chat, post.id, max_id=cursor, limit=BATCH
                )
            )
            batch = [c for c in batch if not cursor or c.id < cursor]
            if not batch:
                return
            for comment in batch:
                self.state.db.execute(
                    "INSERT OR REPLACE INTO comments (post, id, data) VALUES (?, ?, ?)",
                    (post.id, comment.id, json.dumps(_record(comment), ensure_ascii=False)),
                )
                self._account(comment.sender)
            await self._media_of(package, batch, "comment")
            cursor = min(c.id for c in batch)
            if len(batch) < BATCH:
                return
            if self.opts.batch_delay:
                await _sleep(self.opts.batch_delay)

    # --- media -------------------------------------------------------------------------------

    async def _media_of(
        self, package: PackageWriter, messages: list[RawMessage], scope: str
    ) -> None:
        jobs: list[Callable[[], Awaitable[None]]] = [
            functools.partial(self._download, package, message, scope)
            for message in messages
            if message.media is not None and message.media.downloadable
        ]
        await self.concurrently(jobs)

    async def _download(self, package: PackageWriter, message: RawMessage, scope: str) -> None:
        info = message.media
        assert info is not None
        key = f"{scope}:{message.chat_id}:{message.id}"
        known = self.state.media(key)
        if known is not None and known["state"] in ("saved", "skipped"):
            return
        row: dict[str, Any] = {
            "type": info.type,
            "size": info.size,
            "mime": info.mime,
            "name": info.name,
        }
        limit = int(self.opts.max_media_bytes)
        if info.type not in self.opts.media_types:
            self.state.put_media(key, {**row, "state": "skipped", "reason": "media_types"})
            return
        if info.size is not None and info.size > limit:
            self._skip(key, "max_media_bytes")
            self.state.put_media(key, {**row, "state": "skipped", "reason": "max_media_bytes"})
            return
        folder = f"media/comments/{message.id}" if scope == "comment" else f"media/{message.id}"
        relpath = f"{folder}/1-{info.type}{_suffix(info.type, info.name, info.mime)}"
        part = package.tmp / "media" / (re.sub(r"[^0-9A-Za-z_-]", "-", key) + ".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        try:
            size = await self.call(
                lambda: self.client.download_media(message, part, resume=True, max_bytes=limit)
            )
        except MediaTooLarge:
            part.unlink(missing_ok=True)
            self._skip(key, "max_media_bytes")
            self.state.put_media(key, {**row, "state": "skipped", "reason": "max_media_bytes"})
            return
        except (MediaUnavailable, ChatPrivate, TelegramError) as exc:
            self._skip(key, f"failed:{exc}")
            self.state.put_media(key, {**row, "state": "failed", "reason": str(exc)})
            return
        target = package.path(relpath)
        os.replace(part, target)
        mime = info.mime or mimetypes.guess_type(target.name)[0]
        self.state.put_media(
            key,
            {
                **row,
                "state": "saved",
                "path": f"data/{relpath}",
                "size": size,
                "sha256": sha256_file(target),
                "mime": mime,
            },
        )
        self.bytes += size

    def _skip(self, item: str, reason: str) -> None:
        self.state.db.execute(
            "INSERT INTO log (data) VALUES (?)",
            (json.dumps([utc_now(), item, reason], ensure_ascii=False),),
        )

    # --- results -----------------------------------------------------------------------------

    def _finish(self, package: PackageWriter) -> RunOutput:
        chat_doc = self.state.get("chat") or {}
        media = {
            str(key): json.loads(data)
            for key, data in self.state.db.execute("SELECT key, data FROM media")
        }
        saved_media = [row for row in media.values() if row["state"] == "saved"]
        for row in saved_media:  # roles are not kept across a resume: register them all here
            package.register(row["path"].removeprefix("data/"), "file", row.get("mime"))
        info = self.client.info
        channel_path = f"{RAW_DIR}/channel.json"
        photo = media.get("chat_photo")
        document = {**chat_doc, "photo": photo["path"] if photo else None}
        package.path(channel_path).write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        package.register(channel_path, "raw", "application/json")
        lines = self._write_messages(package, media)
        comment_lines = self._write_comments(package, media) if self.opts.comments else {}
        account_lines = self._write_accounts(package)
        self._write_skipped(package)

        ids = [int(row[0]) for row in self.state.db.execute("SELECT id FROM messages ORDER BY id")]
        floor = int(self.state.get("floor") or 0)
        stopped_by = self.state.get("stopped_by")
        failed = [row for row in media.values() if row["state"] == "failed"]
        skipped = [row for row in media.values() if row["state"] == "skipped"]
        threads = dict(self.state.db.execute("SELECT post, state FROM threads").fetchall())
        failed_threads = [post for post, state in threads.items() if state == "failed"]
        coverage: dict[str, Any] = {
            "complete": not (stopped_by or failed or failed_threads),
            "chat_id": self.chat.id,
            "chat_kind": self.chat.kind,
            "messages": len(ids),
            "newest_id": max(ids) if ids else (floor or None),
            "oldest_id": min(ids) if ids else None,
            "media": {"saved": len(saved_media), "skipped": len(skipped), "failed": len(failed)},
        }
        if floor:
            coverage["min_id"] = floor
        if self.opts.comments:
            coverage["comments"] = {
                "threads": len(threads),
                "comments": self.state.count("comments"),
                "failed_threads": len(failed_threads),
            }
        if stopped_by:
            coverage["stopped_by"] = stopped_by
        notes = []
        if stopped_by == "max_messages":
            notes.append(
                f"stopped at max_messages ({self.opts.max_messages}); older messages are left"
            )
        if failed:
            notes.append(
                f"{len(failed)} media files failed to download (see data/logs/skipped.tsv)"
            )
        if failed_threads:
            notes.append(f"comments of {len(failed_threads)} posts failed to load")
        too_large = sum(1 for row in skipped if row.get("reason") == "max_media_bytes")
        if too_large:
            notes.append(f"{too_large} media files are larger than max_media_bytes and skipped")
        if self.flood_waits:
            notes.append(f"waited {_human(self.waited)} for Telegram rate limits")
        stats = {
            "entities": self._entity_counts(saved_media),
            "messages": len(ids),
            "comments": self.state.count("comments"),
            "accounts": self.state.count("accounts"),
            "media": len(saved_media),
            "bytes": self.bytes or sum(int(row.get("size") or 0) for row in saved_media),
            "errors": len(failed) + len(failed_threads),
            "telegram_requests": self.calls,
            "flood_waits": self.flood_waits,
            "flood_wait_seconds": round(self.waited),
        }
        self.session.update_info(dc=info.dc)
        return RunOutput(
            entities=self._entities(chat_doc, media, lines, comment_lines, account_lines),
            stats=stats,
            coverage=coverage,
            status="complete" if coverage["complete"] else "partial",
            message="; ".join(notes) or None,
            software=[{"name": info.name, "version": info.version or "unknown"}],
            environment={
                "telegram": {
                    "client": info.name,
                    "client_version": info.version,
                    "api_layer": info.layer,
                    "dc": info.dc,
                    # the label the user gave, never the phone number (NFR-PRIV-04)
                    "account": self.session.ref,
                }
            },
            parent_capture_id=self.state.get("parent"),
        )

    def _files(self, media: dict[str, dict[str, Any]], key: str) -> list[dict[str, Any]]:
        row = media.get(key)
        return [row] if row else []

    def _write_messages(
        self, package: PackageWriter, media: dict[str, dict[str, Any]]
    ) -> dict[int, int]:
        relpath = f"{RAW_DIR}/messages.jsonl"
        lines: dict[int, int] = {}
        with package.path(relpath).open("w", encoding="utf-8") as fh:
            rows = self.state.db.execute("SELECT id, data FROM messages ORDER BY id")
            for line, (message_id, data) in enumerate(rows, 1):
                record = json.loads(data)
                key = f"message:{record['chat_id']}:{message_id}"
                record["files"] = self._files(media, key)
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                lines[int(message_id)] = line
        package.register(relpath, "raw", "application/jsonl")
        return lines

    def _write_comments(
        self, package: PackageWriter, media: dict[str, dict[str, Any]]
    ) -> dict[tuple[int, int], int]:
        relpath = f"{RAW_DIR}/comments.jsonl"
        lines: dict[tuple[int, int], int] = {}
        with package.path(relpath).open("w", encoding="utf-8") as fh:
            rows = self.state.db.execute("SELECT post, id, data FROM comments ORDER BY post, id")
            for line, (post, comment_id, data) in enumerate(rows, 1):
                record = {"post_id": post, **json.loads(data)}
                key = f"comment:{record['chat_id']}:{comment_id}"
                record["files"] = self._files(media, key)
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                lines[(int(post), int(comment_id))] = line
        package.register(relpath, "raw", "application/jsonl")
        return lines

    def _write_accounts(self, package: PackageWriter) -> dict[str, int]:
        lines: dict[str, int] = {}
        rows = list(self.state.db.execute("SELECT key, data FROM accounts ORDER BY key"))
        if not rows:
            return lines
        relpath = f"{RAW_DIR}/accounts.jsonl"
        with package.path(relpath).open("w", encoding="utf-8") as fh:
            for line, (key, data) in enumerate(rows, 1):
                fh.write(data + "\n")
                lines[str(key)] = line
        package.register(relpath, "raw", "application/jsonl")
        return lines

    def _write_skipped(self, package: PackageWriter) -> list[Path]:
        rows = [json.loads(r[0]) for r in self.state.db.execute("SELECT data FROM log ORDER BY id")]
        if not rows:
            return []
        relpath = "logs/skipped.tsv"
        path = package.path(relpath)
        with path.open("w", encoding="utf-8", newline="") as fh:
            for row in [list(SKIPPED_HEADER), *rows]:
                cells = ("" if v is None else str(v) for v in row)
                fh.write("\t".join(c.replace("\t", " ").replace("\n", " ") for c in cells) + "\n")
        package.register(relpath, "log", "text/tab-separated-values")
        return [path]

    def _entity_counts(self, saved_media: list[dict[str, Any]]) -> dict[str, int]:
        counts = {
            "channel": 1,
            "account": self.state.count("accounts"),
            "message": self.state.count("messages"),
            "comment": self.state.count("comments") if self.opts.comments else 0,
            "media": len(saved_media),
        }
        return {kind: n for kind, n in sorted(counts.items()) if n}

    def _entities(
        self,
        chat_doc: dict[str, Any],
        media: dict[str, dict[str, Any]],
        lines: dict[int, int],
        comment_lines: dict[tuple[int, int], int],
        account_lines: dict[str, int],
    ) -> Iterator[dict[str, Any]]:
        """Entities from the state, as a generator: a large chat is never held in memory.

        The runner reads it after ``run`` has returned and closed the state, so the
        generator opens a connection of its own."""
        db = sqlite3.connect(self.state.path)
        try:
            builder = EntityBuilder(self.ctx, self.chat, media)
            yield from builder.channel(chat_doc)
            accounts = db.execute("SELECT key, data FROM accounts ORDER BY key").fetchall()
            for key, data in accounts:
                yield builder.account(str(key), json.loads(data), account_lines.get(str(key)))
            builder.message_ids = {
                int(row[0]): new_id("ent") for row in db.execute("SELECT id FROM messages")
            }
            for message_id, data in db.execute("SELECT id, data FROM messages ORDER BY id"):
                yield from builder.message(json.loads(data), lines[int(message_id)])
            if not self.opts.comments:
                return
            builder.comment_ids = {
                (int(post), int(comment)): new_id("ent")
                for post, comment in db.execute("SELECT post, id FROM comments")
            }
            rows = db.execute("SELECT post, id, data FROM comments ORDER BY post, id")
            for post, comment_id, data in rows:
                yield from builder.comment(
                    int(post), json.loads(data), comment_lines[(int(post), int(comment_id))]
                )
        finally:
            db.close()


class EntityBuilder:
    """Entities of the same shape as those of ``telegram.channel.preview``, so both
    strategies show alike in the HTML view of ``maruvan export``."""

    def __init__(self, ctx: JobContext, chat: ChatInfo, media: dict[str, dict[str, Any]]) -> None:
        self.ctx = ctx
        self.chat = chat
        self.media = media
        self.channel_id = new_id("ent")
        self.account_ids: dict[str, str] = {}
        self.message_ids: dict[int, str] = {}
        self.comment_ids: dict[tuple[int, int], str] = {}

    def entity(self, kind: str, native_id: str, **fields: Any) -> dict[str, Any]:
        capture = self.ctx.capture_id
        body = {
            "id": fields.pop("id", None) or new_id("ent"),
            "project_id": self.ctx.project_id,
            "kind": kind,
            "platform": "telegram",
            "native_id": native_id,
            "first_seen_capture_id": capture,
            "last_seen_capture_id": capture,
            "deleted_detected_at": None,
            **fields,
        }
        content = json.dumps(fields.get("extra"), sort_keys=True, ensure_ascii=False)
        content += str(fields.get("text") or "") + str(fields.get("title") or "")
        body["content_hash"] = "sha256:" + hashlib.sha256(content.encode()).hexdigest()
        return body

    def ref(self, artifact: str, line: int | None = None) -> dict[str, Any]:
        locator = {"locator": f"line:{line}"} if line else {}
        return {"capture_id": self.ctx.capture_id, "artifact": f"data/{artifact}", **locator}

    def channel(self, doc: dict[str, Any]) -> Iterator[dict[str, Any]]:
        attachments = []
        photo = self.media.get("chat_photo")
        if photo and photo.get("state") == "saved":
            avatar = self.entity(
                "media",
                f"{self.chat.prefix}/photo",
                parent_id=self.channel_id,
                file=_file(photo),
                extra={"type": "photo", "role": "avatar"},
                raw_ref=self.ref(f"{RAW_DIR}/channel.json"),
            )
            attachments.append({"entity_id": avatar["id"], "role": "photo"})
            yield avatar
        yield self.entity(
            "channel",
            self.chat.prefix,
            id=self.channel_id,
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
                "photo": photo["path"] if photo and photo.get("state") == "saved" else None,
            },
            raw_ref=self.ref(f"{RAW_DIR}/channel.json"),
        )

    def account(self, key: str, peer: dict[str, Any], line: int | None) -> dict[str, Any]:
        entity_id = new_id("ent")
        self.account_ids[key] = entity_id
        username = peer.get("username")
        return self.entity(
            "account",
            key,
            id=entity_id,
            url=f"https://t.me/{username}" if username else None,
            title=peer.get("name") or (f"@{username}" if username else None),
            extra={k: peer.get(k) for k in ("id", "kind", "username", "bot")},
            raw_ref=self.ref(f"{RAW_DIR}/accounts.jsonl", line),
        )

    def author(self, record: dict[str, Any]) -> dict[str, Any]:
        sender = record.get("sender")
        if sender and not (sender.get("kind") != "user" and sender.get("id") == self.chat.id):
            key = f"{sender['kind']}/{sender['id']}"
            return {
                "native_id": key,
                "name": sender.get("name") or sender.get("username"),
                "entity_id": self.account_ids.get(key),
            }
        return {
            "native_id": self.chat.prefix,
            "name": record.get("post_author") or self.chat.title,
            "entity_id": self.channel_id,
        }

    def attachments(
        self, record: dict[str, Any], key: str, parent: str, native: str, raw: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
        row = self.media.get(key)
        info = record.get("media") or {}
        if row is None or row.get("state") != "saved":
            state = None
            if info and info.get("downloadable"):
                state = {"type": info.get("type"), "state": (row or {}).get("state", "not_saved")}
                if row and row.get("reason"):
                    state["reason"] = row["reason"]
            return [], [], state
        media_entity = self.entity(
            "media",
            f"{native}/1",
            parent_id=parent,
            file=_file(row),
            extra={key: info.get(key) for key in ("type", "name", "duration")},
            raw_ref=raw,
        )
        attachment = {"entity_id": media_entity["id"], "role": str(info.get("type"))}
        return [media_entity], [attachment], None

    def fields(self, record: dict[str, Any]) -> dict[str, Any]:
        text = str(record.get("text") or "")[:MAX_TEXT]
        entities = [port.TextEntity(**e) for e in record.get("entities") or []]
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

    def message(self, record: dict[str, Any], line: int) -> Iterator[dict[str, Any]]:
        message_id = int(record["id"])
        entity_id = self.message_ids[message_id]
        native = f"{self.chat.prefix}/{message_id}"
        raw = self.ref(f"{RAW_DIR}/messages.jsonl", line)
        key = f"message:{record['chat_id']}:{message_id}"
        media, attachments, media_state = self.attachments(record, key, entity_id, native, raw)
        yield from media
        fields = self.fields(record)
        if media_state:
            fields["extra"]["media"] = media_state
        reply = record.get("reply_to_id")
        yield self.entity(
            "message",
            native,
            id=entity_id,
            url=self.chat.message_url(message_id),
            parent_id=self.channel_id,
            reply_to_id=self.message_ids.get(int(reply)) if reply else None,
            author=self.author(record),
            attachments=attachments,
            raw_ref=raw,
            **fields,
        )

    def comment(self, post: int, record: dict[str, Any], line: int) -> Iterator[dict[str, Any]]:
        comment_id = int(record["id"])
        entity_id = self.comment_ids[(post, comment_id)]
        native = f"{self.chat.prefix}/{post}/comment/{comment_id}"
        raw = self.ref(f"{RAW_DIR}/comments.jsonl", line)
        key = f"comment:{record['chat_id']}:{comment_id}"
        media, attachments, media_state = self.attachments(record, key, entity_id, native, raw)
        yield from media
        fields = self.fields(record)
        if media_state:
            fields["extra"]["media"] = media_state
        fields["extra"]["post_id"] = post
        thread = self.message_ids.get(post)
        reply = record.get("reply_to_id")
        yield self.entity(
            "comment",
            native,
            id=entity_id,
            url=self.chat.message_url(post, comment=comment_id),
            parent_id=thread or self.channel_id,
            thread_id=thread,
            reply_to_id=self.comment_ids.get((post, int(reply))) if reply else None,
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


def _suffix(kind: str, name: str | None, mime: str | None) -> str:
    suffix = Path(name or "").suffix.lower()
    if re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
        return suffix
    if kind in ("photo", "voice", "round", "sticker"):
        return DEFAULT_SUFFIX[kind]
    guessed = mimetypes.guess_extension(mime or "") if mime else None
    return guessed or DEFAULT_SUFFIX.get(kind, "")


__all__ = ["TelegramChannelMtproto", "TelegramMtprotoOptions"]
