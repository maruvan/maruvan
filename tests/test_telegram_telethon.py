"""The Telethon adapter on Telethon objects built offline: no client, no connection.

Only the mapping of objects and errors is tested here; talking to Telegram (login,
FloodWait, downloads) needs a real account and is not tested (see the PR notes).
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

telethon = pytest.importorskip("telethon")

from telethon import errors, types  # noqa: E402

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
        (ConnectionError("reset"), port.TelegramError),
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
