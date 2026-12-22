"""Strategy ``telegram.channel.preview``: a public channel without an account (catalog 1.5).

The web preview ``t.me/s/<name>`` shows about 20 messages per page and links to older
pages with ``?before=<id>``. Every page, its styles, scripts and images, and the media of
the messages are recorded in WARC with a WACZ layout in ``data/web/``, so the capture
opens as a web copy too. The messages read from the pages go to
``data/raw/telegram_preview/``; media files to ``data/media/<message id>/``.

The state lives in ``.tmp/telegram.sqlite``: an interrupted capture continues from the
page it stopped at (FR-JOB-06).
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import gzip
import hashlib
import json
import mimetypes
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from pydantic import BaseModel, ByteSize, ConfigDict, Field, model_validator

from maruvan_core.context import JobContext
from maruvan_core.errors import (
    AccessDenied,
    Blocked,
    MaruvanError,
    Unavailable,
    Unreachable,
    UsageError,
)
from maruvan_core.events import utc_now
from maruvan_core.http import REDIRECT_STATUSES, Captured, describe_error
from maruvan_core.ids import new_id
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
from ..web_site_http import CRAWL_LOG_HEADER, ROBOTS_AGENT, SKIPPED_LOG_HEADER, HostLimiter
from .parse import ChannelRef, channel_ref, parse_channel_page, parse_feed

RAW_DIR = "raw/telegram_preview"
MAX_PAGE_BYTES = 20_000_000
FEED_PAGE = 20
"""Messages on a page of the feed, about."""
MAX_REQUISITE_BYTES = 50_000_000
MAX_REDIRECTS = 5
STREAM_LIMIT = 60.0
MAX_TEXT = 1_000_000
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
        "CREATE TABLE IF NOT EXISTS fetched (url TEXT PRIMARY KEY)",
        "CREATE TABLE IF NOT EXISTS digests (digest TEXT PRIMARY KEY, url TEXT, date TEXT)",
        "CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, kind TEXT, data TEXT)",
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
        self.failure = None
        for _ in range(MAX_REDIRECTS + 1):
            try:
                captured = await self._capture(current, max_bytes)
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
            resuming = self.state.get("cursor") is not None
            self.ctx.warc_info["maruvan-robots-policy"] = self.robots_policy
            self.ctx.start_warc("web/archive", prefix="maruvan")
            if resuming:
                self.ctx.events.emit(
                    "log",
                    level="info",
                    message=f"resuming: {self.state.count('messages')} messages saved",
                )
            else:
                await self._start()
            while (cursor := self.state.get("cursor")) and not self.state.get("stopped_by"):
                await self._page(package, cursor)
            return self._finish(package)
        finally:
            self.state.close()

    async def _start(self) -> None:
        ref = self.ref
        if self.robots_policy != "ignore":
            robots = await self.fetch_text(f"{ref.origin}/robots.txt", "requisite")
            if robots is not None and robots.status == 200:
                parser = RobotFileParser()
                parser.parse(robots.body.decode("utf-8", errors="replace").splitlines())
                if not parser.can_fetch(ROBOTS_AGENT, ref.feed_url):
                    raise UsageError(
                        f"robots.txt disallows {ref.feed_url}; "
                        "set network.robots_policy: ignore to save it anyway (ADR-0006)"
                    )
        page = await self.fetch_text(ref.page_url, "page")
        if page is None:
            raise self._no_answer(ref.page_url)
        if page.status == 404:
            raise Unavailable(f"no channel {ref.name!r}: {ref.page_url} is not found")
        channel = {"username": ref.name, "url": ref.public_url, "captured_at": utc_now()}
        if page.status == 200:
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
        if isinstance(self.failure, Unreachable):
            # the server does not answer at all: nothing to save (exit code 8)
            return Unreachable(f"{self.failure}; nothing was saved")
        reason = f": {describe_error(self.failure)}" if self.failure else ""
        return MaruvanError(f"{url} does not answer{reason}")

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
            if status == 429:
                raise Blocked(f"Telegram limits requests (HTTP 429 for {cursor}); retry later")
            if not self.state.count("messages"):
                if page is None:
                    raise self._no_answer(cursor)
                raise MaruvanError(f"the web preview {cursor} does not answer (HTTP {status})")
            self.state.put("stopped_by", f"http_{status}")
            return
        feed = parse_feed(page.body.decode("utf-8", errors="replace"), page.url)
        first = self.state.get("newest_id") is None
        if first:
            if not feed.messages:
                raise AccessDenied(
                    f"{self.ref.feed_url} shows no messages: the channel is private or has the "
                    "web preview turned off; telegram.channel.mtproto needs an account"
                )
            channel = self.state.get("channel")
            channel["preview"] = feed.channel
            self.state.put("channel", channel)
            self.state.put("newest_id", feed.messages[-1]["id"])
        self._add_page(page, feed.channel.get("title") or self.ref.name)
        saved = self._save_messages(feed.messages)
        if self.opts.download_media:
            for message in saved:
                await self._download_media(package, message)
        media = {str(item["url"]) for m in feed.messages for item in m.get("media") or []}
        await self._requisites(page, media)
        reached = self._reached_start(feed.messages)
        next_cursor = self.ref.before_url(feed.before) if feed.before and not reached else None
        if next_cursor == cursor:
            next_cursor = None  # no way further back
        self.state.put("cursor", next_cursor)
        total = self.state.count("messages")
        if self.opts.max_messages and total >= self.opts.max_messages and next_cursor:
            self.state.put("stopped_by", "max_messages")
        self.ctx.events.progress(
            "telegram",
            done=total,
            total=self.state.get("newest_id"),
            bytes_=self.bytes,
            current=cursor,
        )

    def _in_period(self, message: dict[str, Any]) -> bool:
        day = _day(message.get("date"))
        if day is None:
            return True
        if self.opts.date_to and day > self.opts.date_to:
            return False
        return not (self.opts.date_from and day < self.opts.date_from)

    def _reached_start(self, messages: list[dict[str, Any]]) -> bool:
        """The page goes back before ``date_from``: older pages are not needed."""
        if not self.opts.date_from or not messages:
            return False
        oldest = _day(messages[0].get("date"))
        return oldest is not None and oldest < self.opts.date_from

    def _save_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        saved = []
        total = self.state.count("messages")
        for message in sorted(messages, key=lambda m: -int(m["id"])):  # newest first
            if self.opts.max_messages and total >= self.opts.max_messages:
                break
            if not self._in_period(message):
                continue
            inserted = self.state.db.execute(
                "INSERT OR IGNORE INTO messages (id, data) VALUES (?, ?)",
                (message["id"], json.dumps(message, ensure_ascii=False)),
            ).rowcount
            if inserted:
                saved.append(message)
                total += 1
        return saved

    async def _download_media(self, package: PackageWriter, message: dict[str, Any]) -> None:
        for n, item in enumerate(message.get("media") or [], 1):
            url = str(item["url"])
            known = self.state.db.execute("SELECT 1 FROM media WHERE url = ?", (url,)).fetchone()
            if known:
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
                        sha256, size = store_body(captured, package.path(relpath))
                        package.register(relpath, "file", captured.mime or None)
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
        seen: set[str] = set()
        while queue:
            url = queue.pop(0)
            if url in seen or not url.startswith(("http://", "https://")):
                continue
            seen.add(url)
            if self.fetched(url):
                continue
            if url in media:
                # media of saved messages are already in WARC; the rest are not fetched for
                # the web copy either: videos of a whole page are large (catalog 1.5)
                reason = "message_not_saved" if self.opts.download_media else "download_media"
                self.skip(url, reason, page.url)
                continue
            result = await self.fetch(url, "requisite", page.url, MAX_REQUISITE_BYTES)
            if result is None:
                continue
            captured, _ = result
            try:
                if captured.status == 200 and captured.mime == "text/css":
                    css = captured.body_path.read_bytes().decode("utf-8", errors="replace")
                    queue.extend(parse_css(css, captured.url))  # fonts and images of styles
            finally:
                captured.body_path.unlink(missing_ok=True)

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
        written = index.write(
            title=channel.get("title") or f"@{self.ref.name}", main_page=self.ref.feed_url
        )
        roles = {"pages.jsonl": "pages", "index.cdxj": "cdxj"}
        for path in written:
            package.register(path.relative_to(package.data).as_posix(), roles.get(path.name, "raw"))
        for path in logs:
            package.register(path.relative_to(package.data).as_posix(), "log")

        entities = self._entities(channel, messages, media_rows)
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
        notes = []
        if stopped_by == "max_messages":
            notes.append(
                f"stopped at max_messages ({self.opts.max_messages}); older messages are left"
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
        return RunOutput(
            entities=entities,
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

    def _entities(
        self,
        channel: dict[str, Any],
        messages: list[dict[str, Any]],
        media_rows: dict[tuple[int, int], dict[str, Any]],
    ) -> list[dict[str, Any]]:
        capture = self.ctx.capture_id
        preview = channel.get("preview") or {}

        def entity(kind: str, native_id: str, **fields: Any) -> dict[str, Any]:
            body = {
                "id": new_id("ent"),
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

        channel_entity = entity(
            "channel",
            self.ref.name,
            url=self.ref.public_url,
            title=channel.get("title") or preview.get("title"),
            text=channel.get("description") or preview.get("description"),
            extra={
                "username": self.ref.name,
                "subscribers": channel.get("subscribers") or preview.get("subscribers_approx"),
                "counters": preview.get("counters") or {},
                "verified": bool(channel.get("verified") or preview.get("verified")),
                "photo": channel.get("photo") or preview.get("photo"),
            },
            raw_ref={"capture_id": capture, "artifact": f"data/{RAW_DIR}/channel.json"},
        )
        result = [channel_entity]
        by_id: dict[int, str] = {}
        for line, message in enumerate(messages, 1):
            message_id = new_id("ent")
            by_id[int(message["id"])] = message_id
            attachments = []
            for n, item in enumerate(message.get("media") or [], 1):
                row = media_rows.get((int(message["id"]), n))
                if row is None or row["state"] not in ("saved", "truncated"):
                    continue
                media_entity = entity(
                    "media",
                    f"{self.ref.name}/{message['id']}/{n}",
                    url=mask_url(str(item["url"])),
                    parent_id=message_id,
                    file={
                        "path": row["path"],
                        "size": row["size"],
                        "mime": row.get("mime"),
                        "sha256": row["sha256"],
                    },
                    extra={"type": item["type"], "truncated": row["state"] == "truncated"},
                    raw_ref={
                        "capture_id": capture,
                        "artifact": row["warc"],
                        "locator": f"offset:{row['offset']}",
                    },
                )
                result.append(media_entity)
                attachments.append({"entity_id": media_entity["id"], "role": item["type"]})
            reply = message.get("reply_to") or {}
            extra = {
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
            }
            body = entity(
                "message",
                f"{self.ref.name}/{message['id']}",
                url=message["url"],
                parent_id=channel_entity["id"],
                reply_to_id=by_id.get(int(reply["id"])) if reply.get("id") else None,
                author={
                    "native_id": self.ref.name,
                    "name": message.get("signature") or message.get("author"),
                },
                created_at=message.get("date"),
                text=str(message.get("text") or "")[:MAX_TEXT] or None,
                content_html=message.get("html") or None,
                attachments=attachments,
                metrics={"views": message["views_count"]} if message.get("views_count") else {},
                extra=extra,
                raw_ref={
                    "capture_id": capture,
                    "artifact": f"data/{RAW_DIR}/messages.jsonl",
                    "locator": f"line:{line}",
                },
            )
            body["id"] = message_id
            result.append(body)
        return result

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
