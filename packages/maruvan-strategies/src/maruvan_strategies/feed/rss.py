"""Strategy ``feed.rss``: an RSS or Atom feed or a podcast (catalog 2, ADR-0058).

The pages of the feed are read first, the newest one and then those that it names as older
(RFC 5005), and after them the files that the entries attach. Every answer is an HTTP exchange
in ``data/api/feed-*.warc.gz``; a page is also a file in ``data/raw/feed/``, and an attached file
is in ``data/files/`` (FR-REC-04 decides). The entities are made from ``raw/feed/`` at the end,
by the code that the normalizer uses (:mod:`.entities`).

State lives in ``.tmp/feed.sqlite``: an interrupted capture does not ask for the pages and the
files again that it has.
"""

from __future__ import annotations

import json
import mimetypes
import sqlite3
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar
from urllib.parse import urlsplit

from pydantic import BaseModel, ByteSize, ConfigDict, Field, field_validator

from maruvan_core.addresses import is_internal, names_internal
from maruvan_core.checked import GONE
from maruvan_core.context import JobContext
from maruvan_core.errors import (
    ConnectionLost,
    InternalAddress,
    MaruvanError,
    StorageUnavailable,
    Unavailable,
    Unreachable,
)
from maruvan_core.http import REDIRECT_STATUSES, REFUSALS, Captured, error_class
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
from maruvan_core.warc import mask_headers, mask_url

from ..file_http import filename_from, given_name, mime_of, safe_filename
from ..filetypes import HTML_TYPES, TypeFilter, check_rule
from ..formats import FEED_FORMATS, extra_schema
from ..listed import MAX_LOST, present
from ..payload import PayloadPolicy, choose_policy
from ..saved_files import numbered_names
from ..web_site_http import decoded_body
from .document import Document, Entry, Medium, NotAFeed, parse_feed
from .entities import FeedEntities, Key, Saved
from .pages import MEDIA, PAGE_MIME, PAGES, Reading, page_file
from .unchanged import Earlier, line_of

DEFAULT_RPS = 2.0
MAX_REDIRECTS = 10
"""The files of podcasts go through several counters before they come."""
MAX_PAGE_BYTES = 50_000_000
ESTIMATE_PAGES = 3
"""Pages a dry run reads: the estimate of a longer feed is a lower bound."""
SKIPPED_LOG_HEADER = ("url", "reason")
NOT_MODIFIED = 304
ABSENT = (404, 410)


class FeedRssOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    older_pages: bool = Field(
        default=True,
        description=(
            "Read the older pages that the feed names (RFC 5005), not only the newest entries."
        ),
    )
    max_entries: int | None = Field(
        default=None, ge=1, description="Stop after this many entries, the newest first."
    )
    enclosures: bool = Field(
        default=True,
        description=(
            "Save the files that the feed attaches: episodes of a podcast, pictures, documents."
        ),
    )
    skip_types: list[str] = Field(
        default_factory=list,
        description="Categories, MIME types or extensions of attached files to skip (FR-CRW-07).",
    )
    accept_types: list[str] = Field(
        default_factory=list,
        description="When set, only attached files of these types are saved (FR-CRW-07).",
    )
    max_file_bytes: ByteSize | None = Field(
        default=None, description="Skip attached files larger than this."
    )
    max_total_bytes: ByteSize | None = Field(
        default=None, description="Stop after saving this many bytes of attached files."
    )
    payload_policy: PayloadPolicy = Field(
        default="auto",
        description=(
            "Where the bodies of attached files go: files/ and WARC (both), only one of them, or "
            "auto: both up to payload_threshold, files-only above it and for a file that an "
            "earlier capture has too (FR-REC-04, FR-STO-07)."
        ),
    )
    payload_threshold: ByteSize = Field(default=ByteSize(20_000_000))

    @field_validator("skip_types", "accept_types")
    @classmethod
    def _types(cls, value: list[str]) -> list[str]:
        return [check_rule(rule) for rule in value]


