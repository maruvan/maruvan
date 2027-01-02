"""The Telethon adapter on Telethon objects built offline: no client, no connection.

Only the mapping of objects and errors is tested here, and what becomes of a request when the
connection dies, on a local server that never answers. Talking to Telegram (login, FloodWait,
downloads) needs a real account and is not tested (see the PR notes).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import errno
import io
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bandwidth_fixture import Counted
from maruvan_core.credentials import CredentialStore
from maruvan_core.errors import ConnectionLost, Unreachable

telethon = pytest.importorskip("telethon")

from telethon import errors, functions, types  # noqa: E402

from maruvan_strategies.telegram import client as port  # noqa: E402
from maruvan_strategies.telegram import telethon_client as adapter  # noqa: E402

WHEN = dt.datetime(2026, 3, 1, 10, 0, tzinfo=dt.UTC)


def test_message_with_entities_and_replies() -> None:
    message = types.Message(
        id=7,
        peer_id=types.PeerChannel(1001),
        date=WHEN,
        message="Bold link",
        entities=[
            types.MessageEntityBold(0, 4),
            types.MessageEntityTextUrl(5, 4, url="https://example.org/"),
            types.MessageEntityCustomEmoji(0, 1, document_id=5),
        ],
        views=120,
        forwards=3,
        edit_date=WHEN + dt.timedelta(hours=1),
        post_author="Editor",
        replies=types.MessageReplies(replies=2, replies_pts=1, comments=True),
        reply_to=types.MessageReplyHeader(reply_to_msg_id=5),
        grouped_id=99,
    )
    raw = adapter.raw_message(message)
    assert (raw.id, raw.chat_id, raw.date, raw.text) == (7, 1001, WHEN, "Bold link")
    assert [(e.type, e.offset, e.length) for e in raw.entities] == [
        ("bold", 0, 4),
        ("text_url", 5, 4),
        ("custom_emoji", 0, 1),
    ]
    assert raw.entities[1].url == "https://example.org/"
    assert (raw.views, raw.forwards, raw.replies, raw.comments) == (120, 3, 2, True)
    assert raw.reply_to_id == 5 and raw.grouped_id == 99 and raw.post_author == "Editor"
    assert raw.media is None and raw.service is None
    assert raw.raw["_"] == "Message"
    json.dumps(raw.raw)  # the raw layer is plain JSON


def test_service_message_and_bytes_in_raw() -> None:
    message = types.MessageService(
        id=1,
        peer_id=types.PeerChannel(1001),
        date=WHEN,
        action=types.MessageActionChannelCreate(title="Archive"),
    )
    raw = adapter.raw_message(message)
    assert raw.service == "channel_create"
    assert adapter.jsonable({"file_reference": b"\x00\xff"}) == {
        "file_reference": {"_": "bytes", "base64": "AP8="}
    }


def test_chat_kinds() -> None:
    channel = types.Channel(
        id=1001, title="Archive", photo=types.ChatPhotoEmpty(), date=WHEN, username="archive"
    )
    info = adapter.chat_info(channel)
    assert (info.kind, info.title, info.username, info.url) == (
        "channel",
        "Archive",
        "archive",
        "https://t.me/archive",
    )
    group = types.Channel(
        id=1002, title="Talk", photo=types.ChatPhotoEmpty(), date=WHEN, megagroup=True
    )
    assert adapter.chat_info(group).kind == "supergroup"
    assert adapter.chat_info(group).url == "https://t.me/c/1002"
    with pytest.raises(port.ChatPrivate):
        adapter.chat_info(types.ChannelForbidden(id=3, access_hash=1, title="Gone"))


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (errors.FloodWaitError(None, capture=42), port.RateLimited),
        (errors.ChannelPrivateError(None), port.ChatPrivate),
        (errors.UsernameNotOccupiedError(None), port.ChatNotFound),
        (errors.AuthKeyUnregisteredError(None), port.SessionInvalid),
        (errors.AuthKeyNotFound(), port.SessionInvalid),
        (errors.ServerError(None, "INTERNAL", -500), port.ServerFailure),
        (errors.RpcCallFailError(None), port.ServerFailure),
        (errors.TimedOutError(None, "Timeout", -503), port.ServerFailure),
        (errors.FileIdInvalidError(None), port.TelegramError),
        # what Telethon says when it could not connect again
        (ConnectionError("Connection to Telegram failed 4 time(s)"), Unreachable),
        (OSError(51, "Network is unreachable"), Unreachable),
        (ConnectionResetError(), ConnectionLost),
        (TimeoutError(), ConnectionLost),
        (asyncio.IncompleteReadError(b"", 4), ConnectionLost),
        (errors.InvalidBufferError(b"\x53\xfe\xff\xff"), ConnectionLost),
    ],
)
def test_errors_of_the_port(error: Exception, expected: type[Exception]) -> None:
    with pytest.raises(expected) as caught, adapter._mapped():
        raise error
    if isinstance(caught.value, port.RateLimited):
        assert caught.value.seconds == 42  # FloodWait is reported, never slept inside


def test_session_password_is_passed_through() -> None:
    with pytest.raises(errors.SessionPasswordNeededError), adapter._mapped():
        raise errors.SessionPasswordNeededError(None)


# --- a connection that dies (FR-JOB-07) ---------------------------------------------------------


class Line:
    """A local server that takes connections and never answers."""

    def __init__(self) -> None:
        self.writers: list[asyncio.StreamWriter] = []
        self.port = 0

    async def open(self) -> None:
        async def take(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            self.writers.append(writer)
            while await reader.read(4096):
                pass

        self.server = await asyncio.start_server(take, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    def cut(self) -> None:
        """The server goes away: every connection ends, and a new one is refused."""
        self.server.close()
        for writer in self.writers:
            writer.close()


@pytest.fixture
def client(tmp_path: Path) -> adapter.TelethonClient:
    session = CredentialStore(tmp_path).create_telegram_session("main")
    session.save_api(1, "0" * 32)
    return adapter.TelethonClient(session)


async def connected(client: adapter.TelethonClient, line: Line) -> Any:
    """The sender of a client that is connected to the line, as if it had logged in there."""
    await line.open()
    inner = client._client
    inner.session.set_dc(2, "127.0.0.1", line.port)
    inner._loop = asyncio.get_running_loop()
    sender = inner._sender
    sender.auth_key.key = os.urandom(256)
    sender._retries, sender._delay = 1, 0
    await sender.connect(
        inner._connection(
            "127.0.0.1", line.port, 2, loggers=inner._log, proxy=None, local_addr=None
        )
    )
    return sender


@pytest.mark.parametrize("moment", ["before", "during", "after"])
def test_fr_job_07_a_request_ends_with_its_connection(
    client: adapter.TelethonClient, moment: str
) -> None:
    """Telethon never answers a request that comes while it tries to connect again."""

    async def main() -> None:
        line = Line()
        sender = await connected(client, line)

        async def ask() -> None:
            with adapter._mapped():
                await client._client(functions.help.GetConfigRequest())

        request = asyncio.create_task(ask()) if moment == "before" else None
        await asyncio.sleep(0.05)
        line.cut()
        while moment == "during" and not sender._reconnecting:
            await asyncio.sleep(0)
        while moment == "after" and sender.is_connected():
            await asyncio.sleep(0.01)
        with pytest.raises(Unreachable, match="cannot reach Telegram"):
            await asyncio.wait_for(request or ask(), 5)
        await asyncio.wait_for(client.disconnect(), 5)

    asyncio.run(main())


def test_fr_job_07_an_error_5xx_is_not_hidden(
    client: adapter.TelethonClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After its own attempts Telethon would only say that the request was unsuccessful."""
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda seconds: sleep(0))
    sent = []

    async def main() -> None:
        loop = asyncio.get_running_loop()

        def send(request: Any, ordered: bool) -> asyncio.Future[Any]:
            sent.append(request)
            answer = loop.create_future()
            answer.set_exception(errors.ServerError(None, "INTERNAL", -500))
            return answer

        client._client._sender = SimpleNamespace(send=send, disconnected=loop.create_future())
        with (
            pytest.raises(port.ServerFailure, match="Telegram error -500 INTERNAL"),
            adapter._mapped(),
        ):
            await client._client(functions.help.GetConfigRequest())

    asyncio.run(main())
    assert len(sent) == 4


