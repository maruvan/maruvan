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
capture, which the same command continues later. So does a connection that goes away at any
request, a login that ends, a chat that is not there any more and an error of Telegram
(FR-JOB-07); for one file or one thread an error only leaves it out, a 5xx until there are too many
(:meth:`MtprotoCapture._lose`). The state lives in
``.tmp/telegram-mtproto.sqlite`` (``resumable``); ``incremental`` saves only messages newer
than the previous capture of the same chat.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import itertools
import json
import math
import mimetypes
import re
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import asdict
from pathlib import Path
from typing import Any, ClassVar, TypeVar

from pydantic import BaseModel, ByteSize, ConfigDict, Field, model_validator

from maruvan_core.context import JobContext
from maruvan_core.credentials import NAME_PATTERN, TELEGRAM, TelegramSession
from maruvan_core.errors import (
    AccessDenied,
    Blocked,
    ConnectionLost,
    MaruvanError,
    StorageUnavailable,
    Unreachable,
    UsageError,
)
from maruvan_core.events import utc_now
from maruvan_core.history import HistoryUnavailable
from maruvan_core.normalize import CaptureReader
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
from ..listed import MAX_LOST
from . import client as port
from .absent import (
    GONE,
    NO_MESSAGE,
    NOT_LISTED,
    PRESENT,
    WITNESSES,
    Known,
    NoAnswer,
    area,
    ask_by_number,
    finished_captures,
    known_messages,
    message_line,
    other_chat,
    unsaved_media,
)
from .client import (
    DEFAULT_MEDIA_TYPES,
    INSTALL_TELETHON,
    ChatInfo,
    ChatNotFound,
    ChatPrivate,
    ChatRef,
    MediaInfo,
    MediaTooLarge,
    MediaType,
    MediaUnavailable,
    Peer,
    RateLimited,
    RawMessage,
    ServerFailure,
    TelegramClientPort,
    TelegramError,
    chat_ref,
)
from .normalize import MTPROTO_RAW as RAW_DIR
from .normalize import MtprotoNormalizer

T = TypeVar("T")

STRATEGY_ID = "telegram.channel.mtproto"
STATE_FILE = "telegram-mtproto.sqlite"
BATCH = 100
WAIT_STEP = 60.0
"""A long FloodWait is reported once a minute with the time left."""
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
    checks_source: ClassVar[bool] = True  # by the id of the chat, see _same_chat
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
            except (
                AccessDenied,
                ChatNotFound,
                ConnectionLost,
                TelegramError,
                Unreachable,
            ) as exc:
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
                return await capture.run()
            except Blocked:
                raise
            except MaruvanError as exc:
                exc.nothing_saved = not capture.started  # else the runner keeps the capture
                raise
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
        # messages that Telegram told of and that are not saved; a comment has its post
        "CREATE TABLE IF NOT EXISTS checked (post INTEGER, id INTEGER, state TEXT, reason TEXT,"
        " PRIMARY KEY (post, id))",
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

    def has_message(self, message: int) -> bool:
        query = "SELECT 1 FROM messages WHERE id = ?"
        return self.db.execute(query, (message,)).fetchone() is not None

    def without_file(self, scope: str) -> list[dict[str, Any]]:
        """The messages or the comments with a file that there is no answer about yet, the
        newest first."""
        query = f"SELECT data FROM {scope}s ORDER BY id DESC"  # "message" or "comment"
        rows = (json.loads(row[0]) for row in self.db.execute(query))
        return [
            row
            for row in rows
            if (row["media"] or {}).get("downloadable")
            and self.media(_media_key(scope, row["chat_id"], row["id"])) is None
        ]

    def without_comments(self) -> list[int]:
        """The posts with comments whose thread was not read to its end, the newest first."""
        query = (
            "SELECT data FROM messages WHERE id NOT IN (SELECT post FROM threads) ORDER BY id DESC"
        )
        rows = (json.loads(row[0]) for row in self.db.execute(query))
        return [row["id"] for row in rows if row["comments"] and row["replies"]]

    def replace(self, scope: str, message: RawMessage) -> None:
        """Take a saved message or comment as it is now."""
        data = json.dumps(_record(message), ensure_ascii=False)
        self.db.execute(f"UPDATE {scope}s SET data = ? WHERE id = ?", (data, message.id))

    def put_media(self, key: str, data: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO media (key, data) VALUES (?, ?)",
            (key, json.dumps(data, ensure_ascii=False)),
        )

    def check(self, message: int, state: str, reason: str, post: int = 0) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO checked (post, id, state, reason) VALUES (?, ?, ?, ?)",
            (post, message, state, reason),
        )

    def checked(self) -> list[tuple[int, int, str, str]]:
        """The messages that are not saved: post (0 for a message of the chat), id, state and
        reason."""
        return self.db.execute(
            "SELECT post, id, state, reason FROM checked AS c WHERE NOT EXISTS "
            "(SELECT 1 FROM messages WHERE c.post = 0 AND id = c.id) ORDER BY post, id"
        ).fetchall()

    def put_back(self, table: str, keys: list[str | int]) -> None:
        """Forget that files (``media``) or ``threads`` were left out: the next run finds that
        there is no answer about them and asks again."""
        column = {"media": "key", "threads": "post"}[table]
        for key in keys:
            self.db.execute(f"DELETE FROM {table} WHERE {column} = ?", (key,))
        names = {str(key) if table == "media" else _thread_name(key) for key in keys}
        for row, data in self.db.execute("SELECT id, data FROM log").fetchall():
            if json.loads(data)[1] in names:
                self.db.execute("DELETE FROM log WHERE id = ?", (row,))

    def close(self) -> None:
        self.db.close()


