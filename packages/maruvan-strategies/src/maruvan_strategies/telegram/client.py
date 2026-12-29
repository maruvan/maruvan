"""Telegram over MTProto behind one interface, :class:`TelegramClientPort` (ADR-0003).

Strategy code and the CLI talk to the port only. ``telethon_client.py`` is the one module
that imports Telethon; a TDLib adapter could replace it without touching the strategy.
Tests replace :func:`open_client` with a fake client.

Every implementation reports a FloodWait as :class:`RateLimited` with the number of seconds
Telegram asks to wait, and never sleeps by itself: the strategy decides whether to wait and
tells the user how long (catalog 1.6, ADR-0003).

A connection that is given up is a ``ConnectionLost`` or an ``Unreachable`` of the core, for any
request, and never one of the errors of a chat or a file: these are an answer of Telegram, and what
they are about is left out of the capture (FR-JOB-07).
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import parse_qsl, urlsplit

from maruvan_core.credentials import TelegramSession
from maruvan_core.errors import (
    AccessDenied,
    Blocked,
    ConnectionLost,
    MaruvanError,
    Unavailable,
)
from maruvan_core.exitcodes import ExitCode

INSTALL_TELETHON = "pip install 'maruvan[telegram]' (or uv sync in a checkout)"
TELEGRAM_HOSTS = frozenset({"t.me", "www.t.me", "telegram.me", "www.telegram.me", "telegram.dog"})
PUBLIC_ORIGIN = "https://t.me"
_USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_RESERVED = frozenset({"s", "c", "joinchat", "share", "addstickers", "proxy", "socks", "iv"})
_INVITE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

MediaType = Literal["photo", "video", "document", "audio", "voice", "round", "sticker", "animation"]
MEDIA_TYPES: tuple[MediaType, ...] = (
    "photo",
    "video",
    "document",
    "audio",
    "voice",
    "round",
    "sticker",
    "animation",
)
DEFAULT_MEDIA_TYPES: tuple[MediaType, ...] = (
    "photo",
    "video",
    "document",
    "audio",
    "voice",
    "round",
)

UserPrompt = Callable[[Literal["code", "password"]], Awaitable[str]]
"""Asks the user, in their own terminal, for the login code or the 2FA password."""


# --- errors ------------------------------------------------------------------------------


class TelegramMissing(MaruvanError):
    """The MTProto client library is not installed: the user decides to install it."""

    exit_code = ExitCode.NEEDS_ACCESS


class RateLimited(Blocked):
    """FloodWait: Telegram asks to wait ``seconds`` before the next request."""

    def __init__(self, seconds: float, message: str | None = None) -> None:
        self.seconds = max(0.0, float(seconds))
        super().__init__(message or f"Telegram asks to wait {self.seconds:.0f} s (FloodWait)")


class SessionInvalid(AccessDenied):
    """The session is not logged in, was ended or revoked: the user logs in again."""


class LoginFailed(AccessDenied):
    """Wrong phone, code or password, or Telegram refused the login."""


class ChatNotFound(Unavailable):
    """No such channel, group or user, or an expired invite link."""


class ChatPrivate(AccessDenied):
    """The account cannot read the chat: not a member, banned, or the chat is private."""


class MediaUnavailable(MaruvanError):
    """A file cannot be downloaded: deleted, expired or refused by Telegram."""


class MediaTooLarge(MaruvanError):
    """A file grew past the size limit while it was downloaded."""


class TelegramError(MaruvanError):
    """Another error of Telegram: a request that it refuses."""


class ServerFailure(ConnectionLost):
    """Telegram has an error of its own (5xx), also after the retries: temporary, as a lost
    connection (FR-JOB-07). Unlike that one it may be about a single file."""


# --- references ----------------------------------------------------------------------------


@dataclass(frozen=True)
class ChatRef:
    """What a link points to: a public name, an internal ID (``t.me/c/…``) or an invite."""

    kind: Literal["username", "internal", "invite"]
    value: str
    message_id: int | None = None

    def __str__(self) -> str:
        if self.kind == "username":
            return f"@{self.value}"
        if self.kind == "internal":
            return f"{PUBLIC_ORIGIN}/c/{self.value}"
        return f"{PUBLIC_ORIGIN}/+…"  # an invite hash is a key to the chat: never shown


def chat_ref(value: str) -> ChatRef | None:
    """``@name``, ``t.me/name``, ``t.me/s/name``, ``t.me/name/123``, ``t.me/c/<id>[/<msg>]``,
    ``t.me/+<hash>``, ``t.me/joinchat/<hash>`` or ``tg://resolve?domain=name``."""
    text = value.strip()
    if text.startswith("@"):
        name = text[1:]
        return ChatRef("username", name) if _USERNAME.match(name) else None
    parts = urlsplit(text)
    if parts.scheme == "tg":
        query = dict(parse_qsl(parts.query))
        name = query.get("domain", "")
        return ChatRef("username", name) if _USERNAME.match(name) else None
    if (parts.hostname or "").lower() not in TELEGRAM_HOSTS:
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if not segments:
        return None
    if segments[0].startswith("+") or segments[0] == "joinchat":
        invite = segments[0][1:] if segments[0].startswith("+") else "".join(segments[1:2])
        return ChatRef("invite", invite) if _INVITE.match(invite) else None
    if segments[0] == "c":
        if len(segments) < 2 or not segments[1].isdigit():
            return None
        message = int(segments[2]) if len(segments) > 2 and segments[2].isdigit() else None
        return ChatRef("internal", segments[1], message)
    if segments[0] == "s":
        segments = segments[1:]
    if not segments or segments[0].lower() in _RESERVED or not _USERNAME.match(segments[0]):
        return None
    message = int(segments[1]) if len(segments) > 1 and segments[1].isdigit() else None
    return ChatRef("username", segments[0], message)