def test_a_request_goes_on_when_telethon_changes_the_connection(
    client: adapter.TelethonClient,
) -> None:
    """It does so to go to another data center: the connection closes without an error."""

    async def main() -> None:
        closed = asyncio.get_running_loop().create_future()

        async def call(sender: Any, request: str) -> str:
            closed.set_result(None)
            await asyncio.sleep(0.01)
            return f"answer to {request}"

        sender = SimpleNamespace(disconnected=closed)
        assert await adapter._until_lost(call, sender, "login") == "answer to login"

    asyncio.run(main())


def test_an_answer_waits_for_nothing(client: adapter.TelethonClient) -> None:
    async def main() -> None:
        lost = asyncio.get_running_loop().create_future()

        async def call(sender: Any) -> str:
            return "answer"

        async def refuse(sender: Any) -> str:
            raise errors.ChannelPrivateError(None)

        sender = SimpleNamespace(disconnected=lost)
        assert await adapter._until_lost(call, sender) == "answer"
        with pytest.raises(errors.ChannelPrivateError):
            await adapter._until_lost(refuse, sender)
        assert lost.cancelled()  # nothing of the request is left at the connection

    asyncio.run(main())


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (errors.AuthKeyUnregisteredError(None), port.SessionInvalid),
        (errors.ServerError(None, "INTERNAL", -500), port.ServerFailure),
        (errors.FloodWaitError(None, capture=42), port.RateLimited),
        (ConnectionError("Connection to Telegram failed 4 time(s)"), Unreachable),
    ],
)
def test_a_login_is_asked_for_only_when_it_is_missing(
    client: adapter.TelethonClient,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected: type[Exception],
) -> None:
    """``is_user_authorized`` of Telethon takes every error of Telegram for a missing login."""

    async def connect() -> None:
        pass

    async def call(sender: Any, request: Any, **options: Any) -> None:
        assert isinstance(request, functions.updates.GetStateRequest)
        raise error

    monkeypatch.setattr(client._client, "connect", connect)
    monkeypatch.setattr(client._client, "_call", call)
    with pytest.raises(expected) as caught:
        asyncio.run(client.connect())
    assert ("not logged in" in str(caught.value)) == (expected is port.SessionInvalid)