def _iso(value: dt.datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _thread_name(post: str | int) -> str:
    """The comments of a post in the log."""
    return f"comments of {post}"


def _media_key(scope: str, chat: int, message: int) -> str:
    """A file in the state: of a ``message`` of the chat or of a ``comment``."""
    return f"{scope}:{chat}:{message}"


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


def _media_row(info: MediaInfo) -> dict[str, Any]:
    return {"type": info.type, "size": info.size, "mime": info.mime, "name": info.name}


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
        self.started = False
        """The state has the chat, so there is something to continue."""
        self.lost: dict[str, list[str | int]] = {"media": [], "threads": []}
        """The files and the threads in a row that Telegram failed to give, see :meth:`_lose`."""

    # --- requests and FloodWait --------------------------------------------------------------

    async def call(self, request: Callable[[], Awaitable[T]], *, optional: bool = False) -> T:
        """One request to Telegram; a FloodWait is waited out and the request repeated. One
        longer than ``max_flood_wait`` stops the job, unless the capture can do without the
        answer (``optional``)."""
        while True:
            async with self.flood_lock:  # another task may be waiting out a FloodWait
                pass
            self.calls += 1
            try:
                return await request()
            except RateLimited as exc:
                if optional and exc.seconds > self.opts.max_flood_wait:
                    raise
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
            # the last of what _start writes: without it an earlier run was killed in between
            self.started = resuming = self.state.get("cursor") is not None
            await self.call(self.client.connect)
            self.chat = await self._open_chat()
            if resuming:
                self._same_chat()
                self.ctx.events.emit(
                    "log",
                    level="info",
                    message=f"resuming: {self.state.count('messages')} messages saved",
                )
            else:
                await self._start()
                self.started = True
            await self._chat_photo(package)
            await self._history(package)
            if resuming:
                await self._left(package)
            await self._absent()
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

    def _same_chat(self) -> None:
        """Whether the address still leads to the chat that the capture was begun with: the name of
        one that is gone may belong to another now, and their messages have the same numbers."""
        begun = int(self.state.get("chat")["id"])
        if self.chat.id != begun:
            raise ChatNotFound(
                f"{self.ref} is another chat now ({self.chat.id}) than the one of the interrupted "
                f"capture ({begun}); --fresh sets that capture aside and saves this chat"
            )

    async def _start(self) -> None:
        """Write down the chat and where its history begins. A run that is killed here leaves no
        ``cursor``, and the next one starts again."""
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
        self.state.put("photo_asked", not details.has_photo)
        self.state.put("cursor", 0)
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
        for path in finished_captures(self.ctx.captures_dir):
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
        """The photo of the chat, unless an earlier run got an answer about it (FR-JOB-06). The
        state of a capture that an earlier version began does not tell, so it is asked for."""
        if self.state.get("photo_asked") or self.state.media("chat_photo"):
            return
        relpath = "media/_channel/photo.jpg"
        part = package.tmp / "media" / "chat-photo.part"
        saved = False
        try:
            with package.writes.to(part):  # the client maps the errors of the network
                part.parent.mkdir(parents=True, exist_ok=True)
                saved = await self.call(lambda: self.client.download_chat_photo(self.chat, part))
        except (MediaUnavailable, ChatPrivate, ServerFailure, TelegramError) as exc:
            self._skip("chat photo", f"failed:{exc}")
            self.ctx.events.warning(f"the photo of the chat is not saved: {exc}")
        if saved:
            target = package.move_file(relpath, part)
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
        self.state.put("photo_asked", True)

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
                self.state.put("read_to_end", True)
                self.state.put("history_done", True)
                break
            if not cursor:
                self.state.put("top", max(m.id for m in batch))
            saved, stop = self._save_batch(batch)
            await self._media_of(package, saved, "message")
            if opts.comments:
                await self._comments(package, [m.id for m in saved if m.comments and m.replies])
            lowest = min(m.id for m in batch)
            done = stop is not None or len(batch) < BATCH or lowest <= floor + 1
            if stop is not None and stop != "date_from":
                self.state.put("stopped_by", stop)
            self.state.put("cursor", lowest)
            if done:
                self.state.put("read_to_end", stop is None)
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
        """The messages of a batch that the capture has, and what stopped it. Those that it had
        before are among them, also behind the limit: a run that was interrupted at this batch
        saved them, perhaps without their media and comments (FR-JOB-06)."""
        opts = self.opts
        saved: list[RawMessage] = []
        stop: str | None = None
        total = self.state.count("messages")
        for message in sorted(batch, key=lambda m: -m.id):  # newest first
            known = self.state.has_message(message.id)
            if not known:
                day = message.date.astimezone(dt.UTC).date() if message.date else None
                if opts.date_to and day and day > opts.date_to:
                    self.state.check(message.id, PRESENT, "date_to")
                    continue
                if stop is None and opts.date_from and day and day < opts.date_from:
                    stop = "date_from"
                if stop is None and opts.max_messages and total >= opts.max_messages:
                    stop = "max_messages"
                if stop is not None:
                    self.state.check(message.id, PRESENT, stop)
                    continue
            self.state.db.execute(  # a resumed batch replaces what it saved before
                "INSERT OR REPLACE INTO messages (id, data) VALUES (?, ?)",
                (message.id, json.dumps(_record(message), ensure_ascii=False)),
            )
            saved.append(message)
            total += not known
            if self.chat.kind != "channel":
                self._account(message.sender)
        return saved, stop

    def _account(self, peer: Peer | None) -> None:
        """Authors of group messages and comments: ``account`` entities (catalog 1.6)."""
        if peer is None or (peer.kind != "user" and peer.id == self.chat.id):
            return
        self.state.db.execute(
            "INSERT OR REPLACE INTO accounts (key, data) VALUES (?, ?)",
            (f"{peer.kind}/{peer.id}", json.dumps(asdict(peer), ensure_ascii=False)),
        )

    async def _comments(self, package: PackageWriter, posts: list[int]) -> None:
        for post in posts:
            known = self.state.db.execute(
                "SELECT state FROM threads WHERE post = ?", (post,)
            ).fetchone()
            if known is not None:
                continue
            try:
                await self._thread(package, post)
                state = "saved"
                self.lost["threads"].clear()
            except (ChatPrivate, ChatNotFound, ServerFailure, TelegramError) as exc:
                self._skip(_thread_name(post), f"failed:{exc}")
                state = "failed"
                if isinstance(exc, ServerFailure):
                    self._lose("threads", post, exc)
            self.state.db.execute(
                "INSERT OR REPLACE INTO threads (post, state) VALUES (?, ?)", (post, state)
            )

    async def _thread(self, package: PackageWriter, post: int) -> None:
        cursor = 0
        while True:
            batch = await self.page(
                functools.partial(
                    self.client.iter_replies, self.chat, post, max_id=cursor, limit=BATCH
                )
            )
            batch = [c for c in batch if not cursor or c.id < cursor]
            if not batch:
                return
            for comment in batch:
                self.state.db.execute(
                    "INSERT OR REPLACE INTO comments (post, id, data) VALUES (?, ?, ?)",
                    (post, comment.id, json.dumps(_record(comment), ensure_ascii=False)),
                )
                self._account(comment.sender)
            await self._media_of(package, batch, "comment")
            cursor = min(c.id for c in batch)
            if len(batch) < BATCH:
                return
            if self.opts.batch_delay:
                await _sleep(self.opts.batch_delay)

    # --- what an interrupted run left --------------------------------------------------------

    async def _left(self, package: PackageWriter) -> None:
        """Media and comments of the saved messages that the history did not show again: they
        were deleted, or newer ones took their place under ``max_messages`` (FR-JOB-06)."""
        await self._files_left(package, "message")
        if self.opts.comments:
            await self._comments(package, self.state.without_comments())
            await self._files_left(package, "comment")

    async def _files_left(self, package: PackageWriter, scope: str) -> None:
        """Files need the message as the client gives it, so Telegram is asked by number."""
        left = self.state.without_file(scope)
        for at in range(0, len(left), BATCH):
            records = left[at : at + BATCH]
            found: dict[tuple[int, int], RawMessage] = {}
            reason = "the message or its file was deleted"
            try:
                chat = self.chat
                if scope == "comment":  # a comment is a message of the discussion group
                    group = ChatRef("internal", str(records[0]["chat_id"]))
                    chat = await self.call(functools.partial(self.client.resolve, group))
                if self.opts.batch_delay:
                    await _sleep(self.opts.batch_delay)
                numbers = [record["id"] for record in records]
                answer = await self.call(functools.partial(self.client.get_messages, chat, numbers))
                found = {
                    (m.chat_id, m.id): m
                    for m in answer
                    if m is not None and m.media is not None and m.media.downloadable
                }
            except (ChatPrivate, ChatNotFound, TelegramError) as exc:
                reason = str(exc)
            for record in records:
                message = found.get((record["chat_id"], record["id"]))
                if message is not None:
                    self.state.replace(scope, message)
                    continue
                key = _media_key(scope, record["chat_id"], record["id"])
                info = MediaInfo(**record["media"])
                if not self._unwanted(key, info):
                    self._fail(key, info, reason)
            await self._media_of(package, list(found.values()), scope)

    # --- what only the captures before have --------------------------------------------------

    async def _absent(self) -> None:
        """Ask Telegram about the messages and comments that captures before had and this one
        does not have. The capture is whole without the answers: when there are none, the next
        one asks again."""
        whole = False
        try:
            known = await asyncio.to_thread(known_messages, self.ctx.previous, self.chat.prefix)
            whole = await self._ask(known)
        except (NoAnswer, HistoryUnavailable) as exc:
            self.ctx.events.warning(
                f"it is not known whether the missing messages are deleted: {exc}"
            )
        self.state.put("asked", whole)

    async def _ask(self, known: Known) -> bool:
        """Whether every message and comment that was known is saved or has an answer."""
        query = "SELECT id FROM messages UNION SELECT id FROM checked WHERE post = 0"
        here = {row[0] for row in self.state.db.execute(query)}
        query = "SELECT post, id FROM comments UNION SELECT post, id FROM checked WHERE post > 0"
        here_too = {(row[0], row[1]) for row in self.state.db.execute(query)}
        messages = [one for one in known.messages if one not in here]
        comments = [one for one in known.comments if one not in here_too]
        if not (messages or comments):
            return not known.elsewhere
        if self.chat.kind not in ("channel", "supergroup"):
            return False  # the numbers there are those of the account, not of the chat
        chat_doc = self.state.get("chat")
        group = chat_doc["linked_chat_id"]
        another, regrouped = await asyncio.to_thread(
            other_chat, self.ctx.captures_dir, self.chat, group
        )
        if another:
            raise NoAnswer(f"{self.chat.prefix} was another chat in an earlier capture")
        # only what this run looked at: older messages than those are left to a limit or a floor
        end = self.state.get("read_to_end")
        after = int(self.state.get("floor" if end else "cursor") or 0)
        top = int(self.state.get("top") or 0) if self.opts.date_to else math.inf
        asked = [one for one in messages if max(after, _hidden(chat_doc["full"])) < one < top]
        if asked:
            await self._ask_messages(sorted(asked, reverse=True))
        whole = not known.elsewhere and len(asked) == len(messages)
        if not comments:
            return whole
        if group is None or regrouped or not self.opts.comments:
            return False
        wanted = {comment: post for post, comment in comments if after < post < top}
        return await self._ask_comments(group, wanted) and whole and len(wanted) == len(comments)

    async def _ask_messages(self, numbers: list[int]) -> None:
        self.ctx.events.emit(
            "log",
            level="info",
            message=f"asking Telegram about {len(numbers)} messages that the captures before had "
            "and this one does not have",
        )
        newest = self.state.db.execute(
            "SELECT id FROM messages ORDER BY id DESC LIMIT ?", (WITNESSES,)
        ).fetchall()
        done = 0
        async for gone, there in ask_by_number(
            functools.partial(self._by_number, self.chat), numbers, [row[0] for row in newest]
        ):
            for number in gone:
                self.state.check(number, GONE, NO_MESSAGE)
            for message in there:
                self.state.check(message.id, PRESENT, NOT_LISTED)
            done += len(gone) + len(there)
            self.ctx.events.progress("check", done=done, total=len(numbers))

    async def _ask_comments(self, group: int, posts: dict[int, int]) -> bool:
        """Ask the discussion group about comments, given with their posts."""
        if not posts:
            return True
        chat = await self._question(lambda: self.client.resolve(ChatRef("internal", str(group))))
        details = await self._question(lambda: self.client.full_info(chat))
        numbers = sorted((one for one in posts if one > _hidden(details.raw)), reverse=True)
        witnesses = [details.newest_id] if details.newest_id else []
        async for gone, there in ask_by_number(
            functools.partial(self._by_number, chat), numbers, witnesses
        ):
            for number in gone:
                self.state.check(number, GONE, NO_MESSAGE, posts[number])
            for message in there:
                self.state.check(message.id, PRESENT, "not_in_the_thread", posts[message.id])
        return len(numbers) == len(posts)

    async def _by_number(self, chat: ChatInfo, numbers: list[int]) -> list[RawMessage | None]:
        if self.opts.batch_delay:
            await _sleep(self.opts.batch_delay)
        return await self._question(lambda: self.client.get_messages(chat, numbers))

    async def _question(self, request: Callable[[], Awaitable[T]]) -> T:
        try:
            return await self.call(request, optional=True)
        except StorageUnavailable:
            raise
        except MaruvanError as exc:  # the connection, a chat that is closed, a long FloodWait
            raise NoAnswer(str(exc)) from None

    def _checked(self, capture: CaptureReader) -> Iterable[dict[str, Any]]:
        """What Telegram told of and the capture does not have. The messages are read at once,
        the state is closed when the runner writes them."""
        prefix = self.chat.prefix
        lines = [
            message_line(prefix, number, state, reason, post=post or None)
            for post, number, state, reason in self.state.checked()
        ]
        return itertools.chain(lines, unsaved_media(capture, prefix))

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
        key = _media_key(scope, message.chat_id, message.id)
        known = self.state.media(key)
        if known is not None and known["state"] in ("saved", "skipped"):
            return
        if self._unwanted(key, info):
            return
        limit = int(self.opts.max_media_bytes)
        folder = f"media/comments/{message.id}" if scope == "comment" else f"media/{message.id}"
        relpath = f"{folder}/1-{info.type}{_suffix(info.type, info.name, info.mime)}"
        part = package.tmp / "media" / (re.sub(r"[^0-9A-Za-z_-]", "-", key) + ".part")
        try:
            with package.writes.to(part):  # the client maps the errors of the network
                part.parent.mkdir(parents=True, exist_ok=True)
                size = await self.call(
                    lambda: self.client.download_media(message, part, resume=True, max_bytes=limit)
                )
        except MediaTooLarge:
            part.unlink(missing_ok=True)
            self._too_large(key, info)
            return
        except (MediaUnavailable, ChatPrivate, ServerFailure, TelegramError) as exc:
            self._fail(key, info, str(exc))
            if isinstance(exc, ServerFailure):
                self._lose("media", key, exc)
            return
        self.lost["media"].clear()
        target = package.move_file(relpath, part)
        mime = info.mime or mimetypes.guess_type(target.name)[0]
        self.state.put_media(
            key,
            {
                **_media_row(info),
                "state": "saved",
                "path": f"data/{relpath}",
                "size": size,
                "sha256": sha256_file(target),
                "mime": mime,
            },
        )
        self.bytes += size

    def _unwanted(self, key: str, info: MediaInfo) -> bool:
        """Whether an option leaves a file out."""
        if info.type not in self.opts.media_types:
            row = {**_media_row(info), "state": "skipped", "reason": "media_types"}
            self.state.put_media(key, row)
            return True
        if info.size is not None and info.size > int(self.opts.max_media_bytes):
            self._too_large(key, info)
            return True
        return False

    def _too_large(self, key: str, info: MediaInfo) -> None:
        self._skip(key, "max_media_bytes")
        row = {**_media_row(info), "state": "skipped", "reason": "max_media_bytes"}
        self.state.put_media(key, row)

    def _fail(self, key: str, info: MediaInfo, reason: str) -> None:
        self._skip(key, f"failed:{reason}")
        self.state.put_media(key, {**_media_row(info), "state": "failed", "reason": reason})

    def _lose(self, table: str, key: str | int, exc: ServerFailure) -> None:
        """A file or a thread for which Telegram has an error of its own is left out, because one
        that always does would stop every run. ``MAX_LOST`` of them in a row are a matter of
        Telegram: they are put back, and the run ends (FR-JOB-07)."""
        lost = self.lost[table]
        lost.append(key)
        if len(lost) >= MAX_LOST:
            self.state.put_back(table, lost)
            raise ConnectionLost(str(exc)) from exc  # no more about one file or one thread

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
        self._write_messages(package, media)
        if self.opts.comments:
            self._write_comments(package, media)
        self._write_accounts(package)
        self._write_skipped(package)

        ids = [int(row[0]) for row in self.state.db.execute("SELECT id FROM messages ORDER BY id")]
        floor = int(self.state.get("floor") or 0)
        stopped_by = self.state.get("stopped_by")
        failed = [row for row in media.values() if row["state"] == "failed"]
        skipped = [row for row in media.values() if row["state"] == "skipped"]
        threads = dict(self.state.db.execute("SELECT post, state FROM threads").fetchall())
        failed_threads = [post for post, state in threads.items() if state == "failed"]
        not_listed = sum(reason == NOT_LISTED for *_, reason in self.state.checked())
        coverage: dict[str, Any] = {
            "complete": not (stopped_by or failed or failed_threads or not_listed),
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
        kinds = ["message", "comment"] if self.opts.comments else ["message"]
        coverage["checked"] = [] if self.state.get("asked") else [area(self.chat.prefix, *kinds)]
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
        if not_listed:
            notes.append(f"{not_listed} messages that Telegram has are not in its history")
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
            "errors": len(failed) + len(failed_threads) + not_listed,
            "telegram_requests": self.calls,
            "flood_waits": self.flood_waits,
            "flood_wait_seconds": round(self.waited),
        }
        self.session.update_info(dc=info.dc)
        capture = CaptureReader.running(self.ctx, self.chat.url or "")
        return RunOutput(
            # read by the runner from the raw files above, after `run` has returned
            entities=MtprotoNormalizer().normalize(capture),
            checked=self._checked(capture),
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

    def _write_messages(self, package: PackageWriter, media: dict[str, dict[str, Any]]) -> None:
        relpath = f"{RAW_DIR}/messages.jsonl"
        with package.path(relpath).open("w", encoding="utf-8") as fh:
            rows = self.state.db.execute("SELECT id, data FROM messages ORDER BY id")
            for message_id, data in rows:
                record = json.loads(data)
                key = _media_key("message", record["chat_id"], message_id)
                record["files"] = self._files(media, key)
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        package.register(relpath, "raw", "application/jsonl")

    def _write_comments(self, package: PackageWriter, media: dict[str, dict[str, Any]]) -> None:
        relpath = f"{RAW_DIR}/comments.jsonl"
        with package.path(relpath).open("w", encoding="utf-8") as fh:
            rows = self.state.db.execute("SELECT post, id, data FROM comments ORDER BY post, id")
            for post, comment_id, data in rows:
                record = {"post_id": post, **json.loads(data)}
                key = _media_key("comment", record["chat_id"], comment_id)
                record["files"] = self._files(media, key)
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        package.register(relpath, "raw", "application/jsonl")

    def _write_accounts(self, package: PackageWriter) -> None:
        rows = list(self.state.db.execute("SELECT data FROM accounts ORDER BY key"))
        if not rows:
            return
        relpath = f"{RAW_DIR}/accounts.jsonl"
        with package.path(relpath).open("w", encoding="utf-8") as fh:
            fh.writelines(data + "\n" for (data,) in rows)
        package.register(relpath, "raw", "application/jsonl")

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


def _hidden(full: dict[str, Any]) -> int:
    """The newest message that the chat hides from the account: the history of a supergroup may
    begin where the account joined. Telegram says of those before that there is none."""
    return int(full.get("available_min_id") or 0)


def _suffix(kind: str, name: str | None, mime: str | None) -> str:
    suffix = Path(name or "").suffix.lower()
    if re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
        return suffix
    if kind in ("photo", "voice", "round", "sticker"):
        return DEFAULT_SUFFIX[kind]
    guessed = mimetypes.guess_extension(mime or "") if mime else None
    return guessed or DEFAULT_SUFFIX.get(kind, "")


__all__ = ["TelegramChannelMtproto", "TelegramMtprotoOptions"]