# --- data ----------------------------------------------------------------------------------


@dataclass
class TextEntity:
    """Formatting of a message text. ``offset`` and ``length`` count UTF-16 code units."""

    type: str
    """bold, italic, underline, strike, spoiler, code, pre, blockquote, url, text_url, email,
    mention, mention_name, hashtag, cashtag, bot_command, phone, bank_card, custom_emoji."""
    offset: int
    length: int
    url: str | None = None
    language: str | None = None


@dataclass
class Peer:
    """An author or a source: a user, a channel or a group."""

    id: int
    kind: Literal["user", "channel", "group"]
    name: str | None = None
    username: str | None = None
    bot: bool = False


@dataclass
class MediaInfo:
    """What a message carries besides text."""

    type: str
    """One of :data:`MEDIA_TYPES`, or webpage, poll, geo, contact, other, unsupported."""
    downloadable: bool
    size: int | None = None
    mime: str | None = None
    name: str | None = None
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    details: dict[str, Any] = field(default_factory=dict)
    """A link preview, a poll, a place: what to show without a file."""


@dataclass
class RawMessage:
    """A message as the client gave it, and the fields the strategy needs from it."""

    id: int
    chat_id: int
    date: dt.datetime | None
    raw: dict[str, Any]
    """The client object serialized without loss, JSON-safe (``raw/telegram/*.jsonl``)."""
    text: str = ""
    entities: list[TextEntity] = field(default_factory=list)
    edit_date: dt.datetime | None = None
    service: str | None = None
    """The action of a service message, such as ``pin_message`` or ``chat_create``."""
    views: int | None = None
    forwards: int | None = None
    replies: int | None = None
    comments: bool = False
    """The post has a comment thread in the linked discussion group."""
    reactions: dict[str, int] = field(default_factory=dict)
    post_author: str | None = None
    grouped_id: int | None = None
    reply_to_id: int | None = None
    reply_to_top_id: int | None = None
    forward: dict[str, Any] | None = None
    sender: Peer | None = None
    media: MediaInfo | None = None
    pinned: bool = False
    noforwards: bool = False
    handle: Any = field(default=None, repr=False, compare=False)
    """The client's own object, for downloads; never serialized."""


@dataclass
class ChatInfo:
    """A channel, a group or a dialog with a user."""

    id: int
    """The bare ID, as in ``t.me/c/<id>``."""
    kind: Literal["channel", "supergroup", "group", "user"]
    title: str | None
    username: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    handle: Any = field(default=None, repr=False, compare=False)

    @property
    def prefix(self) -> str:
        """The first part of ``native_id`` of the chat's entities."""
        if self.username:
            return self.username
        return f"user/{self.id}" if self.kind == "user" else f"c/{self.id}"

    @property
    def url(self) -> str | None:
        if self.username:
            return f"{PUBLIC_ORIGIN}/{self.username}"
        return None if self.kind == "user" else f"{PUBLIC_ORIGIN}/c/{self.id}"

    def message_url(self, message_id: int, comment: int | None = None) -> str | None:
        base = self.url
        if base is None or self.kind == "group":
            return None  # messages of basic groups and dialogs have no links
        return f"{base}/{message_id}" + (f"?comment={comment}" if comment else "")