# --- files --------------------------------------------------------------------------------------


Chunks = Callable[..., AsyncIterator[bytes]]


def download(
    client: adapter.TelethonClient,
    dest: Path,
    *,
    chunks: Chunks | None = None,
    photo: Callable[..., Awaitable[bytes | None]] | None = None,
) -> int:
    client._client = SimpleNamespace(iter_download=chunks, download_media=photo)
    document = SimpleNamespace(size=2000) if chunks is not None else None
    message = port.RawMessage(1, 1, None, {}, handle=SimpleNamespace(document=document))
    return asyncio.run(client.download_media(message, dest))


def broken(error: Exception) -> Chunks:
    async def chunks(document: Any, **options: Any) -> AsyncIterator[bytes]:
        yield b"beginning"
        raise error

    return chunks


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConnectionError("Connection to Telegram failed 4 time(s)"), Unreachable),
        (TimeoutError(), ConnectionLost),
        (errors.TimedOutError(None, "Timeout", -503), port.ServerFailure),
        (errors.SessionRevokedError(None), port.SessionInvalid),
        (errors.FloodWaitError(None, capture=42), port.RateLimited),
        (errors.LocationInvalidError(None), port.MediaUnavailable),
    ],
)
def test_fr_job_07_a_file_is_given_up_only_when_telegram_refuses_it(
    client: adapter.TelethonClient, tmp_path: Path, error: Exception, expected: type[Exception]
) -> None:
    async def photo(handle: Any, file: Any) -> bytes:
        raise error

    with pytest.raises(expected):
        download(client, tmp_path / "document", chunks=broken(error))
    assert (tmp_path / "document").read_bytes() == b"beginning"
    with pytest.raises(expected):
        download(client, tmp_path / "photo", photo=photo)
    assert not (tmp_path / "photo").exists()


