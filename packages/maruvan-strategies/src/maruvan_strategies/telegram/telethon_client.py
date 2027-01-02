"""The Telethon adapter of :class:`TelegramClientPort` (ADR-0003).

This is the only module that imports Telethon (MIT, v1 from PyPI, the optional
``telegram`` extra). It turns Telethon objects into the plain data of ``client.py`` and
Telethon errors into the port's errors. FloodWaits are never slept away here
(``flood_sleep_threshold=0``): they surface as :class:`RateLimited` and the strategy waits,
reporting the time to the user. Telethon asks again by itself after an error 5xx and connects
again when the connection breaks off; what comes out of here is final (FR-JOB-07).
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import functools
import logging
import platform
import re
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterator
from contextlib import aclosing, contextmanager
from pathlib import Path
from typing import Any

from maruvan_core import __version__, bandwidth
from maruvan_core.credentials import TelegramSession
from maruvan_core.errors import ConnectionLost, Unreachable

from .client import (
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
    MediaUnavailable,
    Peer,
    RateLimited,
    RawMessage,
    ServerFailure,
    SessionInvalid,
    TelegramError,
    TextEntity,
    UserPrompt,
    telethon_version,
)

SESSION_FILE = "telethon.session"
CHUNK = 512 * 1024
"""Request size of downloads; a resumed download starts at a multiple of it."""
LOGIN_ATTEMPTS = 3
HUNG_UP = (TimeoutError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)
"""The ``OSError`` classes of a server that was there and stopped answering."""
_ENTITY_TYPES = {
    "MessageEntityBold": "bold",
    "MessageEntityItalic": "italic",
    "MessageEntityUnderline": "underline",
    "MessageEntityStrike": "strike",
    "MessageEntitySpoiler": "spoiler",
    "MessageEntityCode": "code",
    "MessageEntityPre": "pre",
    "MessageEntityBlockquote": "blockquote",
    "MessageEntityUrl": "url",
    "MessageEntityTextUrl": "text_url",
    "MessageEntityEmail": "email",
    "MessageEntityMention": "mention",
    "MessageEntityMentionName": "mention_name",
    "InputMessageEntityMentionName": "mention_name",
    "MessageEntityHashtag": "hashtag",
    "MessageEntityCashtag": "cashtag",
    "MessageEntityBotCommand": "bot_command",
    "MessageEntityPhone": "phone",
    "MessageEntityBankCard": "bank_card",
    "MessageEntityCustomEmoji": "custom_emoji",
}

log = logging.getLogger("maruvan.telegram")


def jsonable(value: Any) -> Any:
    """A Telethon ``to_dict()`` tree as JSON without loss: bytes keep their type."""
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [jsonable(v) for v in value]
    if isinstance(value, bytes):
        return {"_": "bytes", "base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if value is None or isinstance(value, bool | int | float | str):
        return value
    to_dict = getattr(value, "to_dict", None)
    return jsonable(to_dict()) if callable(to_dict) else repr(value)


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _utc(value: Any) -> dt.datetime | None:
    if not isinstance(value, dt.datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.UTC)


class StaleReference(TelegramError):
    """The reference to a file has expired: the message is to be asked for again. Only downloads
    meet it, and it never leaves them."""


@contextmanager
def _mapped(what: str = "Telegram") -> Iterator[None]:
    """Telethon errors as errors of the port."""
    from telethon import errors

    try:
        yield
    except errors.FloodError as exc:
        raise RateLimited(float(getattr(exc, "seconds", None) or 60)) from None
    except errors.SessionPasswordNeededError:
        raise
    except (
        errors.UnauthorizedError,
        errors.AuthKeyDuplicatedError,
        errors.AuthKeyNotFound,
    ) as exc:
        raise SessionInvalid(
            f"the Telegram session is no longer valid ({type(exc).__name__}): "
            "log in again with `maruvan auth login telegram`"
        ) from None
    except errors.InviteRequestSentError:
        raise ChatPrivate(
            "a request to join was sent: an admin of the chat has to approve it first"
        ) from None
    except (
        errors.UsernameNotOccupiedError,
        errors.UsernameInvalidError,
        errors.InviteHashExpiredError,
        errors.InviteHashInvalidError,
        errors.ChannelInvalidError,
        errors.PeerIdInvalidError,
        errors.ChatIdInvalidError,
    ) as exc:
        raise ChatNotFound(f"{what}: not found ({type(exc).__name__})") from None
    except errors.ForbiddenError as exc:
        raise ChatPrivate(f"{what}: the account cannot read it ({type(exc).__name__})") from None
    except errors.ChannelPrivateError as exc:
        raise ChatPrivate(f"{what}: the account cannot read it ({type(exc).__name__})") from None
    except (
        errors.FileReferenceExpiredError,
        errors.FileReferenceInvalidError,
        errors.FileReferenceEmptyError,
        errors.FilerefUpgradeNeededError,
    ) as exc:
        raise StaleReference(f"{what}: {type(exc).__name__}") from None
    except errors.RPCError as exc:
        text = f"{what}: Telegram error {exc.code} {exc.message}"
        if str(exc.message).startswith("FILE_REFERENCE_"):  # one that Telethon has no class for
            raise StaleReference(text) from None
        own = abs(exc.code or 0) >= 500  # some come as -500 and -503
        raise (ServerFailure(text) if own else TelegramError(text)) from None
    except (OSError, EOFError, errors.InvalidBufferError) as exc:
        raise connect_failure(exc) from None


def connect_failure(exc: BaseException) -> ConnectionLost | Unreachable:
    """The error of a connection that Telethon gave up (FR-JOB-07). It says ``ConnectionError``
    when it could not connect again."""
    reason = str(exc) or type(exc).__name__
    if isinstance(exc, OSError) and not isinstance(exc, HUNG_UP):
        return Unreachable(f"cannot reach Telegram: {reason}")
    return ConnectionLost(f"the connection to Telegram broke off: {reason}")


async def _until_lost(
    call: Callable[..., Awaitable[Any]], sender: Any, *args: Any, **options: Any
) -> Any:
    """A request of Telethon that ends together with its connection. When Telethon gives up to
    connect again, it answers the requests that it had sent with the error, but those that it got
    in the meantime with nothing: they would wait for ever."""
    lost = sender.disconnected
    request = asyncio.ensure_future(call(sender, *args, **options))
    try:
        await asyncio.wait({request, lost}, return_when=asyncio.FIRST_COMPLETED)
        if not request.done() and (error := lost.exception()) is not None:
            raise error
        # without an error Telethon itself closed the connection, to go to another data center
        return await request
    finally:
        request.cancel()
        lost.cancel()


def _peer_id(peer: Any) -> int | None:
    for attr in ("channel_id", "chat_id", "user_id"):
        value = getattr(peer, attr, None)
        if isinstance(value, int):
            return value
    return None


def _peer(entity: Any) -> Peer | None:
    from telethon import types

    if isinstance(entity, types.User):
        name = " ".join(p for p in (entity.first_name, entity.last_name) if p) or None
        return Peer(entity.id, "user", name, entity.username, bool(entity.bot))
    if isinstance(entity, types.Channel):
        return Peer(entity.id, "channel", entity.title, entity.username)
    if isinstance(entity, types.Chat | types.ChatForbidden | types.ChannelForbidden):
        return Peer(entity.id, "group", getattr(entity, "title", None))
    return None


def chat_info(entity: Any) -> ChatInfo:
    from telethon import types

    raw = jsonable(entity.to_dict())
    if isinstance(entity, types.Channel):
        group = bool(entity.megagroup or entity.gigagroup)
        return ChatInfo(
            entity.id,
            "supergroup" if group else "channel",
            entity.title,
            entity.username,
            raw,
            entity,
        )
    if isinstance(entity, types.Chat):
        return ChatInfo(entity.id, "group", entity.title, None, raw, entity)
    if isinstance(entity, types.User):
        peer = _peer(entity)
        name = peer.name if peer else None
        return ChatInfo(entity.id, "user", name, entity.username, raw, entity)
    if isinstance(entity, types.ChannelForbidden | types.ChatForbidden):
        raise ChatPrivate(f"{entity.title}: the account was removed or banned from this chat")
    raise ChatNotFound(f"not a chat: {type(entity).__name__}")


def _media(message: Any) -> MediaInfo | None:
    from telethon import types

    media = message.media
    if media is None:
        return None
    file = message.file
    common: dict[str, Any] = {}
    if file is not None:
        common = {
            "size": file.size,
            "mime": file.mime_type,
            "name": file.name,
            "duration": file.duration,
            "width": file.width,
            "height": file.height,
        }
    if message.photo is not None:
        return MediaInfo("photo", True, **{**common, "mime": common.get("mime") or "image/jpeg"})
    if message.document is not None:
        for kind, present in (
            ("sticker", message.sticker),
            ("round", message.video_note),
            ("animation", message.gif),
            ("voice", message.voice),
            ("video", message.video),
            ("audio", message.audio),
        ):
            if present is not None:
                return MediaInfo(kind, True, **common)
        return MediaInfo("document", True, **common)
    if isinstance(media, types.MessageMediaWebPage):
        page = media.webpage
        details = {
            key: getattr(page, key, None)
            for key in ("url", "display_url", "site_name", "title", "description")
        }
        return MediaInfo("webpage", False, details={k: v for k, v in details.items() if v})
    if isinstance(media, types.MessageMediaPoll):
        poll, results = media.poll, media.results
        counts = {
            bytes(r.option).hex(): r.voters for r in (getattr(results, "results", None) or [])
        }

        def text(value: Any) -> str:
            return str(getattr(value, "text", value) or "")

        return MediaInfo(
            "poll",
            False,
            details={
                "question": text(poll.question),
                "options": [
                    {"text": text(a.text), "voters": counts.get(bytes(a.option).hex())}
                    for a in poll.answers
                ],
                "total_voters": getattr(results, "total_voters", None),
                "closed": bool(poll.closed),
                "quiz": bool(poll.quiz),
            },
        )
    places = types.MessageMediaGeo | types.MessageMediaVenue | types.MessageMediaGeoLive
    if isinstance(media, places):
        geo = media.geo
        details = {"lat": getattr(geo, "lat", None), "long": getattr(geo, "long", None)}
        if isinstance(media, types.MessageMediaVenue):
            details.update(title=media.title, address=media.address)
        return MediaInfo("geo", False, details=details)
    if isinstance(media, types.MessageMediaContact):
        return MediaInfo("contact", False)  # the phone stays in the raw layer only
    if isinstance(media, types.MessageMediaUnsupported):
        return MediaInfo("unsupported", False)
    return MediaInfo("other", False, details={"kind": _snake(type(media).__name__)})


def _reactions(message: Any) -> dict[str, int]:
    from telethon import types

    found: dict[str, int] = {}
    for result in getattr(message.reactions, "results", None) or []:
        reaction = result.reaction
        if isinstance(reaction, types.ReactionEmoji):
            key = reaction.emoticon
        elif isinstance(reaction, types.ReactionCustomEmoji):
            key = f"custom:{reaction.document_id}"
        else:
            key = _snake(type(reaction).__name__).removeprefix("reaction_")
        found[key] = found.get(key, 0) + int(result.count)
    return found


def _forward(message: Any) -> dict[str, Any] | None:
    header = message.fwd_from
    if header is None:
        return None
    source = None
    forward = message.forward
    for attr in ("chat", "sender"):
        try:
            source = _peer(getattr(forward, attr, None)) if forward is not None else None
        except Exception:  # the entity may be unknown: the header still has the IDs
            source = None
        if source is not None:
            break
    origin = header.from_id
    date = _utc(header.date)
    return {
        "date": date.isoformat() if date else None,
        "from_id": _peer_id(origin),
        "from_type": _snake(type(origin).__name__).removeprefix("peer_") if origin else None,
        "from_name": header.from_name or (source.name if source else None),
        "from_username": source.username if source else None,
        "channel_post": header.channel_post,
        "post_author": header.post_author,
    }


def raw_message(message: Any) -> RawMessage:
    """A Telethon ``Message`` (or ``MessageService``) as a :class:`RawMessage`."""
    from telethon import types

    entities = [
        TextEntity(
            _ENTITY_TYPES.get(type(e).__name__, _snake(type(e).__name__)),
            int(e.offset),
            int(e.length),
            url=getattr(e, "url", None),
            language=getattr(e, "language", None),
        )
        for e in (getattr(message, "entities", None) or [])
    ]
    replies = getattr(message, "replies", None)
    reply = getattr(message, "reply_to", None)
    action = getattr(message, "action", None)
    sender = None
    try:
        sender = _peer(message.sender)
    except Exception:
        sender = None
    return RawMessage(
        id=int(message.id),
        chat_id=_peer_id(message.peer_id) or 0,
        date=_utc(message.date),
        raw=jsonable(message.to_dict()),
        text=getattr(message, "message", None) or "",
        entities=entities,
        edit_date=_utc(getattr(message, "edit_date", None)),
        service=_snake(type(action).__name__).removeprefix("message_action_") if action else None,
        views=getattr(message, "views", None),
        forwards=getattr(message, "forwards", None),
        replies=getattr(replies, "replies", None),
        comments=bool(getattr(replies, "comments", False)),
        reactions=_reactions(message) if getattr(message, "reactions", None) else {},
        post_author=getattr(message, "post_author", None),
        grouped_id=getattr(message, "grouped_id", None),
        reply_to_id=getattr(reply, "reply_to_msg_id", None)
        if isinstance(reply, types.MessageReplyHeader)
        else None,
        reply_to_top_id=getattr(reply, "reply_to_top_id", None),
        forward=_forward(message) if isinstance(message, types.Message) else None,
        sender=sender,
        media=_media(message) if isinstance(message, types.Message) else None,
        pinned=bool(getattr(message, "pinned", False)),
        noforwards=bool(getattr(message, "noforwards", False)),
        handle=message,
    )


class TelethonClient:
    """:class:`TelegramClientPort` on Telethon v1."""

    def __init__(self, session: TelegramSession) -> None:
        from telethon import TelegramClient

        self.session = session
        api_id, api_hash = session.api()
        self._client: Any = TelegramClient(
            str(session.client_file(SESSION_FILE)),
            api_id,
            api_hash,
            flood_sleep_threshold=0,  # every FloodWait goes to the strategy (RateLimited)
            receive_updates=False,
            request_retries=3,
            connection_retries=3,
            raise_last_call_error=True,  # else an error 5xx comes as a ValueError
            device_model="Maruvan",
            system_version=platform.system() or "unknown",
            app_version=f"Maruvan {__version__}",
            base_logger=log,
        )
        self._client._call = functools.partial(_until_lost, self._client._call)

    @property
    def info(self) -> ClientInfo:
        from telethon.tl.alltlobjects import LAYER

        dc = getattr(self._client.session, "dc_id", None)
        return ClientInfo("telethon", telethon_version(), int(LAYER), int(dc) if dc else None)

    async def connect(self) -> None:
        from telethon import functions

        try:
            with _mapped():
                await self._client.connect()
                # not is_user_authorized(), which takes any error of Telegram for a "no"
                await self._client(functions.updates.GetStateRequest())
        except SessionInvalid:
            raise SessionInvalid(
                f"{self.session.ref} is not logged in: log in with "
                f"`maruvan auth login telegram --label {self.session.name}`"
            ) from None

    async def disconnect(self) -> None:
        try:
            await self._client.disconnect()
        finally:
            self.session.protect()

    async def login(self, phone: str, ask: UserPrompt) -> None:
        from telethon import errors

        with _mapped("login"):
            await self._client.connect()
        try:
            with _mapped("login"):
                sent = await self._client.send_code_request(phone)
        except TelegramError as exc:
            raise LoginFailed(f"Telegram refused to send a code: {exc}") from None
        for attempt in range(LOGIN_ATTEMPTS):
            code = await ask("code")
            try:
                with _mapped("login"):
                    await self._client.sign_in(
                        phone=phone, code=code, phone_code_hash=sent.phone_code_hash
                    )
                return
            except errors.SessionPasswordNeededError:
                break
            except TelegramError as exc:
                if "PHONE_CODE_INVALID" not in str(exc) or attempt == LOGIN_ATTEMPTS - 1:
                    raise LoginFailed(f"the login code was not accepted: {exc}") from None
        for attempt in range(LOGIN_ATTEMPTS):
            password = await ask("password")
            try:
                with _mapped("login"):
                    await self._client.sign_in(password=password)
                return
            except TelegramError as exc:
                if "PASSWORD_HASH_INVALID" not in str(exc) or attempt == LOGIN_ATTEMPTS - 1:
                    raise LoginFailed(f"the 2FA password was not accepted: {exc}") from None

    async def logout(self) -> None:
        with _mapped("logout"):
            if not self._client.is_connected():
                await self._client.connect()
            await self._client.log_out()

    async def resolve(self, ref: ChatRef) -> ChatInfo:
        from telethon import types

        if ref.kind == "invite":
            raise ValueError("invite links go through check_invite")
        if ref.kind == "username":
            with _mapped(str(ref)):
                return chat_info(await self._client.get_entity(ref.value))
        wanted = int(ref.value)
        try:
            with _mapped(str(ref)):
                return chat_info(await self._client.get_entity(types.PeerChannel(wanted)))
        except ValueError:
            pass  # the session has not seen the chat yet: look through the dialogs once
        with _mapped(str(ref)):
            async for dialog in self._client.iter_dialogs():
                if getattr(dialog.entity, "id", None) == wanted:
                    return chat_info(dialog.entity)
        raise ChatPrivate(
            f"{ref}: the account is not a member of this chat; join it in the Telegram app "
            "or use its invite link"
        )

    async def check_invite(self, invite: str) -> InviteInfo:
        from telethon import functions, types

        with _mapped("invite link"):
            found = await self._client(functions.messages.CheckChatInviteRequest(invite))
        if isinstance(found, types.ChatInviteAlready):
            chat = chat_info(found.chat)
            return InviteInfo(True, chat.title, None, chat.kind, chat)
        kind = "channel" if getattr(found, "broadcast", False) else "group"
        return InviteInfo(
            False,
            getattr(found, "title", None),
            getattr(found, "participants_count", None),
            kind,
        )

    async def join_by_invite(self, invite: str) -> ChatInfo:
        from telethon import functions

        try:
            with _mapped("invite link"):
                updates = await self._client(functions.messages.ImportChatInviteRequest(invite))
        except TelegramError as exc:
            if "USER_ALREADY_PARTICIPANT" not in str(exc):
                raise
            info = await self.check_invite(invite)
            if info.chat is None:
                raise
            return info.chat
        chats = getattr(updates, "chats", None) or []
        if not chats:
            raise TelegramError("Telegram did not return the chat after joining")
        return chat_info(chats[0])

    async def full_info(self, chat: ChatInfo) -> ChatDetails:
        from telethon import functions

        with _mapped(chat.title or str(chat.id)):
            if chat.kind in ("channel", "supergroup"):
                result = await self._client(functions.channels.GetFullChannelRequest(chat.handle))
            elif chat.kind == "group":
                result = await self._client(functions.messages.GetFullChatRequest(chat.id))
            else:
                result = await self._client(functions.users.GetFullUserRequest(chat.handle))
            newest = await self._client.get_messages(chat.handle, limit=1)
        full = getattr(result, "full_chat", None) or getattr(result, "full_user", None)
        participants = getattr(full, "participants_count", None)
        if participants is None:
            members = getattr(getattr(full, "participants", None), "participants", None)
            participants = len(members) if members is not None else None
        return ChatDetails(
            about=getattr(full, "about", None) or None,
            participants=participants,
            linked_chat_id=getattr(full, "linked_chat_id", None),
            pinned_id=getattr(full, "pinned_msg_id", None),
            total_messages=getattr(newest, "total", None),
            newest_id=int(newest[0].id) if newest else None,
            has_photo=bool(
                getattr(full, "chat_photo", None) or getattr(full, "profile_photo", None)
            ),
            raw=jsonable(full.to_dict()) if full is not None else {},
        )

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
        with _mapped(chat.title or str(chat.id)):
            async for message in self._client.iter_messages(
                chat.handle,
                limit=limit,
                min_id=min_id,
                max_id=max_id,
                offset_date=offset_date,
                reverse=reverse,
            ):
                yield raw_message(message)

    async def get_messages(self, chat: ChatInfo, ids: list[int]) -> list[RawMessage | None]:
        with _mapped(chat.title or str(chat.id)):
            found = await self._client.get_messages(chat.handle, ids=ids)
        return [raw_message(m) if m is not None and not _is_empty(m) else None for m in found or []]

    async def iter_replies(
        self, chat: ChatInfo, post_id: int, *, max_id: int = 0, limit: int | None = None
    ) -> AsyncIterator[RawMessage]:
        with _mapped(f"comments of post {post_id}"):
            async for message in self._client.iter_messages(
                chat.handle, reply_to=post_id, max_id=max_id, limit=limit
            ):
                yield raw_message(message)

    async def download_media(
        self, message: RawMessage, dest: Path, *, resume: bool = True, max_bytes: int | None = None
    ) -> int:
        handle, before = message.handle, -1
        while True:
            try:
                return await self._download(handle, dest, resume, max_bytes)
            except StaleReference:
                # a large file may take longer than one reference lasts: every new one has to
                # give a part of the file, else the next would not help either
                there = dest.stat().st_size if dest.exists() else 0
                if there <= before:
                    raise MediaUnavailable("Telegram takes no reference to the file") from None
                handle, before, resume = await self._ask_again(message), there, True

    async def _ask_again(self, message: RawMessage) -> Any:
        """The message with a new reference to the same file."""
        old = message.handle
        with _mapped("download"):
            fresh = await self._client.get_messages(await old.get_input_chat(), ids=message.id)
        if fresh is None or fresh.media is None:
            raise MediaUnavailable("the message or its file was deleted")
        if _file_id(fresh) != _file_id(old):
            # what is saved of the message, and maybe a part of the file, is of the old one
            raise MediaUnavailable("the message was edited and has another file now")
        return fresh

    async def _download(self, handle: Any, dest: Path, resume: bool, max_bytes: int | None) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            if handle.document is None:
                # photos are small and have no resumable form: written in one go
                with _mapped("download"):
                    photo = await self._client.download_media(handle, file=bytes)
                if photo is None:
                    raise MediaUnavailable("Telegram gave no file for this message")
                if max_bytes is not None and len(photo) > max_bytes:
                    raise MediaTooLarge(f"{len(photo)} bytes")
                written = dest.write_bytes(photo)
                await bandwidth.shared().take(written)
                return written
            document = handle.document
            offset = dest.stat().st_size if resume and dest.exists() else 0
            offset -= offset % CHUNK
            written = offset
            with dest.open("r+b" if offset else "wb") as fh:
                fh.truncate(offset)
                fh.seek(offset)
                async with aclosing(self._chunks(document, offset)) as chunks:
                    async for chunk in chunks:
                        fh.write(chunk)
                        written += len(chunk)
                        if max_bytes is not None and written > max_bytes:
                            raise MediaTooLarge(f"more than {max_bytes} bytes")
                        # FR-NET-07: the next part is not asked for before its time
                        await bandwidth.shared().take(len(chunk))
            return written
        except StaleReference:
            raise
        except TelegramError as exc:
            raise MediaUnavailable(str(exc)) from None

    async def _chunks(self, document: Any, offset: int) -> AsyncGenerator[bytes]:
        """The rest of a file. It is written elsewhere: a full disk is no error of Telegram."""
        with _mapped("download"):
            async for chunk in self._client.iter_download(
                document, offset=offset, request_size=CHUNK, file_size=document.size
            ):
                yield chunk

    async def download_chat_photo(self, chat: ChatInfo, dest: Path) -> bool:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with _mapped("chat photo"):
            photo = await self._client.download_profile_photo(
                chat.handle, file=bytes, download_big=True
            )
        if photo is None:
            return False
        await bandwidth.shared().take(dest.write_bytes(photo))
        return True


def _file_id(message: Any) -> int | None:
    file = message.document or message.photo
    return file.id if file is not None else None


def _is_empty(message: Any) -> bool:
    from telethon import types

    return isinstance(message, types.MessageEmpty)


__all__ = ["SESSION_FILE", "TelethonClient", "chat_info", "jsonable", "raw_message"]
