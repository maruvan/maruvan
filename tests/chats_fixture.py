"""A Telegram channel that the tests change between two captures: one for the web preview, one
for a user account, with the same messages.

A name tells a message in the tests: ``5`` is the message 5, ``5/60`` its comment 60, a number
of the discussion group, and ``5/photo`` the photo of the message 5. The history knows only the
kind and the ``native_id``.
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

import telegram_fake as fake
from folders_fixture import Source
from maruvan_core.credentials import CREDENTIALS_ENV, CredentialStore
from maruvan_core.runner import RunResult
from maruvan_strategies.telegram.client import ChatDetails, ChatInfo, MediaInfo, RawMessage

NAME = "newsroom"
CHANNEL_ID, GROUP_ID = 7001, 7002
PER_PAGE = 20
START = dt.datetime(2026, 3, 1, 8, tzinfo=dt.UTC)
Reply = tuple[int, str]
WIDGET = "<html><body>{}</body></html>"
ABOUT = (
    "<div class='tgme_channel_info'><div class='tgme_channel_info_header_title'>News</div>"
    "<div class='tgme_channel_info_description'>What is new</div></div>"
)
"""What a page of the feed says of the channel."""


def error(text: str) -> str:
    """The widget of a message that Telegram does not show."""
    return WIDGET.format(
        "<div class='tgme_widget_message'>"
        f"<div class='tgme_widget_message_error' dir='auto'>{text}</div></div>"
    )


class Channel(Source):
    """``messages`` are the texts by number; ``unlisted`` has the numbers that Telegram shows
    only when it is asked about them, as the parts of an album in the web preview."""

    network = "  per_host_rps: 1000\n"

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.messages: dict[int, str] = {}
        self.photos: set[int] = set()
        self.unlisted: set[int] = set()
        self.start = START
        """The date of the message 0: another one is another channel."""
        self.asked: list[int] = []
        """The numbers that Maruvan asked about, those of the witnesses too."""

    def put(self, *numbers: int, **texts: str) -> None:
        """New messages; ``m5="…"`` gives a message another text."""
        self.messages |= {one: self.messages.get(one, f"Message {one}") for one in numbers}
        self.messages |= {int(name[1:]): text for name, text in texts.items()}
        for number in self.messages:
            self.names["message", f"{NAME}/{number}"] = str(number)
            self.names["media", f"{NAME}/{number}/1"] = f"{number}/photo"

    def drop(self, *numbers: int) -> None:
        for number in numbers:
            del self.messages[number]

    def there_now(self) -> set[str]:
        return {str(number) for number in self.messages}

    def date(self, number: int) -> dt.datetime:
        """Five messages a day."""
        return self.start + dt.timedelta(days=number // 5, minutes=number)

    def gone(self) -> set[str]:
        """What the last capture found to be deleted, also without a confirmation."""
        events = self.events()
        return events.get("gone", set()) | events.get("missing", set())

    @property
    def reasons(self) -> dict[str, str]:
        """What the last capture named and did not save, with the reason."""
        path = self.capture_dir / "data/normalized/checked.jsonl.gz"
        if not path.exists():
            return {}
        lines = [json.loads(one) for one in gzip.decompress(path.read_bytes()).splitlines()]
        return {self.names[one["kind"], one["native_id"]]: one["reason"] for one in lines}


# --- the web preview -------------------------------------------------------------------------


class Preview(Channel):
    strategy = "telegram.channel.preview"

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.options = {"page_delay": 0}
        self.robots: str | None = None
        self.opened: list[str] = []
        """The addresses that Maruvan asked for, with their queries."""
        self.odd: Callable[[int], Reply | None] = lambda number: None
        """Another answer to the question about a message."""
        self.broken: set[int] = set()
        """Messages whose photo cannot be downloaded."""
        self.unavailable: set[int] = set()
        """Messages with a video that the web preview does not give."""
        self.pictures: dict[int, int] = {}
        """The message whose photo another message shows too."""
        self.token = ""
        """The end of the addresses of the photos: Telegram gives a file another one later."""

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        source = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                status, body = source.answer(self.path)
                data = body.encode()
                self.send_response(status)
                if status in (301, 302):
                    self.send_header("Location", body)
                    data = b""
                kind = "image/jpeg" if self.path.startswith("/photo") else "text/html"
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            self.url = f"http://127.0.0.1:{server.server_port}/{NAME}"
            yield
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def answer(self, target: str) -> Reply:
        self.opened.append(target)
        parts = urlsplit(target)
        path, query = parts.path, dict(parse_qsl(parts.query))
        if path == "/robots.txt":
            return (200, self.robots) if self.robots is not None else (404, "")
        if path == f"/{NAME}":
            return 200, "<html><head><meta property='og:title' content='News'></head></html>"
        if path == f"/s/{NAME}":
            return 200, self.feed(int(query.get("before", 0)))
        if path.startswith("/photo/"):
            number = int(path.rsplit("/", 1)[1])
            return (404, "") if number in self.broken else (200, f"photo {number}")
        if path.startswith(f"/{NAME}/") and query.get("embed") == "1":
            number = int(path.rsplit("/", 1)[1])
            self.asked.append(number)
            there = WIDGET.format(self.markup(number)) if number in self.messages else None
            return self.odd(number) or (200, there or error("Post not found"))
        return 404, ""

    def feed(self, before: int) -> str:
        older = [n for n in sorted(self.messages) if not before or n < before]
        page = older[-PER_PAGE:]
        shown = [number for number in page if number not in self.unlisted]
        more = f"<a class='tme_messages_more' data-before='{page[0]}'></a>" if older != page else ""
        return WIDGET.format(ABOUT + more + "".join(self.markup(number) for number in shown))

    def markup(self, number: int) -> str:
        media = ""
        if number in self.photos:
            media = (
                "<a class='tgme_widget_message_photo_wrap' "
                'style="background-image:'
                f"url('/photo/{self.pictures.get(number, number)}{self.token}')\"></a>"
            )
        if number in self.unavailable:
            media += (
                "<a class='tgme_widget_message_video_player'><div "
                "class='message_media_not_supported_label'>Open Telegram to view</div></a>"
            )
        return (
            f"<div class='tgme_widget_message' data-post='{NAME}/{number}'>{media}"
            f"<div class='tgme_widget_message_text'>{self.messages[number]}</div>"
            f"<a class='tgme_widget_message_date'><time datetime='{self.date(number).isoformat()}'>"
            "</time></a></div>"
        )


# --- a user account ---------------------------------------------------------------------------


class Account(Channel):
    strategy = "telegram.channel.mtproto"

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.options = {"batch_delay": 0}
        self.credentials = ["telegram:main"]
        self.comments: dict[int, dict[int, str]] = {}
        """The comments of a post, by their numbers in the discussion group."""
        self.unthreaded: set[int] = set()
        """Comments that the group has and the thread of the post does not show."""
        self.pictured: set[int] = set()
        """Comments with a photo."""
        self.sizes: dict[int, int] = {}
        """The sizes of the photos that were replaced, by the numbers of their messages."""
        self.info = ChatInfo(CHANNEL_ID, "channel", "News", NAME)
        self.group: int | None = GROUP_ID
        self.hidden: dict[int, int] = {}
        """``available_min_id`` of a chat."""
        self.odd: Callable[[list[RawMessage | None]], list[RawMessage | None]] = lambda found: found
        """Changes the answer to a question about messages by their numbers."""

    def discuss(self, post: int, *numbers: int) -> None:
        there = self.comments.setdefault(post, {})
        for number in numbers:
            there[number] = f"Comment {number}"
            self.names["comment", f"{NAME}/{post}/comment/{number}"] = f"{post}/{number}"

    def there_now(self) -> set[str]:
        found = {f"{post}/{one}" for post, there in self.comments.items() for one in there}
        return super().there_now() | found

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        source = self
        folder = self.file.parent / "credentials"
        monkeypatch.setenv(CREDENTIALS_ENV, str(folder))
        fake.logged_in(CredentialStore(folder))
        self.world = fake.World()
        fake.install(monkeypatch, self.world)
        get = fake.FakeClient.get_messages

        async def get_messages(
            client: fake.FakeClient, chat: ChatInfo, ids: list[int]
        ) -> list[RawMessage | None]:
            source.asked += ids
            return source.odd(await get(client, chat, ids))

        monkeypatch.setattr(fake.FakeClient, "get_messages", get_messages)
        self.url = f"https://t.me/{NAME}"
        yield

    def show(self) -> None:
        """Telegram as the tests have it now."""
        self.world.chats.clear()
        self.world.usernames.clear()
        group_id = self.group or GROUP_ID
        self.world.member = {self.info.id, group_id}
        found = {}

        def photo(number: int, there: set[int]) -> MediaInfo | None:
            size = self.sizes.get(number, 30 + number)
            return MediaInfo("photo", True, size, "image/jpeg") if number in there else None

        for number, text in self.messages.items():
            there = self.comments.get(number)
            found[number] = fake.message(
                self.info.id,
                number,
                text,
                date=self.date(number),
                media=photo(number, self.photos),
                comments=there is not None,
                replies=None if there is None else len(there),
            )
        details = ChatDetails(
            linked_chat_id=self.group,
            newest_id=max(found, default=None),
            raw={"available_min_id": self.hidden.get(self.info.id, 0)},
        )
        threads: dict[int, list[RawMessage]] = {}
        for post, texts in self.comments.items():
            threads[post] = [
                fake.message(group_id, one, text, media=photo(one, self.pictured))
                for one, text in texts.items()
            ]
        group = {one.id: one for thread in threads.values() for one in thread}
        group[999] = fake.message(group_id, 999, "The newest message of the group")
        shown = {
            post: [one for one in thread if one.id not in self.unthreaded]
            for post, thread in threads.items()
            if post in self.messages
        }
        self.world.add(fake.Chat(self.info, details, found, shown, unlisted=set(self.unlisted)))
        self.world.add(
            fake.Chat(
                ChatInfo(group_id, "supergroup", "Discussion"),
                ChatDetails(newest_id=999, raw={"available_min_id": self.hidden.get(group_id, 0)}),
                group,
            )
        )

    def run(self, **options: Any) -> RunResult:
        self.show()
        return super().run(**options)


CHANNELS: dict[str, type[Channel]] = {"preview": Preview, "account": Account}