class Shelf:
    """Files that Telegram gives only for a reference that has not expired: ``lasts`` has how many
    requests each new reference answers, and after these no reference is good any more."""

    CHUNK = adapter.CHUNK

    def __init__(self, content: bytes, *lasts: int, error: Exception | None = None) -> None:
        self.content = content
        self.lasts = list(lasts)
        self.error = error or errors.FileReferenceExpiredError(None)
        self.left: dict[int, int] = {}
        self.file_id = 7
        self.asked: list[Any] = []
        self.offsets: list[int] = []

    def message(self, kind: str = "document") -> Any:
        reference = len(self.left)
        self.left[reference] = self.lasts[reference] if reference < len(self.lasts) else 0
        file = SimpleNamespace(id=self.file_id, size=len(self.content), reference=reference)

        async def chat() -> str:
            return "the chat"

        return SimpleNamespace(
            id=5,
            media=file,
            document=file if kind == "document" else None,
            photo=file if kind == "photo" else None,
            get_input_chat=chat,
        )

    def _use(self, file: Any) -> None:
        if not self.left[file.reference]:
            raise self.error
        self.left[file.reference] -= 1

    async def iter_download(
        self, document: Any, *, offset: int, **options: Any
    ) -> AsyncIterator[bytes]:
        self.offsets.append(offset)
        for start in range(offset, len(self.content), self.CHUNK):
            self._use(document)
            yield self.content[start : start + self.CHUNK]

    async def download_media(self, handle: Any, file: Any) -> bytes:
        self._use(handle.photo)
        return self.content


def fetch(
    client: adapter.TelethonClient, shelf: Shelf, kind: str, dest: Path, **options: Any
) -> int:
    """Download the file of a message whose reference is the first of the shelf."""

    async def get_messages(chat: Any, ids: int) -> Any:
        shelf.asked.append((chat, ids))
        return shelf.message(kind)

    client._client = SimpleNamespace(
        iter_download=shelf.iter_download,
        download_media=shelf.download_media,
        get_messages=get_messages,
    )
    message = port.RawMessage(5, 1, None, {}, handle=shelf.message(kind))
    return asyncio.run(client.download_media(message, dest, **options))


STALE = [
    errors.FileReferenceExpiredError(None),
    errors.FileReferenceInvalidError(None),
    errors.FileReferenceEmptyError(None),
    errors.BadRequestError(None, "FILE_REFERENCE_0_EXPIRED", 400),
    errors.FilerefUpgradeNeededError(None),
]
CONTENT = os.urandom(3 * adapter.CHUNK + 100)


@pytest.mark.parametrize("kind", ["document", "photo"])
@pytest.mark.parametrize("error", STALE, ids=lambda error: type(error).__name__)
def test_a_file_whose_reference_expired_is_asked_for_again(
    client: adapter.TelethonClient, tmp_path: Path, error: Exception, kind: str
) -> None:
    shelf = Shelf(CONTENT, 0, 9, error=error)
    assert fetch(client, shelf, kind, tmp_path / "file") == len(CONTENT)
    assert (tmp_path / "file").read_bytes() == CONTENT
    assert shelf.asked == [("the chat", 5)]


@pytest.mark.parametrize("resume", [True, False])
def test_a_download_goes_on_with_a_new_reference(
    client: adapter.TelethonClient, tmp_path: Path, resume: bool
) -> None:
    """A large file takes longer than a reference lasts, and more than one may expire."""
    shelf = Shelf(CONTENT, 1, 2, 9)
    (tmp_path / "file").write_bytes(b"" if resume else b"another")
    assert fetch(client, shelf, "document", tmp_path / "file", resume=resume) == len(CONTENT)
    assert (tmp_path / "file").read_bytes() == CONTENT
    assert shelf.offsets == [0, adapter.CHUNK, 3 * adapter.CHUNK]


@pytest.mark.parametrize("kind", ["document", "photo"])
def test_a_reference_that_is_never_good_ends(
    client: adapter.TelethonClient, tmp_path: Path, kind: str
) -> None:
    shelf = Shelf(CONTENT)
    with pytest.raises(port.MediaUnavailable, match="reference"):
        fetch(client, shelf, kind, tmp_path / "file")
    assert len(shelf.asked) == 1