class FeedRss:
    id: ClassVar[str] = "feed.rss"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Лента RSS или Atom, подкаст",
        "en": "RSS or Atom feed, podcast",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Записи ленты RSS или Atom с текстом, авторами и рубриками, выпуски подкаста и "
            "другие вложения: лента и файлы в WARC, старые страницы ленты, если она их "
            "называет, продолжение после остановки"
        ),
        "en": (
            "The entries of an RSS or Atom feed with their text, authors and categories, the "
            "episodes of a podcast and other attached files: the feed and the files in WARC, "
            "older pages when the feed names them, resume after a stop"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Сохраняет выпуски подкаста и другие вложения",
            "Инкрементальный снимок скачивает только новые файлы",
        ),
        "en": (
            "Saves the episodes of a podcast and other attached files",
            "An incremental capture downloads only new files",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Лента обычно содержит только последние записи",
            "Страницы записей не сохраняются, если в ленте лишь начало текста",
        ),
        "en": (
            "A feed usually has only the latest entries",
            "The pages of the entries are not saved when the feed has only the beginning of a text",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"feed"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {"incremental", "resumable", "warc_output"}
    )
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:client_cert"})
    adjustable_options: ClassVar[frozenset[str]] = frozenset({"max_entries", "max_total_bytes"})
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"channel", "media", "post", "taxonomy"}),
        platform="feed",
        extra_schema=extra_schema("feed.rss"),
        formats=FEED_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = FeedRssOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type.partition(".")[0] != "feed":
            return Assessment(applicable=False)
        estimate = dict(candidate.estimate)
        if isinstance(files := estimate.get("files"), int):
            estimate["requests"] = files + 1
        return Assessment(
            applicable=True,
            rating=Rating(completeness=0.8, speed=0.9, reliability=0.9),
            estimate=estimate,
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = FeedRssOptions.model_validate(options.model_dump())
        types = TypeFilter(opts.skip_types, opts.accept_types)
        client = FeedClient(ctx)
        reading = Reading(opts.max_entries)
        media: dict[str, Medium] = {}
        url: str | None = candidate.canonical_url
        while url is not None and reading.pages < ESTIMATE_PAGES:
            answer = await client.get(url, max_bytes=MAX_PAGE_BYTES)
            try:
                body = decoded_body(answer)
            finally:
                answer.body_path.unlink(missing_ok=True)
            if answer.status != 200:
                if reading.pages:
                    break
                raise client.failure(url, answer.status)
            document = _parsed(body, answer.header("content-type"), mask_url(answer.url), url)
            for entry in reading.add(url, document):
                media.update((medium.key, medium) for medium in entry.media)
            if document.image is not None and reading.pages == 1:
                media[document.image.key] = document.image
            url = reading.next_page if opts.older_pages else None
        skipped: Counter[str] = Counter()
        wanted = []
        for medium in media.values():
            reason = skip_reason(medium, opts, types)
            if reason:
                skipped[reason] += 1
            else:
                wanted.append(medium)
        sizes = [medium.size for medium in wanted if medium.size is not None]
        unknown = len(wanted) - len(sizes)
        warnings = []
        if url is not None:
            warnings.append(
                f"the feed has more than {reading.entries} entries: the estimate covers only the "
                f"{reading.pages} pages read"
            )
        if unknown:
            warnings.append(f"the feed does not give the size of {unknown} files")
        if opts.max_total_bytes is not None and sum(sizes) > opts.max_total_bytes:
            warnings.append(f"the run stops after max_total_bytes ({opts.max_total_bytes} bytes)")
        whole = url is None
        return {
            "feed": {"pages_read": reading.pages, "complete": whole},
            "estimate": {
                "posts": reading.entries if whole else None,
                "files": len(wanted) if whole else None,
                "bytes": sum(sizes) if whole and not unknown else None,
                "posts_at_least": reading.entries,
                "files_at_least": len(wanted),
                "bytes_at_least": sum(sizes),
                "requests": len(wanted) + reading.pages if whole else None,
            },
            "skipped": [
                {"reason": reason, "count": count} for reason, count in sorted(skipped.items())
            ],
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = FeedRssOptions.model_validate(options.model_dump())
        package = ctx.require_package()
        ctx.start_warc("api", prefix="feed")
        state = FeedState(package.tmp / "feed.sqlite")
        try:
            return await FeedCapture(ctx, opts, state, package).run(candidate.canonical_url)
        finally:
            state.close()


def skip_reason(medium: Medium, opts: FeedRssOptions, types: TypeFilter) -> str | None:
    """Why a file is not asked for, by what the feed says of it. The run and the dry run both
    use it."""
    if not opts.enclosures:
        return "enclosures"
    kind = (medium.type or ("image/*" if medium.picture else "")).partition("/")[0]
    reason = types.by_url(medium.url, kind or None)
    if reason is None and medium.type and not medium.type.endswith("/*"):
        reason = types.by_mime(medium.type, medium.url)
    if reason:
        return reason
    limit = opts.max_file_bytes
    if limit is not None and medium.size is not None and medium.size > limit:
        return "max_file_bytes"
    return None


def _parsed(body: bytes, content_type: str | None, base: str, url: str) -> Document:
    try:
        return parse_feed(body, content_type, base)
    except NotAFeed as exc:
        raise Unavailable(f"no RSS or Atom feed at {mask_url(url)}: {exc}") from None


class FeedState:
    """Durable state of a capture: the saved pages and what became of every file."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS pages (n INTEGER PRIMARY KEY, page TEXT)",
        "CREATE TABLE IF NOT EXISTS media (id INTEGER PRIMARY KEY, key TEXT UNIQUE, url TEXT,"
        " picture INTEGER, parent TEXT, state TEXT, saved TEXT)",
        "CREATE INDEX IF NOT EXISTS media_state ON media (state)",
    )

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        for statement in self.SCHEMA:
            self.db.execute(statement)

    def close(self) -> None:
        self.db.close()

    def meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    def pages(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT page FROM pages ORDER BY n")
        return [json.loads(page) for (page,) in rows]

    def add_page(self, page: dict[str, Any]) -> None:
        self.db.execute("INSERT INTO pages (page) VALUES (?)", (json.dumps(page),))

    def add(self, url: str, picture: bool, parent: Key, saved: Saved) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO media (key, url, picture, parent, state, saved) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (saved.url, url, picture, json.dumps(parent), saved.state, json.dumps(saved.line())),
        )

    def knows(self, key: str) -> bool:
        return self.db.execute("SELECT 1 FROM media WHERE key = ?", (key,)).fetchone() is not None

    def set(self, saved: Saved) -> None:
        self.db.execute(
            "UPDATE media SET state = ?, saved = ? WHERE key = ?",
            (saved.state, json.dumps(saved.line()), saved.url),
        )

    def next(self) -> Item | None:
        row = self.db.execute(
            "SELECT url, picture, saved FROM media WHERE state = 'queued' ORDER BY id LIMIT 1"
        ).fetchone()
        return None if row is None else Item(row[0], bool(row[1]), Saved.read(json.loads(row[2])))

    def media(self) -> Iterator[tuple[Saved, Key]]:
        for saved, parent in self.db.execute("SELECT saved, parent FROM media ORDER BY id"):
            kind, native_id = json.loads(parent)
            yield Saved.read(json.loads(saved)), (kind, native_id)


@dataclass(frozen=True)
class Item:
    """A file to download."""

    url: str
    picture: bool
    saved: Saved

    @property
    def host(self) -> str:
        return urlsplit(self.url).netloc.lower()

    @property
    def medium(self) -> Medium:
        return Medium(self.url, self.saved.type, self.saved.size, picture=self.picture)


class FeedClient:
    """Requests for pages and files: paced, redirects followed, exchanges recorded."""

    def __init__(self, ctx: JobContext) -> None:
        self.ctx = ctx
        rps = float(ctx.network.get("per_host_rps") or DEFAULT_RPS)
        self.interval = 1.0 / rps if rps > 0 else 0.0
        self.inside: bool | None = None
        """Whether the feed itself is in the network of the user; ``None``: not known. Only
        such a feed may lead there (FR-CRW-02)."""
        self.first = True

    async def turn(self, url: str) -> None:
        """The turn of the host of ``url``, shared with all of Maruvan (FR-NET-15)."""
        await self.ctx.pace(url, self.interval)

    def failure(self, url: str, status: int) -> MaruvanError:
        """The error of a feed that did not come."""
        if status == 401 or status in REFUSALS:
            return self.ctx.http.refusal(url, status)
        if status in ABSENT:
            return Unavailable(f"HTTP {status} for {mask_url(url)}: there is no feed")
        return MaruvanError(f"HTTP {status} for {mask_url(url)}")

    def record(self, captured: Captured) -> dict[str, str]:
        recorder = self.ctx.recorder
        assert recorder is not None
        with captured.body_path.open("rb") as payload:
            return recorder.write_exchange(
                method=captured.method,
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

    def record_outside(self, captured: Captured, path: str) -> dict[str, str]:
        """An answer whose body is only in ``data/<path>`` (FR-REC-04)."""
        recorder = self.ctx.recorder
        assert recorder is not None
        ids = recorder.write_request_and_metadata(
            method=captured.method,
            url=captured.url,
            request_headers=captured.request_headers,
            fields={
                "response-status": f"{captured.status} {captured.reason}",
                **{
                    f"response-header-{name.lower()}": value
                    for name, value in mask_headers(
                        captured.response_headers, recorder.masked_headers
                    )
                },
                "payload-sha256": captured.sha256,
                **({"server-ip-address": captured.ip} if captured.ip else {}),
                "payload-length": captured.size,
                "payload-stored-at": f"data/{path}",
            },
        )
        return {"response": ids["metadata"], "file": ids["file"]}

    async def get(self, url: str, **options: Any) -> Captured:
        """GET following redirects; they are recorded, the last answer is not yet. The first
        request of all goes to the address that the user gave."""
        target = url
        for _ in range(MAX_REDIRECTS + 1):
            by_name = names_internal(urlsplit(target).hostname or "")
            if self.first:
                self.first, self.inside = False, by_name or None
            elif by_name and not self.inside:
                raise InternalAddress("the address is of this computer or of its network")
            await self.turn(target)
            # a name shows its address only when it is connected to
            captured = await self.ctx.http.capture(
                target, internal=self.inside is not False, **options
            )
            if self.inside is None and captured.ip:
                self.inside = is_internal(captured.ip)
            location = captured.location
            if captured.status not in REDIRECT_STATUSES or not location:
                return captured
            if self.ctx.recorder is not None:  # a dry run has none
                self.record(captured)
            captured.body_path.unlink(missing_ok=True)
            target = location
        raise Unavailable(f"too many redirects starting at {mask_url(url)}")


class FeedCapture:
    """One run of the strategy."""

    def __init__(
        self, ctx: JobContext, opts: FeedRssOptions, state: FeedState, package: PackageWriter
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        self.state = state
        self.package = package
        self.client = FeedClient(ctx)
        self.types = TypeFilter(opts.skip_types, opts.accept_types)
        self.earlier = Earlier(ctx)
        self.reading = Reading(opts.max_entries)
        self.problems: list[str] = []
        """What makes the feed itself partial."""
        self.unread: list[dict[str, Any]] = []
        """Pages that did not come, for ``pages.jsonl``."""
        self.url = ""
        self.answered: set[str] = set()
        """Hosts that gave an answer in this run."""
        self.given_up: dict[str, str] = {}
        """Hosts that are not asked any more, and why."""
        self.lost: list[Item] = []
        """The files in a row whose answers broke off."""
        self.names = {_folded(path) for path in self.earlier.paths}
        self.saved_files = self.saved_bytes = 0
        for saved, _ in state.media():
            if saved.state == "saved":
                self._count(saved)

    async def run(self, url: str) -> RunOutput:
        self.url = url
        inside = self.state.meta("inside")
        if inside is not None:  # of a run that read a page
            self.client.first, self.client.inside = False, json.loads(inside)
        for page in self.state.pages():
            self._take(page, self._document(page))
        target = url if not self.reading.pages else self._older()
        while target is not None:
            if not await self._page(target):
                break
            target = self._older()
        stop = await self._files()
        if stop is None and self.reading.full:
            stop = "max_entries"
        return self._output(stop)

    # --- the pages --------------------------------------------------------------------------

    def _older(self) -> str | None:
        return self.reading.next_page if self.opts.older_pages else None

    async def _page(self, url: str) -> bool:
        """Read a page. ``False``: an older one did not come, the feed ends here."""
        first, host = not self.reading.pages, urlsplit(url).netloc.lower()
        try:
            captured = await self.client.get(url, max_bytes=MAX_PAGE_BYTES)
        except StorageUnavailable:
            raise
        except MaruvanError as exc:
            lost = isinstance(exc, (ConnectionLost, Unreachable))
            if first or (lost and await self._is_trouble(host)):
                raise
            return self._stop_reading(url, error_class(exc), str(exc))
        self.answered.add(host)
        if first:
            self.state.set_meta("inside", json.dumps(self.client.inside))
        try:
            ids = self.client.record(captured)
            body = decoded_body(captured)
        finally:
            captured.body_path.unlink(missing_ok=True)
        if captured.status != 200:
            failure = self.client.failure(url, captured.status)
            if first:
                raise failure
            return self._stop_reading(url, f"http_{captured.status}", str(failure))
        content_type = captured.header("content-type")
        base = mask_url(captured.url)  # as the normalizer will have it
        try:
            document = _parsed(body, content_type, base, url)
        except Unavailable as exc:
            if first:
                raise
            return self._stop_reading(url, "not_a_feed", str(exc))
        if captured.truncated:
            document.problem = f"the answer was cut ({captured.truncated})"
        name = page_file(self.reading.pages + 1)
        self.package.save_file(name, [body])
        self.package.register(name, "raw", PAGE_MIME)
        page = {
            "url": mask_url(url),
            "address": url,
            "base": base,
            "status": captured.status,
            "content_type": content_type,
            "file": name,
            "warc_file": ids["file"],
            "record": ids["response"],
            **({"problem": document.problem} if document.problem else {}),
        }
        self.state.add_page(page)
        self._take(page, document)
        return True

    def _stop_reading(self, url: str, reason: str, message: str) -> bool:
        self.unread.append({"url": mask_url(url), "reason": reason})
        self.problems.append("an older page of the feed did not come")
        self.ctx.events.warning(f"{message}; the entries before this page are not saved")
        return False

    def _document(self, page: dict[str, Any]) -> Document:
        data = self.package.path(page["file"]).read_bytes()
        return parse_feed(data, page.get("content_type"), page["base"])

    def _take(self, page: dict[str, Any], document: Document) -> None:
        entries = self.reading.add(page["address"], document)
        if document.image is not None and self.reading.pages == 1:
            self._queue(document.image, ("channel", mask_url(page["address"])))
        for entry in entries:
            for medium in entry.media:
                created = None if medium.picture else entry.created_at
                self._queue(medium, ("post", entry.native_id), created)
        if page.get("problem"):
            self.problems.append("the feed is damaged, its last entries are lost")
            self.ctx.events.warning(
                f"{page['url']}: {page['problem']}; only the entries before this place are saved"
            )
        self.ctx.events.progress(
            "list",
            done=self.reading.pages,
            current=page["url"],
            message=f"{len(entries)} entries",
        )

    # --- the files --------------------------------------------------------------------------

    def _queue(self, medium: Medium, parent: Key, created_at: str | None = None) -> None:
        if self.state.knows(medium.key):
            return
        saved = Saved(
            *(medium.key, "queued", medium.type, medium.size, medium.title), created_at=created_at
        )
        reason = skip_reason(medium, self.opts, self.types)
        earlier = self.earlier.file(medium)
        if reason is not None:
            saved = saved.but("skipped", reason=reason)
        elif earlier is not None and earlier.proved_by(medium):
            saved = earlier.same(saved)
        self.state.add(medium.url, medium.picture, parent, saved)

    async def _files(self) -> str | None:
        """Download the files; the option that stopped it, if one did."""
        while (item := self.state.next()) is not None:
            limit = self.opts.max_total_bytes
            if limit is not None and self.saved_bytes >= limit:
                return "max_total_bytes"
            reason = self.given_up.get(item.host)
            if reason is not None:
                self.state.set(item.saved.but("failed", reason=reason))
                continue
            try:
                await self._download(item)
            except StorageUnavailable:
                raise
            except InternalAddress as exc:
                self.ctx.events.warning(f"{item.saved.url}: {exc}; not saved")
                self.state.set(item.saved.but("skipped", reason="internal_address"))
            except (ConnectionLost, Unreachable) as exc:
                await self._lose(item, exc)
            except MaruvanError as exc:
                self._fail(item, error_class(exc), str(exc))
        return None

    async def _is_trouble(self, host: str) -> bool:
        """Whether an answer that did not come is a matter of the connection, which the same
        command may find better: the host answered before in this run, or nobody answers. A
        resumed run may have asked nobody else yet, so the feed is asked then."""
        if host in self.answered:
            return True
        if not self.answered:
            try:
                await self.ctx.http.head(self.url)
            except MaruvanError:
                return True
            self.answered.add(urlsplit(self.url).netloc.lower())
        return host in self.answered

    async def _lose(self, item: Item, exc: ConnectionLost | Unreachable) -> None:
        """Leave out a file that did not come. A host that never answers is given up: old
        episodes are often at a place that is gone. One that answered before and does so no
        more, or ``MAX_LOST`` answers in a row that broke off, are a matter of the connection:
        the files go back to the queue and the run ends, to go on with the same command."""
        self.lost.append(item)
        down = isinstance(exc, Unreachable)
        if (down or len(self.lost) >= MAX_LOST) and await self._is_trouble(item.host):
            for one in self.lost:
                self.state.set(one.saved)
            raise exc
        if down or [one.host for one in self.lost].count(item.host) >= MAX_LOST:
            self.given_up[item.host] = error_class(exc)
        self._fail(item, error_class(exc), str(exc))

    def _fail(self, item: Item, reason: str, message: str) -> None:
        self.state.set(item.saved.but("failed", reason=reason))
        self.ctx.events.warning(f"{message}; the file is not saved")

    async def _download(self, item: Item) -> None:
        earlier = self.earlier.file(item.medium)
        condition = earlier.condition if earlier is not None else {}
        limit = self.opts.max_file_bytes
        captured = await self.client.get(
            item.url,
            check=lambda answer: self._refused(item, answer),
            max_bytes=None if limit is None else int(limit),
            headers=condition or None,
        )
        try:
            self.answered |= {item.host, urlsplit(captured.url).netloc.lower()}
            self.lost.clear()
            self._judge(item, captured, conditional=bool(condition))
        finally:
            captured.body_path.unlink(missing_ok=True)

    def _refused(self, item: Item, answer: Captured) -> str | None:
        """Why the body of an answer is not read."""
        if answer.status != 200:
            return None
        length, limit = answer.header("content-length") or "", self.opts.max_file_bytes
        if limit is not None and length.isdigit() and int(length) > limit:
            return "max_file_bytes"
        expected = item.saved.type or ("image/*" if item.picture else "")
        if answer.mime in HTML_TYPES and expected.startswith(("audio/", "video/", "image/")):
            return "html_page"  # of a login, or of who has the address now
        return self.types.by_mime(answer.mime, item.url) if answer.mime else None

    def _judge(self, item: Item, captured: Captured, *, conditional: bool) -> None:
        saved, status = item.saved, captured.status
        reason = captured.rejected
        if reason is None and status == 200 and captured.truncated:
            limited = captured.truncated == "length"
            reason = "max_file_bytes" if limited else f"truncated_{captured.truncated}"
        if status == NOT_MODIFIED and conditional:
            self.client.record(captured)
            earlier = self.earlier.file(item.medium)
            assert earlier is not None
            self.state.set(earlier.same(saved))
        elif status in ABSENT:
            self.client.record(captured)
            self.state.set(saved.but("gone", reason=f"http_{status}"))
            self.ctx.events.warning(f"HTTP {status} for {saved.url}: the file is not there")
        elif status != 200:
            self.client.record(captured)
            if status == 429:
                self.given_up[item.host] = f"http_{status}"  # it asked not to go on
            self._fail(item, f"http_{status}", f"HTTP {status} for {saved.url}")
        elif reason in ("html_page", "truncated_time"):
            self._fail(item, reason, f"{saved.url}: {reason}")
        elif reason is not None:
            self.state.set(saved.but("skipped", reason=reason))
        else:
            self._save(item, captured)

    def _save(self, item: Item, captured: Captured) -> None:
        mime = mime_of(captured.header("content-type"))
        name = _name(item.url, captured, mime)
        policy = choose_policy(
            self.package,
            self.opts.payload_policy,
            self.opts.payload_threshold,
            captured.size,
            captured.sha256,
        )
        path = None
        if policy != "warc-only":
            path = next(
                path for path in numbered_names(f"files/{name}") if _folded(path) not in self.names
            )
            self.package.save_file(path, captured.body_path)
            self.package.register(path, "file", mime, sha256=captured.sha256)
        if policy == "files-only":
            ids = self.client.record_outside(captured, str(path))
        else:
            ids = self.client.record(captured)
        saved = item.saved.but(
            "saved",
            path=path,
            name=name,
            bytes=captured.size,
            mime=mime,
            sha256=captured.sha256,
            etag=captured.header("etag"),
            last_modified=captured.header("last-modified"),
            warc_file=ids["file"],
            record=ids["response"],
        )
        self.state.set(saved)
        self._count(saved)
        self.ctx.events.progress(
            "download", done=self.saved_files, bytes_=self.saved_bytes, current=saved.url
        )

    def _count(self, saved: Saved) -> None:
        self.saved_files += 1
        self.saved_bytes += saved.bytes or 0
        if saved.path is not None:
            self.names.add(_folded(saved.path))

    # --- the result -------------------------------------------------------------------------

    def _output(self, stop: str | None) -> RunOutput:
        pages = self.state.pages()
        media = list(self.state.media())
        self._write_raw(pages, media)
        states: Counter[str] = Counter(saved.state for saved, _ in media)
        reasons: Counter[str] = Counter()
        for saved, _ in media:
            if saved.state in ("gone", "failed", "skipped"):
                failed = "failed:" if saved.state == "failed" else ""
                reasons[f"{failed}{saved.reason}"] += 1
        problems = list(dict.fromkeys(self.problems))
        if states["failed"]:
            problems.append(f"{states['failed']} of {len(media)} files were not saved")
        partial = bool(problems) or stop is not None
        coverage: dict[str, Any] = {
            "complete": not partial,
            "pages": self.reading.pages,
            "entries": self.reading.entries,
            "media": {"listed": len(media), **{k: states[k] for k in sorted(states) if states[k]}},
            "skipped": [{"reason": name, "count": n} for name, n in sorted(reasons.items())],
            # an entry that is not in the feed any more is not gone, so no area was checked; what
            # is known and was not saved has a line, unless the reading of the feed ended early
            "checked": None if self.problems or self.reading.full else [],
        }
        if stop is not None:
            coverage["stopped_by"] = stop
            coverage["files_left"] = states["queued"]
        capture = CaptureReader.running(self.ctx, mask_url(self.url))
        entities = FeedEntities(
            capture, {saved.url: saved for saved, _ in media}, self.earlier.leaves
        )
        return RunOutput(
            entities=self._entities(entities, pages),
            checked=self._lines(media),
            stats={
                "entities": entities.counts,  # filled while the runner writes them
                "files": self.saved_files,
                "bytes": self.saved_bytes,
                "errors": states["failed"] + len(self.problems),
            },
            coverage=coverage,
            status="partial" if partial else "complete",
            message="; ".join(problems) or None,
            robots_policy=None,
            parent_capture_id=self.ctx.previous.parent,
            mode=self.ctx.previous.mode,
        )

    def _entities(
        self, entities: FeedEntities, pages: list[dict[str, Any]]
    ) -> Iterator[dict[str, Any]]:
        reading = Reading(self.opts.max_entries)
        for page in pages:
            document = self._document(page)
            new: list[Entry] = reading.add(page["address"], document)
            yield from entities.page(reading.pages, document, new)

    def _lines(self, media: list[tuple[Saved, Key]]) -> Iterator[dict[str, Any]]:
        """Read after the entities were made: an entry that did not change is a line then."""
        for saved, parent in media:
            if saved.state == "same":
                yield line_of(saved, parent)
            elif saved.state == "gone":
                yield {
                    "kind": "media",
                    "native_id": saved.url,
                    "state": GONE,
                    "reason": str(saved.reason),
                }
            elif saved.state != "saved":
                reason = saved.reason or "max_total_bytes"
                why = f"failed:{reason}" if saved.state == "failed" else reason
                line = present("media", saved.url, why)
                yield {**line, "parent": {"kind": parent[0], "native_id": parent[1]}}
        yield from self.earlier.lines

    def _write_raw(self, pages: list[dict[str, Any]], media: list[tuple[Saved, Key]]) -> None:
        # the address as it was asked for may have a secret
        shown = [{key: one[key] for key in one if key != "address"} for one in pages]
        self._write_rows(PAGES, [*shown, *self.unread])
        self._write_rows(MEDIA, [saved.line() for saved, _ in media])
        skipped = [(saved.url, saved) for saved, _ in media if not saved.there]
        if skipped:
            name = "logs/skipped.tsv"
            with self.package.path(name).open("w", encoding="utf-8", newline="") as fh:
                fh.write("\t".join(SKIPPED_LOG_HEADER) + "\n")
                for url, saved in skipped:
                    fh.write(f"{url}\t{saved.state}:{saved.reason or ''}\n")
            self.package.register(name, "log", "text/tab-separated-values")

    def _write_rows(self, name: str, rows: list[dict[str, Any]]) -> None:
        lines = (json.dumps(row, ensure_ascii=False).encode() + b"\n" for row in rows)
        self.package.save_file(name, lines)
        self.package.register(name, "raw", "application/jsonl")


def _name(url: str, captured: Captured, mime: str | None) -> str:
    """The name of a file: the one that the server gives, or that of an address. Some addresses
    of counters have none, and the last address does."""
    disposition = captured.header("content-disposition")
    name = filename_from(url, disposition)
    if given_name(disposition) is None and not PurePosixPath(name).suffix:
        last = filename_from(captured.url, None)
        name = last if PurePosixPath(last).suffix else name
    if not PurePosixPath(name).suffix and mime:
        name = safe_filename(f"{name}{mimetypes.guess_extension(mime) or ''}")
    return name


def _folded(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold()


__all__ = ["FeedRss", "FeedRssOptions", "FeedState"]