@dataclass
class ChatDetails:
    """The full information of a chat."""

    about: str | None = None
    participants: int | None = None
    linked_chat_id: int | None = None
    """The discussion group of a channel (comments), or the channel of a discussion group."""
    pinned_id: int | None = None
    total_messages: int | None = None
    newest_id: int | None = None
    has_photo: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class InviteInfo:
    """What an invite link opens."""

    member: bool
    title: str | None = None
    participants: int | None = None
    kind: str | None = None
    chat: ChatInfo | None = None
    """The chat, when the account is already a member."""


@dataclass
class ClientInfo:
    """Provenance of a capture: the client library, the API layer, the data center."""

    name: str
    version: str | None = None
    layer: int | None = None
    dc: int | None = None


class TelegramClientPort(Protocol):
    """Everything Maruvan does in Telegram (ADR-0003)."""

    @property
    def info(self) -> ClientInfo: ...

    async def connect(self) -> None:
        """Connect with the saved session; :class:`SessionInvalid` if it is not logged in."""
        ...

    async def disconnect(self) -> None: ...

    async def login(self, phone: str, ask: UserPrompt) -> None:
        """Log in: the code and the 2FA password are asked through ``ask``."""
        ...

    async def logout(self) -> None:
        """End the session on Telegram's side."""
        ...

    async def resolve(self, ref: ChatRef) -> ChatInfo:
        """A public name or an internal ID (``t.me/c/<id>``) of a chat the account knows."""
        ...

    async def check_invite(self, invite: str) -> InviteInfo:
        """What an invite link opens; joins nothing."""
        ...

    async def join_by_invite(self, invite: str) -> ChatInfo:
        """Join by an invite link: only after the user's explicit consent."""
        ...

    async def full_info(self, chat: ChatInfo) -> ChatDetails: ...

    def iter_messages(
        self,
        chat: ChatInfo,
        *,
        min_id: int = 0,
        max_id: int = 0,
        offset_date: dt.datetime | None = None,
        limit: int | None = None,
        reverse: bool = False,
    ) -> AsyncIterator[RawMessage]:
        """History, newest first unless ``reverse``; IDs strictly between min_id and max_id."""
        ...

    async def get_messages(self, chat: ChatInfo, ids: list[int]) -> list[RawMessage | None]:
        """Messages by ID; ``None`` means the message was deleted."""
        ...

    def iter_replies(
        self, chat: ChatInfo, post_id: int, *, max_id: int = 0, limit: int | None = None
    ) -> AsyncIterator[RawMessage]:
        """Comments of a channel post in its discussion group, newest first."""
        ...

    async def download_media(
        self, message: RawMessage, dest: Path, *, resume: bool = True, max_bytes: int | None = None
    ) -> int:
        """Write the file of a message to ``dest`` and return its size.

        With ``resume`` a partly written ``dest`` is continued. :class:`MediaTooLarge` when
        the file grows past ``max_bytes``; :class:`MediaUnavailable` when it cannot be had.
        """
        ...

    async def download_chat_photo(self, chat: ChatInfo, dest: Path) -> bool:
        """Write the current photo of the chat to ``dest``; False if it has none."""
        ...


ClientFactory = Callable[[TelegramSession], TelegramClientPort]


def telethon_installed() -> bool:
    return importlib.util.find_spec("telethon") is not None


def telethon_version() -> str | None:
    try:
        return version("telethon")
    except PackageNotFoundError:
        return None


def require_client() -> None:
    if not telethon_installed():
        raise TelegramMissing(
            f"telegram.channel.mtproto needs the Telethon library: {INSTALL_TELETHON}"
        )


def open_client(session: TelegramSession) -> TelegramClientPort:
    """The client of a session. Tests replace this function with a fake client."""
    require_client()
    from .telethon_client import TelethonClient

    return TelethonClient(session)


__all__ = [
    "DEFAULT_MEDIA_TYPES",
    "INSTALL_TELETHON",
    "MEDIA_TYPES",
    "ChatDetails",
    "ChatInfo",
    "ChatNotFound",
    "ChatPrivate",
    "ChatRef",
    "ClientInfo",
    "InviteInfo",
    "LoginFailed",
    "MediaInfo",
    "MediaTooLarge",
    "MediaUnavailable",
    "Peer",
    "RateLimited",
    "RawMessage",
    "ServerFailure",
    "SessionInvalid",
    "TelegramClientPort",
    "TelegramError",
    "TelegramMissing",
    "TextEntity",
    "chat_ref",
    "open_client",
    "telethon_installed",
]
