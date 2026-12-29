"""Strategy ``telegram.channel.preview``: a public channel without an account (catalog 1.5).

The web preview ``t.me/s/<name>`` shows about 20 messages per page and links to older
pages with ``?before=<id>``. Every page, its styles, scripts and images, and the media of
the messages are recorded in WARC with a WACZ layout in ``data/web/``, so the capture
opens as a web copy too. The messages read from the pages go to
``data/raw/telegram_preview/``; media files to ``data/media/<message id>/``.

The state lives in ``.tmp/telegram.sqlite``: an interrupted capture continues from the
page it stopped at (FR-JOB-06). Every run asks for ``robots.txt`` first (FR-NET-06): rules that
close the feed since then end the capture with what it has.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import gzip
import itertools
import json
import mimetypes
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar
from urllib.parse import urlsplit

from pydantic import BaseModel, ByteSize, ConfigDict, Field, model_validator

from maruvan_core.context import JobContext
from maruvan_core.errors import (
    AccessDenied,
    MaruvanError,
    StorageUnavailable,
    Unavailable,
    Unreachable,
    UsageError,
)
from maruvan_core.events import utc_now
from maruvan_core.history import HistoryUnavailable
from maruvan_core.http import REDIRECT_STATUSES, REFUSALS, Captured, describe_error
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
)
from maruvan_core.warc import mask_url
from maruvan_core.web import WebIndex, index_entry, page_entry

from ..file_http import store_body
from ..formats import TELEGRAM_PREVIEW_FORMATS, extra_schema
from ..htmlparse import parse_css, parse_html
from ..robots import RobotsRules, parse_robots
from ..web_site_http import CRAWL_LOG_HEADER, SKIPPED_LOG_HEADER, HostLimiter
from .absent import (
    GONE,
    NO_MESSAGE,
    PRESENT,
    WITNESSES,
    Known,
    NoAnswer,
    area,
    known_messages,
    media_line,
    message_line,
    other_channel,
)
from .normalize import PREVIEW_RAW as RAW_DIR
from .normalize import PreviewNormalizer
from .parse import ChannelRef, channel_ref, parse_channel_page, parse_feed, shows_post

MAX_PAGE_BYTES = 20_000_000
FEED_PAGE = 20
"""Messages on a page of the feed, about."""
MAX_REQUISITE_BYTES = 50_000_000
MAX_REDIRECTS = 5
STREAM_LIMIT = 60.0
ASKED_AT_MOST = 200
"""Messages asked about in one capture, each with a page of its own; the next capture goes on."""
ROBOTS = "robots.txt"
"""Why a page was not opened, and why a capture stopped: the site closes it (ADR-0006)."""
MEDIA_EXTENSIONS = {"photo": ".jpg", "video": ".mp4", "round_video": ".mp4", "voice": ".ogg"}
MTPROTO_HINT = (
    "the web preview does not give them (large files, documents, new formats); "
    "telegram.channel.mtproto with an account saves them"
)


class TelegramPreviewOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_messages: int | None = Field(
        default=None, ge=1, description="Stop after this many messages, newest first."
    )
    date_from: dt.date | None = Field(default=None, description="Oldest day to save.")
    date_to: dt.date | None = Field(default=None, description="Newest day to save.")
    download_media: bool = Field(
        default=True, description="Save photos, videos, voice and stickers of the messages."
    )
    page_delay: float = Field(
        default=1.5, ge=0, le=60, description="Seconds between pages of the feed."
    )
    max_file_bytes: ByteSize = Field(
        default=ByteSize(500_000_000), description="Media files larger than this are cut."
    )

    @model_validator(mode="after")
    def _period(self) -> TelegramPreviewOptions:
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from is after date_to")
        return self


class TelegramChannelPreview:
    id: ClassVar[str] = "telegram.channel.preview"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Telegram-канал без аккаунта (веб-превью)",
        "en": "Telegram channel without an account (web preview)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Лента публичного канала из t.me/s/: сообщения, медиа и веб-копия в WARC, "
            "без учётной записи Telegram"
        ),
        "en": (
            "The feed of a public channel from t.me/s/: messages, media and a web copy "
            "in WARC, without a Telegram account"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Не нужна учётная запись Telegram",
            "Сообщения, медиа и веб-копия ленты в одном снимке",
        ),
        "en": (
            "No Telegram account is needed",
            "Messages, media and a web copy of the feed in one capture",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Нет комментариев и подробных реакций",
            "Крупные файлы и документы превью не отдаёт",
        ),
        "en": (
            "No comments and no detailed reactions",
            "The preview does not give big files and documents",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"telegram.channel"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"warc_output", "resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:client_cert"})
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"channel", "media", "message"}),
        platform="telegram",
        extra_schema=extra_schema("telegram.channel.preview"),
        formats=TELEGRAM_PREVIEW_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = TelegramPreviewOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        preview = candidate.attributes.get("preview")
        if preview is False or candidate.access.get("level") == "needs_auth":
            return Assessment(applicable=False)
        estimate = dict(candidate.estimate)
        last = estimate.get("last_message_id")
        if isinstance(last, int):
            # pages of the feed; how many media files the messages have is not known yet
            estimate["requests"] = -(-last // FEED_PAGE)
        return Assessment(
            applicable=True,
            rating=Rating(completeness=0.6, speed=0.6, reliability=0.8),
            estimate=estimate,
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = TelegramPreviewOptions.model_validate(options.model_dump())
        ref = _ref(candidate.canonical_url)
        fetched = await ctx.http.fetch(ref.feed_url, max_bytes=MAX_PAGE_BYTES)
        warnings = []
        feed = parse_feed(fetched.text, fetched.url) if fetched.status == 200 else None
        if feed is None or not feed.messages:
            warnings.append(
                "the web preview shows no messages: the channel is private, closed or has "
                "the preview turned off (telegram.channel.mtproto needs an account)"
            )
        last = feed.messages[-1]["id"] if feed and feed.messages else None
        messages = min(last, opts.max_messages) if last and opts.max_messages else last
        return {
            "url": ref.feed_url,
            "channel": (feed.channel.get("title") if feed else None) or ref.name,
            "estimate": {
                "messages": messages,
                "pages": -(-messages // FEED_PAGE) if messages else None,
                "requests": None,
                "bytes": None,
            },
            "note": "the ID of the last message is an upper bound: deleted messages leave gaps",
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = TelegramPreviewOptions.model_validate(options.model_dump())
        return await PreviewCapture(ctx, _ref(candidate.canonical_url), opts).run()


def _ref(url: str) -> ChannelRef:
    ref = channel_ref(url)
    if ref is None:
        raise UsageError(
            f"{mask_url(url)} is not a public channel link such as https://t.me/<name>; "
            "invite links and t.me/c/ links need telegram.channel.mtproto"
        )
    return ref


class State:
    """Durable state of a capture in SQLite, autocommitted: it survives ``kill -9``."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS cdx (id INTEGER PRIMARY KEY, surt TEXT, ts TEXT, data TEXT)",
        "CREATE TABLE IF NOT EXISTS pages (id INTEGER PRIMARY KEY, data TEXT)",
        "CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, data TEXT)",
        "CREATE TABLE IF NOT EXISTS media (url TEXT PRIMARY KEY, message INTEGER, n INTEGER,"
        " data TEXT)",
        "CREATE INDEX IF NOT EXISTS media_of ON media (message, n)",
        "CREATE TABLE IF NOT EXISTS fetched (url TEXT PRIMARY KEY)",
        # requisites of the page that is being read, until they are saved and, for a style, read
        "CREATE TABLE IF NOT EXISTS unread (url TEXT PRIMARY KEY)",
        "CREATE TABLE IF NOT EXISTS digests (digest TEXT PRIMARY KEY, url TEXT, date TEXT)",
        "CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, kind TEXT, data TEXT)",
        # messages that Telegram told of and that are not saved
        "CREATE TABLE IF NOT EXISTS checked (id INTEGER PRIMARY KEY, state TEXT, reason TEXT)",
    )

    def __init__(self, path: Path) -> None:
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

    TABLES = frozenset({"pages", "messages"})

    def rows(self, table: str) -> list[Any]:
        assert table in self.TABLES  # table names are never input
        query = f"SELECT data FROM {table} ORDER BY id"
        return [json.loads(row[0]) for row in self.db.execute(query)]

    def count(self, table: str) -> int:
        assert table in self.TABLES
        return int(self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def has_message(self, message: int) -> bool:
        query = "SELECT 1 FROM messages WHERE id = ?"
        return self.db.execute(query, (message,)).fetchone() is not None

    def has_media(self, message: int, n: int | None = None, url: str | None = None) -> bool:
        """Whether there is an answer about a file: the one with this number in the message, or
        at this address, because messages may share a file; without both, about any file of the
        message."""
        query = "SELECT 1 FROM media WHERE url = ? OR (message = ? AND n = ifnull(?, n))"
        return self.db.execute(query, (url, message, n)).fetchone() is not None

    def check(self, message: int, state: str, reason: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO checked (id, state, reason) VALUES (?, ?, ?)",
            (message, state, reason),
        )

    def checked(self) -> list[tuple[int, str, str]]:
        """The messages that are not saved: id, state and reason."""
        return self.db.execute(
            "SELECT id, state, reason FROM checked WHERE id NOT IN (SELECT id FROM messages) "
            "ORDER BY id"
        ).fetchall()

    def close(self) -> None:
        self.db.close()


@dataclass
class Fetched:
    url: str
    status: int
    mime: str
    body: bytes
    ids: dict[str, str]


class PreviewCapture:
    state: State

    def __init__(self, ctx: JobContext, ref: ChannelRef, opts: TelegramPreviewOptions) -> None:
        self.ctx = ctx
        self.ref = ref
        self.opts = opts
        network = ctx.network or {}
        self.robots_policy: str = network.get("robots_policy") or "pages"
        self.limiter = HostLimiter(float(network.get("per_host_rps") or 2.0), 1, pacer=ctx.pacer)
        self._last_page = 0.0
        self.bytes = 0
        self.errors = 0
        self.failure: MaruvanError | None = None
        """Why the last :meth:`fetch` returned ``None``, if a request failed."""
        self.closed: str | None = None
        """The page that the last :meth:`fetch` did not open, because robots.txt disallows it."""
        self.rules: RobotsRules | None = None
        """What robots.txt says now; ``None`` when there is none or the project ignores it."""

    # --- recording ------------------------------------------------------------------------

    def _record(self, captured: Captured, kind: str, via: str | None) -> dict[str, str]:
        """Write the exchange (or a revisit of a known payload) and index it."""
        recorder = self.ctx.recorder
        assert recorder is not None
        digest = "sha1:" + base64.b32encode(bytes.fromhex(captured.sha1)).decode()
        previous = self.state.db.execute(
            "SELECT url, date FROM digests WHERE digest = ?", (digest,)
        ).fetchone()
        repeat = captured.status == 200 and captured.size > 0 and not captured.truncated
        if repeat and previous is not None:
            ids = recorder.write_revisit(
                method="GET",
                url=captured.url,
                request_headers=captured.request_headers,
                status=captured.status,
                reason=captured.reason,
                http_version=captured.http_version,
                response_headers=captured.response_headers,
                payload_digest=digest,
                refers_to_url=previous[0],
                refers_to_date=previous[1],
                ip_address=captured.ip,
            )
            record_type = "revisit"
        else:
            with captured.body_path.open("rb") as payload:
                ids = recorder.write_exchange(
                    method="GET",
                    url=captured.url,
                    request_headers=captured.request_headers,
                    status=captured.status,
                    reason=captured.reason,
                    http_version=captured.http_version,
                    response_headers=captured.response_headers,
                    payload=payload,
                    payload_length=captured.size,
                    truncated=captured.truncated,
                    ip_address=captured.ip,
                )
            record_type = "response"
            if repeat:
                self.state.db.execute(
                    "INSERT OR IGNORE INTO digests VALUES (?, ?, ?)",
                    (digest, captured.url, ids["date"]),
                )
        shown = mask_url(captured.url)
        key, ts, data = index_entry(
            url=shown,
            warc_date=ids["date"],
            mime=captured.mime,
            status=captured.status,
            digest=digest,
            length=ids["length"],
            offset=ids["offset"],
            filename=ids["file"],
            record_type=record_type,
        )
        self.state.db.execute(
            "INSERT INTO cdx (surt, ts, data) VALUES (?, ?, ?)", (key, ts, json.dumps(data))
        )
        row = [ids["date"][:19] + "Z", captured.status, captured.size, captured.mime]
        row += [captured.ip, shown, mask_url(via) if via else None, 0, kind, record_type]
        row.append(captured.truncated)
        self._log("crawl", row)
        self.bytes += captured.size
        self.ctx.events.emit(
            "log", level="debug", message=f"{captured.status} {kind} {shown} ({captured.size} B)"
        )
        return {**ids, "record_type": record_type}

    def _log(self, kind: str, row: list[Any]) -> None:
        self.state.db.execute(
            "INSERT INTO log (kind, data) VALUES (?, ?)",
            (kind, json.dumps(row, ensure_ascii=False)),
        )

    def skip(self, url: str, reason: str, via: str | None = None) -> None:
        self._log("skipped", [utc_now(), mask_url(url), mask_url(via) if via else None, reason])

    async def _capture(self, url: str, max_bytes: int) -> Captured:
        host = urlsplit(url).netloc.lower()
        async with self.limiter.semaphore(host):
            await self.limiter.wait_turn(host)
            return await self.ctx.http.capture(url, max_bytes=max_bytes, stream_limit=STREAM_LIMIT)

    async def fetch(
        self, url: str, kind: str, via: str | None, max_bytes: int
    ) -> tuple[Captured, dict[str, str]] | None:
        """GET with redirects, every hop recorded. The caller removes the body file."""
        current = url
        self.failure = self.closed = None
        for _ in range(MAX_REDIRECTS + 1):
            if kind in ("page", "check") and not self.allows(current):
                self.closed = current
                self.skip(current, ROBOTS, via)
                return None
            try:
                captured = await self._capture(current, max_bytes)
            except StorageUnavailable:
                raise
            except MaruvanError as exc:
                self.failure = exc
                self.errors += 1
                self.skip(current, f"failed:{describe_error(exc)}", via)
                return None
            self.state.db.execute("INSERT OR IGNORE INTO fetched VALUES (?)", (current,))
            ids = self._record(captured, kind, via)
            location = captured.location if captured.status in REDIRECT_STATUSES else None
            if not location or location == current:
                return captured, ids
            captured.body_path.unlink(missing_ok=True)
            current = location
        self.skip(current, "max_redirects", via)
        return None

    async def fetch_text(self, url: str, kind: str, via: str | None = None) -> Fetched | None:
        result = await self.fetch(url, kind, via, MAX_PAGE_BYTES)
        if result is None:
            return None
        captured, ids = result
        try:
            body = captured.body_path.read_bytes()
            if (captured.header("content-encoding") or "").lower() in ("gzip", "x-gzip"):
                body = gzip.decompress(body)
        finally:
            captured.body_path.unlink(missing_ok=True)
        return Fetched(captured.url, captured.status, captured.mime, body, ids)

    def fetched(self, url: str) -> bool:
        return (
            self.state.db.execute("SELECT 1 FROM fetched WHERE url = ?", (url,)).fetchone()
            is not None
        )

    # --- capture --------------------------------------------------------------------------

    async def run(self) -> RunOutput:
        package = self.ctx.require_package()
        self.state = State(package.tmp / "telegram.sqlite")
        try:
            # there is no cursor any more when the feed was read to its end
            resuming = any(self.state.get(key) is not None for key in ("cursor", "newest_id"))
            self.ctx.warc_info["maruvan-robots-policy"] = self.robots_policy
            self.ctx.start_warc("web/archive", prefix="maruvan")
            await self._read_robots()
            if resuming:
                self.ctx.events.emit(
                    "log",
                    level="info",
                    message=f"resuming: {self.state.count('messages')} messages saved",
                )
                if self.state.get("stopped_by") == ROBOTS:
                    self.state.put("stopped_by", None)  # it may be open now
            else:
                await self._start()
            while (cursor := self.state.get("cursor")) and not self.state.get("stopped_by"):
                await self._page(package, cursor)
            await self._media_left(package)
            await self._absent()
            return self._finish(package)
        finally:
            self.state.close()

    async def _read_robots(self) -> None:
        """Ask for robots.txt, in every run: it may have changed since the capture was begun.

        When a resumed run gets no answer, or an error, the rules that are known stay."""
        if self.robots_policy == "ignore":
            return
        robots = await self.fetch_text(f"{self.ref.origin}/robots.txt", "requisite")
        if robots is not None and robots.status == 200:
            self.state.put("robots", robots.body.decode("latin-1"))  # the bytes as they are
        elif robots is not None and robots.status in (404, 410):
            self.state.put("robots", None)
        known = self.state.get("robots")
        self.rules = parse_robots(known.encode("latin-1")) if known is not None else None

    def allows(self, url: str) -> bool:
        """Whether a page may be opened; the rules say nothing of other sites."""
        if self.rules is None or not url.startswith(f"{self.ref.origin}/"):
            return True
        return self.rules.allows(url)

    @staticmethod
    def _disallowed(url: str) -> UsageError:
        return UsageError(
            f"robots.txt disallows {url}; "
            "set network.robots_policy: ignore to save it anyway (ADR-0006)"
        )

    async def _start(self) -> None:
        ref = self.ref
        for url in (ref.feed_url, ref.before_url(1)):  # a rule may name the query only
            if not self.allows(url):
                raise self._disallowed(url)
        channel = {"username": ref.name, "url": ref.public_url, "captured_at": utc_now()}
        page = await self.fetch_text(ref.page_url, "page")
        if self.closed is not None:
            self.ctx.events.warning(
                f"robots.txt disallows {self.closed}: what the channel says of itself is taken "
                "from the feed, without the exact number of subscribers"
            )
        elif page is None:
            raise self._no_answer(ref.page_url)
        elif page.status == 404:
            raise Unavailable(f"no channel {ref.name!r}: {ref.page_url} is not found")
        elif page.status == 200:
            channel.update(parse_channel_page(page.body.decode("utf-8", errors="replace")))
            self._add_page(page, channel.get("title"))
        self.state.put("channel", channel)
        self.state.put("cursor", ref.feed_url)
        self.ctx.events.emit(
            "log",
            level="info",
            message=f"channel @{ref.name}: {channel.get('title') or '?'}"
            + (f", {channel['subscribers']} subscribers" if channel.get("subscribers") else ""),
        )

    def _no_answer(self, url: str) -> MaruvanError:
        """The error of a page that did not come before any message was saved."""
        if self.closed == url:
            return self._disallowed(url)
        if self.closed is not None:  # a feed that Telegram does not show leads to t.me/<name>
            return self._no_messages()
        if isinstance(self.failure, Unreachable):
            # the server does not answer at all: nothing to save (exit code 8)
            return Unreachable(f"{self.failure}; nothing was saved")
        reason = f": {describe_error(self.failure)}" if self.failure else ""
        return MaruvanError(f"{url} does not answer{reason}")

    def _no_messages(self) -> AccessDenied:
        return AccessDenied(
            f"{self.ref.feed_url} shows no messages: the channel is private or has the "
            "web preview turned off; telegram.channel.mtproto needs an account"
        )

    def _add_page(self, page: Fetched, title: str | None) -> None:
        entry = page_entry(
            url=mask_url(page.url), warc_date=page.ids["date"], title=title, status=page.status
        )
        self.state.db.execute("INSERT INTO pages (data) VALUES (?)", (json.dumps(entry),))

    async def _pace(self) -> None:
        wait = self._last_page + self.opts.page_delay - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_page = time.monotonic()

    async def _page(self, package: PackageWriter, cursor: str) -> None:
        await self._pace()
        page = await self.fetch_text(cursor, "page")
        if page is None or page.status != 200:
            status = page.status if page is not None else 0
            if status in REFUSALS:
                raise self.ctx.http.refusal(cursor, status)  # the same command continues later
            if not self.state.count("messages"):
                if page is None:
                    raise self._no_answer(cursor)
                raise MaruvanError(f"the web preview {cursor} does not answer (HTTP {status})")
            # rules that close the feed since the capture was begun end it, as a limit does: with
            # an error every later run would end the same way, and the capture never be finished
            self.state.put("stopped_by", ROBOTS if self.closed else f"http_{status}")
            return
        feed = parse_feed(page.body.decode("utf-8", errors="replace"), page.url)
        first = self.state.get("newest_id") is None
        if first:
            if not feed.messages:
                raise self._no_messages()
            channel = self.state.get("channel")
            channel["preview"] = feed.channel
            self.state.put("channel", channel)
            self.state.put("newest_id", feed.messages[-1]["id"])
        self._add_page(page, feed.channel.get("title") or self.ref.name)
        for message in self._save_messages(feed.messages):
            await self._download_media(package, message)
        media = {str(item["url"]) for m in feed.messages for item in m.get("media") or []}
        await self._requisites(page, media)
        reached = self._reached_start(feed.messages)
        next_cursor = self.ref.before_url(feed.before) if feed.before and not reached else None
        if next_cursor == cursor:
            next_cursor = None  # no way further back
        if feed.messages:
            self.state.put("oldest_shown", feed.messages[0]["id"])
        self.state.put("read_to_end", next_cursor is None and not reached)
        self.state.put("cursor", next_cursor)
        total = self.state.count("messages")
        if self._is_limited(total, older=next_cursor is not None):
            self.state.put("stopped_by", "max_messages")
        self.ctx.events.progress(
            "telegram",
            done=total,
            total=self.state.get("newest_id"),
            bytes_=self.bytes,
            current=cursor,
        )

    def _is_limited(self, total: int, *, older: bool) -> bool:
        """Whether ``max_messages`` leaves messages out: some of the pages that were read, or
        those of the ``older`` pages. With ``date_from`` these may all be too old, and only the
        next page tells."""
        if not self.opts.max_messages or total < self.opts.max_messages:
            return False
        if older and not self.opts.date_from:
            return True
        return any(reason == "max_messages" for *_, reason in self.state.checked())

    def _outside(self, message: dict[str, Any]) -> str | None:
        """The option that leaves out a message of another day."""
        day = _day(message.get("date"))
        if day is not None and self.opts.date_to and day > self.opts.date_to:
            return "date_to"
        if day is not None and self.opts.date_from and day < self.opts.date_from:
            return "date_from"
        return None

    def _reached_start(self, messages: list[dict[str, Any]]) -> bool:
        """The page goes back before ``date_from``: older pages are not needed."""
        if not self.opts.date_from or not messages:
            return False
        oldest = _day(messages[0].get("date"))
        return oldest is not None and oldest < self.opts.date_from

    def _save_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The messages of a page that the capture has, those too that it had before: a run that
        was interrupted at this page saved them, perhaps without their media (FR-JOB-06)."""
        saved = []
        total = self.state.count("messages")
        for message in sorted(messages, key=lambda m: -int(m["id"])):  # newest first
            known = self.state.has_message(message["id"])
            outside = None if known else self._outside(message)
            full = self.opts.max_messages and total >= self.opts.max_messages
            if outside is None and full and not known:
                outside = "max_messages"
            if outside is not None:
                self.state.check(message["id"], PRESENT, outside)
                continue
            if not known or not self.state.has_media(message["id"]):
                # one that has files stays as it is, with the addresses that they came from
                self.state.db.execute(
                    "INSERT OR REPLACE INTO messages (id, data) VALUES (?, ?)",
                    (message["id"], json.dumps(message, ensure_ascii=False)),
                )
            saved.append(message)
            total += not known
        return saved

    async def _media_left(self, package: PackageWriter) -> None:
        """Media of the saved messages that no page showed again after an interruption: the
        message was deleted, or newer ones moved it to a page that ``max_messages`` leaves out."""
        for message in reversed(self.state.rows("messages")):
            await self._download_media(package, message)

    async def _download_media(self, package: PackageWriter, message: dict[str, Any]) -> None:
        """The files of a message that the state has no answer about."""
        if not self.opts.download_media:
            return
        for n, item in enumerate(message.get("media") or [], 1):
            url = str(item["url"])
            if self.state.has_media(message["id"], n, url):
                continue
            row: dict[str, Any] = {"type": item["type"], "url": mask_url(url), "n": n}
            result = await self.fetch(
                url,
                "media",
                f"{self.ref.public_url}/{message['id']}",
                int(self.opts.max_file_bytes),
            )
            if result is None:
                row["state"] = "failed"
            else:
                captured, ids = result
                try:
                    if captured.status != 200:
                        row["state"] = f"failed:http_{captured.status}"
                    else:
                        relpath = _media_path(message["id"], n, item["type"], captured)
                        sha256, size = store_body(package, relpath, captured)
                        package.register(relpath, "file", captured.mime or None, sha256=sha256)
                        row.update(
                            state="truncated" if captured.truncated else "saved",
                            path=f"data/{relpath}",
                            size=size,
                            sha256=sha256,
                            mime=captured.mime or None,
                            warc=f"data/web/archive/{ids['file']}",
                            offset=ids["offset"],
                        )
                finally:
                    captured.body_path.unlink(missing_ok=True)
            if row["state"] not in ("saved", "truncated"):
                self.errors += 1
            self.state.db.execute(
                "INSERT OR REPLACE INTO media (url, message, n, data) VALUES (?, ?, ?, ?)",
                (url, message["id"], n, json.dumps(row, ensure_ascii=False)),
            )

    async def _requisites(self, page: Fetched, media: set[str]) -> None:
        """Styles, scripts, fonts and images of a feed page: the capture is a web copy too.

        Media files of the messages are not taken here: those of saved messages are in
        WARC already, those of messages outside the period or the limit are left out."""
        parsed = parse_html(page.body.decode("utf-8", errors="replace"), page.url)
        queue = [url for url, kind in parsed.links if kind == "requisite"]
        # a run that was interrupted at this page was not done with these (FR-JOB-06)
        left = [row[0] for row in self.state.db.execute("SELECT url FROM unread ORDER BY rowid")]
        queue += left
        seen: set[str] = set()
        while queue:
            url = queue.pop(0)
            if url in seen or not url.startswith(("http://", "https://")):
                continue
            seen.add(url)
            if self.fetched(url) and url not in left:
                continue
            if url in media:
                # media of saved messages are already in WARC; the rest are not fetched for
                # the web copy either: videos of a whole page are large (catalog 1.5)
                reason = "message_not_saved" if self.opts.download_media else "download_media"
                self.skip(url, reason, page.url)
                continue
            self._unread(url)
            result = await self.fetch(url, "requisite", page.url, MAX_REQUISITE_BYTES)
            if result is None:
                continue
            captured, _ = result
            try:
                if captured.status == 200 and captured.mime == "text/css":
                    css = captured.body_path.read_bytes().decode("utf-8", errors="replace")
                    links = parse_css(css, captured.url)  # fonts and images of styles
                    self._unread(*(link for link in links if not self.fetched(link)))
                    queue.extend(links)
            finally:
                captured.body_path.unlink(missing_ok=True)
            self.state.db.execute("DELETE FROM unread WHERE url = ?", (url,))
        self.state.db.execute("DELETE FROM unread")

    def _unread(self, *urls: str) -> None:
        rows = [(url,) for url in urls]
        self.state.db.executemany("INSERT OR IGNORE INTO unread VALUES (?)", rows)

    # --- what only the captures before have -----------------------------------------------

    async def _absent(self) -> None:
        """Ask Telegram about the messages that captures before had and this one does not have.
        The capture is whole without the answers: when there are none, the next one asks again."""
        whole = False
        try:
            known = await asyncio.to_thread(known_messages, self.ctx.previous, self.ref.name)
            whole = await self._ask(known)
        except (NoAnswer, HistoryUnavailable) as exc:
            self.ctx.events.warning(
                f"it is not known whether the missing messages are deleted: {exc}"
            )
        self.state.put("asked", whole)

    async def _ask(self, known: Known) -> bool:
        """Whether every message that was known is saved or has an answer."""
        query = "SELECT id FROM messages UNION SELECT id FROM checked"
        here = {row[0] for row in self.state.db.execute(query)}
        absent = sorted((one for one in known.messages if one not in here), reverse=True)
        # only what this run looked at: older messages than those are left to a limit
        after = 0 if self.state.get("read_to_end") else self.state.get("oldest_shown") or 0
        asked = [one for one in absent if one > after]
        if not asked:
            return not (absent or known.elsewhere)
        if not self.allows(self.ref.post_url(1)):
            raise NoAnswer("robots.txt disallows the pages of single messages")
        saved = {int(message["id"]): message for message in self.state.rows("messages")}
        if await asyncio.to_thread(other_channel, self.ctx.captures_dir, saved):
            raise NoAnswer(f"@{self.ref.name} was another channel in an earlier capture")
        self.ctx.events.emit(
            "log",
            level="info",
            message=f"asking Telegram about {len(asked)} messages that the captures before had "
            "and this one does not have"
            + (f", now about {ASKED_AT_MOST} of them" if len(asked) > ASKED_AT_MOST else ""),
        )
        for witness in sorted(saved, reverse=True)[:WITNESSES]:
            if await self._shows(witness):
                break
        else:
            raise NoAnswer("Telegram does not show a message that it has just shown")
        answered = 0
        for number in asked[:ASKED_AT_MOST]:
            shown = await self._shows(number)
            if shown is not None:
                state = (PRESENT, "not_in_the_feed") if shown else (GONE, NO_MESSAGE)
                self.state.check(number, *state)
                answered += 1
            self.ctx.events.progress("check", done=answered, total=len(asked))
        return answered == len(absent) and not known.elsewhere

    async def _shows(self, message_id: int) -> bool | None:
        """Whether Telegram has a message; ``None`` when its page does not say."""
        url = self.ref.post_url(message_id)
        await self._pace()
        page = await self.fetch_text(url, "check")
        if page is None:
            raise NoAnswer(describe_error(self.failure) if self.failure else f"{url} redirects")
        if page.status in REFUSALS:
            raise NoAnswer(str(self.ctx.http.refusal(url, page.status)))
        if page.status != 200 or page.url != url:
            raise NoAnswer(f"{url}: HTTP {page.status}")
        text = page.body.decode("utf-8", errors="replace")
        return shows_post(text, f"{self.ref.name}/{message_id}")

    def _unsaved_media(
        self,
        messages: list[dict[str, Any]],
        rows: dict[tuple[int, int], dict[str, Any]],
    ) -> Iterator[dict[str, Any]]:
        """Lines for the files of the saved messages that are not saved."""
        for message in messages:
            parent = f"{self.ref.name}/{message['id']}"
            count = len(message.get("media") or [])
            for n in range(1, count + 1):
                row = rows.get((int(message["id"]), n))
                if row is None:
                    # of two messages with one file only the first has it
                    reason = "saved_elsewhere" if self.opts.download_media else "download_media"
                    yield media_line("message", parent, n, reason)
                elif row["state"] not in ("saved", "truncated"):
                    yield media_line("message", parent, n, "failed")
            for n in range(len(message.get("unavailable_media") or [])):
                yield media_line("message", parent, count + n + 1, "not_in_the_preview")

    # --- results --------------------------------------------------------------------------

    def _finish(self, package: PackageWriter) -> RunOutput:
        channel = self.state.get("channel") or {}
        messages = self.state.rows("messages")
        messages.sort(key=lambda m: int(m["id"]))
        media_rows = {
            (int(row[0]), int(row[1])): json.loads(row[2])
            for row in self.state.db.execute("SELECT message, n, data FROM media")
        }
        raw = package.path(f"{RAW_DIR}/channel.json")
        raw.write_text(json.dumps(channel, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        package.register(f"{RAW_DIR}/channel.json", "raw", "application/json")
        lines = package.path(f"{RAW_DIR}/messages.jsonl")
        with lines.open("w", encoding="utf-8") as fh:
            for message in messages:
                files = [
                    media_rows.get((int(message["id"]), n))
                    for n in range(1, 1 + len(message.get("media") or []))
                ]
                fh.write(json.dumps({**message, "files": files}, ensure_ascii=False) + "\n")
        package.register(f"{RAW_DIR}/messages.jsonl", "raw", "application/jsonl")

        recorder = self.ctx.recorder
        if recorder is not None:
            recorder.close()
        web = package.data / "web"
        logs = self._write_logs(web / "logs")
        index = WebIndex(web)
        index.entries = [
            (key, ts, json.loads(data))
            for key, ts, data in self.state.db.execute("SELECT surt, ts, data FROM cdx ORDER BY id")
        ]
        index.pages = self.state.rows("pages")
        title = channel.get("title") or (channel.get("preview") or {}).get("title")
        written = index.write(title=title or f"@{self.ref.name}", main_page=self.ref.feed_url)
        roles = {"pages.jsonl": "pages", "index.cdxj": "cdxj"}
        for path in written:
            package.register(path.relative_to(package.data).as_posix(), roles.get(path.name, "raw"))
        for path in logs:
            package.register(path.relative_to(package.data).as_posix(), "log")

        reader = CaptureReader.running(self.ctx, self.ref.public_url)
        entities = list(PreviewNormalizer().normalize(reader))
        unavailable = [m["id"] for m in messages if m.get("unavailable_media")]
        failed = [row for row in media_rows.values() if row["state"] not in ("saved", "truncated")]
        stopped_by = self.state.get("stopped_by")
        coverage: dict[str, Any] = {
            "complete": not (stopped_by or unavailable or failed),
            "messages": len(messages),
            "newest_id": self.state.get("newest_id"),
            "oldest_id": messages[0]["id"] if messages else None,
            "media_unavailable": {"messages": len(unavailable), "first_ids": unavailable[:20]},
            "media_failed": len(failed),
        }
        if stopped_by:
            coverage["stopped_by"] = stopped_by
        coverage["checked"] = [] if self.state.get("asked") else [area(self.ref.name, "message")]
        notes = []
        if stopped_by == "max_messages":
            notes.append(
                f"stopped at max_messages ({self.opts.max_messages}); older messages are left"
            )
        elif stopped_by == ROBOTS:
            notes.append(
                "stopped: robots.txt disallows the older pages of the feed now; "
                "network.robots_policy: ignore saves them in a new capture (ADR-0006)"
            )
        elif stopped_by:
            notes.append(f"stopped: {stopped_by}")
        if unavailable:
            notes.append(f"{len(unavailable)} messages have media that {MTPROTO_HINT}")
        if failed:
            notes.append(f"{len(failed)} media files failed to download")
        media_saved = sum(
            1 for row in media_rows.values() if row["state"] in ("saved", "truncated")
        )
        named = [
            message_line(self.ref.name, number, state, reason)
            for number, state, reason in self.state.checked()
        ]
        return RunOutput(
            entities=entities,
            checked=itertools.chain(named, self._unsaved_media(messages, media_rows)),
            stats={
                "entities": dict(sorted(_kinds(entities).items())),
                "messages": len(messages),
                "pages": self.state.count("pages"),
                "media": media_saved,
                "bytes": self.bytes,
                "errors": self.errors,
            },
            coverage=coverage,
            status="complete" if coverage["complete"] else "partial",
            message="; ".join(notes) or None,
            robots_policy=self.robots_policy,
        )

    def _write_logs(self, directory: Path) -> list[Path]:
        directory.mkdir(parents=True, exist_ok=True)
        written = []
        for name, header, kind in (
            ("crawl.log.tsv", CRAWL_LOG_HEADER, "crawl"),
            ("skipped.tsv", SKIPPED_LOG_HEADER, "skipped"),
        ):
            path = directory / name
            rows = self.state.db.execute("SELECT data FROM log WHERE kind = ? ORDER BY id", (kind,))
            with path.open("w", encoding="utf-8", newline="") as fh:
                for row in [list(header), *(json.loads(r[0]) for r in rows)]:
                    cells = ("" if v is None else str(v) for v in row)
                    fh.write("\t".join(c.replace("\t", " ").replace("\n", " ") for c in cells))
                    fh.write("\n")
            written.append(path)
        return written


def _day(value: Any) -> dt.date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(dt.UTC)
    return moment.date()


def _media_path(message_id: int, n: int, kind: str, captured: Captured) -> str:
    suffix = PurePosixPath(urlsplit(captured.url).path).suffix.lower()
    if not suffix or len(suffix) > 6:
        suffix = mimetypes.guess_extension(captured.mime or "") or MEDIA_EXTENSIONS.get(kind, "")
    return f"media/{message_id}/{n}-{kind}{suffix}"


def _kinds(entities: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in entities:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return counts


__all__ = ["TelegramChannelPreview", "TelegramPreviewOptions"]