@pytest.mark.parametrize("kind", ["document", "photo"])
def test_the_file_of_an_edited_message_is_not_mixed_with_the_old_one(
    client: adapter.TelethonClient, tmp_path: Path, kind: str
) -> None:
    shelf = Shelf(CONTENT, 1 if kind == "document" else 0, 9)
    given = shelf.message

    def edited(kind: str = "document") -> Any:
        message = given(kind)
        shelf.file_id += 1
        return message

    shelf.message = edited  # type: ignore[method-assign]
    with pytest.raises(port.MediaUnavailable, match="another file"):
        fetch(client, shelf, kind, tmp_path / "file")


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (None, port.MediaUnavailable),
        (SimpleNamespace(media=None), port.MediaUnavailable),
        (errors.FloodWaitError(None, capture=42), port.RateLimited),
        (errors.ChannelPrivateError(None), port.ChatPrivate),
        (ConnectionError("Connection to Telegram failed 4 time(s)"), Unreachable),
    ],
)
def test_a_new_reference_is_not_given(
    client: adapter.TelethonClient, tmp_path: Path, answer: Any, expected: type[Exception]
) -> None:
    shelf = Shelf(CONTENT, 1)

    def given(kind: str = "document") -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    first = shelf.message()
    calls = iter([lambda kind: first, given])
    shelf.message = lambda kind="document": next(calls)(kind)  # type: ignore[method-assign]
    with pytest.raises(expected):
        fetch(client, shelf, "document", tmp_path / "file")
    assert (tmp_path / "file").read_bytes() == CONTENT[: adapter.CHUNK]


def test_a_full_disk_is_no_error_of_telegram(
    client: adapter.TelethonClient, tmp_path: Path
) -> None:
    async def chunks(document: Any, **options: Any) -> AsyncIterator[bytes]:
        yield b"beginning"

    async def photo(handle: Any, file: Any) -> bytes:
        return b"photo"

    class FullFile(io.BytesIO):
        def write(self, data: Any) -> int:
            raise OSError(errno.ENOSPC, "No space left on device")

    class FullPath(type(tmp_path)):  # type: ignore[misc]
        def open(self, *args: Any, **options: Any) -> Any:
            return FullFile()

    with pytest.raises(OSError, match="No space left"):
        download(client, FullPath(tmp_path / "document"), chunks=chunks)
    with pytest.raises(OSError, match="No space left"):
        download(client, FullPath(tmp_path / "photo"), photo=photo)


def test_fr_net_07_files_keep_the_limit(
    client: adapter.TelethonClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted = Counted(monkeypatch, tmp_path)

    async def chunks(document: Any, **options: Any) -> AsyncIterator[bytes]:
        for _ in range(3):
            yield bytes(50_000)

    async def photo(handle: Any, file: Any, **options: Any) -> bytes | None:
        return bytes(40_000)

    assert download(client, tmp_path / "video.part", chunks=chunks) == 150_000
    assert counted.bytes == 150_000
    assert download(client, tmp_path / "photo.part", photo=photo) == 40_000
    assert counted.bytes == 190_000
    client._client = SimpleNamespace(download_profile_photo=photo)
    chat = port.ChatInfo(1, "channel", "News")
    assert asyncio.run(client.download_chat_photo(chat, tmp_path / "chat"))
    assert counted.bytes == 230_000


def test_photos_are_written_whole(client: adapter.TelethonClient, tmp_path: Path) -> None:
    async def photo(handle: Any, file: Any, **options: Any) -> bytes | None:
        assert file is bytes
        return b"photo"

    async def nothing(handle: Any, file: Any, **options: Any) -> bytes | None:
        return None

    dest = tmp_path / "media" / "photo.part"
    assert download(client, dest, photo=photo) == 5 and dest.read_bytes() == b"photo"
    with pytest.raises(port.MediaUnavailable):
        download(client, dest, photo=nothing)
    chat = port.ChatInfo(1, "channel", "News")
    for answer, there in ((photo, True), (nothing, False)):
        client._client = SimpleNamespace(download_profile_photo=answer)
        dest = tmp_path / str(there)
        assert asyncio.run(client.download_chat_photo(chat, dest)) is there
        assert dest.exists() is there
