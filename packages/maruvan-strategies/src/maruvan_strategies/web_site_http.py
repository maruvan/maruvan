"""Strategy ``web.site.http``: website crawl into WARC without JavaScript (catalog, section 1.1)."""

from __future__ import annotations

import asyncio
import base64
import fnmatch
import json
import logging
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal
from urllib.parse import unquote, urldefrag, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx
from pydantic import BaseModel, ByteSize, ConfigDict, Field, field_validator

from maruvan_core.context import JobContext
from maruvan_core.errors import UsageError
from maruvan_core.http import Captured, describe_error
from maruvan_core.ids import new_id
from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput
from maruvan_core.web import WebIndex, index_entry, page_entry

from .encoding import css_encoding, decode, encode_url, html_encoding, normalize
from .htmlparse import parse_css, parse_html, parse_sitemap, robots_sitemaps
from .ignoresets import DEFAULT_SETS, IgnoreRules, available

log = logging.getLogger(__name__)

Scope = Literal["auto", "page", "prefix", "host", "domain"]
DEFAULT_STRIP = ["utm_*", "fbclid", "gclid", "yclid", "_openstat"]
MAX_URL_LENGTH = 2048
MAX_PATH_DEPTH = 20
MAX_CRAWL_DELAY = 30.0
CRAWL_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
CRAWL_RETRIES = 1
DEAD_HOST_FAILURES = 2
HTML_TYPES = ("text/html", "application/xhtml+xml")
ROBOTS_AGENT = "Maruvan"


class WebSiteHttpOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope = Field(
        default="auto", description="page, prefix, host, domain; auto follows the target scope"
    )
    seeds: list[str] = Field(default_factory=list, description="Additional start URLs.")
    include: list[str] = Field(
        default_factory=list, description="Regular expressions of URLs to keep."
    )
    exclude: list[str] = Field(
        default_factory=list, description="Regular expressions of URLs to skip."
    )
    max_depth: int = Field(
        default=0, ge=0, description="Link depth from the seeds; 0 means unlimited."
    )
    max_pages: int = Field(default=10_000, ge=1)
    max_bytes: ByteSize = Field(default=ByteSize(5_000_000_000))
    max_duration: str = Field(default="12h", pattern=r"^[0-9]+(s|m|h|d)$")
    max_file_bytes: ByteSize = Field(default=ByteSize(500_000_000))
    max_query_variants: int = Field(
        default=100, ge=1, description="Trap guard: query variants per path."
    )
    use_sitemaps: bool = True
    external_requisites: bool = True
    requisites_depth: int = Field(
        default=5,
        ge=0,
        le=20,
        description="Hops from a page to its requisites: CSS imports, fonts, frames (FR-CRW-02).",
    )
    max_redirects: int = Field(
        default=20, ge=0, le=100, description="Longest redirect chain (FR-CRW-01)."
    )
    remote_encoding: str = Field(
        default="auto",
        description="Encoding of HTML pages: auto, or a label such as windows-1251 (FR-CRW-03).",
    )
    ignore_sets: list[str] = Field(
        default=list(DEFAULT_SETS),
        description="Named sets of URL patterns to skip (FR-CRW-04); [] turns them off.",
    )
    strip_params: list[str] = Field(default_factory=lambda: list(DEFAULT_STRIP))
    save_disallowed_seeds: bool = Field(
        default=False, description="Save start URLs that robots.txt disallows (ADR-0006)."
    )
    concurrency: int = Field(default=4, ge=1, le=16)

    @field_validator("remote_encoding")
    @classmethod
    def _known_encoding(cls, value: str) -> str:
        if value != "auto" and normalize(value) is None:
            raise ValueError(f"unknown encoding {value!r}")
        return value

    @field_validator("ignore_sets")
    @classmethod
    def _known_sets(cls, value: list[str]) -> list[str]:
        unknown = sorted(set(value) - set(available()))
        if unknown:
            raise ValueError(f"unknown ignore sets {unknown}; available: {available()}")
        return value


class WebSiteHttp:
    id: ClassVar[str] = "web.site.http"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Веб-копия сайта (HTTP-обход)",
        "en": "Website copy (HTTP crawl)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": "Обход сайта без выполнения JavaScript с записью в WARC и раскладкой WACZ",
        "en": "Crawl a website without JavaScript into WARC with a WACZ layout",
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"website", "web.page"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"warc_output", "resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    Options: ClassVar[type[BaseModel]] = WebSiteHttpOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        score = {"website": 0.7, "web.page": 0.55}.get(candidate.resource_type, 0.5)
        pros = ["Сайт выглядит как в оригинале и открывается в просмотрщике веб-архивов"]
        cons = ["Не выполняет JavaScript: содержимое, которое строит скрипт, не сохранится"]
        if candidate.resource_type.startswith("website.") and candidate.resource_type != "website":
            cons.append("Для этой платформы может подойти стратегия через API")
        return Assessment(applicable=True, score=score, pros=pros, cons=cons)

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = WebSiteHttpOptions.model_validate(options.model_dump())
        crawl = Crawl(ctx, candidate, opts, dry_run=True)
        warnings: list[str] = []
        seed = crawl.seeds[0]
        robots = await crawl.robots_for(seed)
        if (
            crawl.robots_policy != "ignore"
            and robots is not None
            and not robots.can_fetch(ROBOTS_AGENT, seed)
        ):
            warnings.append(
                "robots.txt disallows the start URL (save_disallowed_seeds: true to save it)"
            )
        delay = crawl.crawl_delay(seed)
        if delay > MAX_CRAWL_DELAY:
            warnings.append(
                f"robots.txt asks for Crawl-delay {delay:.0f} s; "
                f"capped at {MAX_CRAWL_DELAY:.0f} s, the crawl will be slow"
            )
        elif delay > 0:
            warnings.append(
                f"robots.txt asks for Crawl-delay {delay:g} s: about {60 / delay:.0f} requests "
                "per minute to this host"
            )
        sitemap_urls = (
            await crawl.sitemap_urls(seed) if opts.use_sitemaps and crawl.scope != "page" else []
        )
        pages = min(len(sitemap_urls), opts.max_pages) if sitemap_urls else None
        if pages is None:
            warnings.append("page count is unknown: no sitemap")
        return {
            "url": seed,
            "scope": crawl.scope,
            "robots_policy": crawl.robots_policy,
            "estimate": {"pages": pages, "requests": None, "bytes": None},
            "limits": {"max_pages": opts.max_pages, "max_bytes": int(opts.max_bytes)},
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = WebSiteHttpOptions.model_validate(options.model_dump())
        crawl = Crawl(ctx, candidate, opts)
        return await crawl.run()


@dataclass
class Limits:
    max_pages: int
    max_bytes: int
    deadline: float
    stop_reason: str | None = None


class HostLimiter:
    """Per-host politeness: connection limit and minimal interval (FR-NET-05)."""

    def __init__(self, rps: float, connections: int) -> None:
        self.interval = 1.0 / rps if rps > 0 else 0.0
        self.connections = connections
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._next: dict[str, float] = {}
        self.delays: dict[str, float] = {}

    def semaphore(self, host: str) -> asyncio.Semaphore:
        return self._semaphores.setdefault(host, asyncio.Semaphore(self.connections))

    async def wait_turn(self, host: str) -> None:
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            interval = max(self.interval, self.delays.get(host, 0.0))
            now = time.monotonic()
            ready = self._next.get(host, now)
            if ready > now:
                await asyncio.sleep(ready - now)
            self._next[host] = max(ready, now) + interval


class Frontier:
    """Durable crawl state in SQLite (NFR-PERF-06, FR-JOB-06).

    Queue, index entries, pages, entities and payload digests survive ``kill -9``:
    the connection is in autocommit mode with WAL, so a new run continues the crawl.
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS urls (id INTEGER PRIMARY KEY, url TEXT UNIQUE, kind TEXT,"
        " depth INTEGER, via TEXT, state TEXT DEFAULT 'queued', reason TEXT,"
        " hops INTEGER DEFAULT 0, redirects INTEGER DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS seeds (url TEXT PRIMARY KEY)",
        "CREATE TABLE IF NOT EXISTS cdx (id INTEGER PRIMARY KEY, surt TEXT, ts TEXT, data TEXT)",
        "CREATE TABLE IF NOT EXISTS pages (id INTEGER PRIMARY KEY, data TEXT)",
        "CREATE TABLE IF NOT EXISTS entities (id INTEGER PRIMARY KEY, data TEXT)",
        "CREATE TABLE IF NOT EXISTS digests (digest TEXT PRIMARY KEY, url TEXT, date TEXT)",
        "CREATE TABLE IF NOT EXISTS results (id INTEGER PRIMARY KEY, url TEXT, kind TEXT,"
        " status INTEGER, bytes INTEGER, record_type TEXT)",
    )

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        for statement in self.SCHEMA:
            self.db.execute(statement)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(urls)")}
        for column in ("hops", "redirects"):
            if column not in columns:  # a frontier written by an earlier version
                self.db.execute(f"ALTER TABLE urls ADD COLUMN {column} INTEGER DEFAULT 0")
        self.resumed = bool(self.db.execute("SELECT COUNT(*) FROM urls").fetchone()[0])
        # URLs in flight when the previous run stopped are fetched again
        self.db.execute("UPDATE urls SET state = 'queued' WHERE state = 'active'")

    def add_cdx(self, entry: tuple[str, str, dict[str, str]]) -> None:
        key, ts, data = entry
        self.db.execute(
            "INSERT INTO cdx (surt, ts, data) VALUES (?, ?, ?)", (key, ts, json.dumps(data))
        )

    def add_page(self, page: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO pages (data) VALUES (?)", (json.dumps(page, ensure_ascii=False),)
        )

    def add_entity(self, entity: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO entities (data) VALUES (?)", (json.dumps(entity, ensure_ascii=False),)
        )

    def digest(self, digest: str) -> tuple[str, str] | None:
        row = self.db.execute(
            "SELECT url, date FROM digests WHERE digest = ?", (digest,)
        ).fetchone()
        return (row[0], row[1]) if row else None

    def add_digest(self, digest: str, url: str, date: str) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO digests (digest, url, date) VALUES (?, ?, ?)",
            (digest, url, date),
        )

    def add_result(self, url: str, kind: str, status: int, size: int, record_type: str) -> None:
        self.db.execute(
            "INSERT INTO results (url, kind, status, bytes, record_type) VALUES (?, ?, ?, ?, ?)",
            (url, kind, status, size, record_type),
        )

    def cdx_rows(self) -> list[tuple[str, str, dict[str, str]]]:
        rows = self.db.execute("SELECT surt, ts, data FROM cdx ORDER BY surt, ts, id")
        return [(key, ts, json.loads(data)) for key, ts, data in rows]

    def page_rows(self) -> list[dict[str, Any]]:
        return [json.loads(row[0]) for row in self.db.execute("SELECT data FROM pages ORDER BY id")]

    def entity_rows(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT data FROM entities ORDER BY id")
        return [json.loads(row[0]) for row in rows]

    def totals(self) -> Stats:
        stats = Stats()
        for kind, count, size in self.db.execute(
            "SELECT kind, COUNT(*), COALESCE(SUM(bytes), 0) FROM results GROUP BY kind"
        ):
            if kind == "page":
                stats.pages = int(count)
            elif kind == "requisite":
                stats.requisites = int(count)
            stats.bytes += int(size)
        stats.revisits = int(
            self.db.execute(
                "SELECT COUNT(*) FROM results WHERE record_type = 'revisit'"
            ).fetchone()[0]
        )
        stats.errors = int(
            self.db.execute("SELECT COUNT(*) FROM urls WHERE state = 'failed'").fetchone()[0]
        )
        for status, count in self.db.execute(
            "SELECT status, COUNT(*) FROM results GROUP BY status"
        ):
            stats.statuses[int(status)] = int(count)
        return stats

    def add(
        self,
        url: str,
        kind: str,
        depth: int,
        via: str | None,
        hops: int = 0,
        redirects: int = 0,
    ) -> bool:
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO urls (url, kind, depth, via, hops, redirects)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (url, kind, depth, via, hops, redirects),
        )
        return cursor.rowcount > 0

    def add_seed(self, url: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO seeds (url) VALUES (?)", (url,))

    def seed_rows(self) -> list[str]:
        return [str(row[0]) for row in self.db.execute("SELECT url FROM seeds")]

    def skip(self, url: str, kind: str, depth: int, via: str | None, reason: str) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO urls (url, kind, depth, via, state, reason)"
            " VALUES (?, ?, ?, ?, 'skipped', ?)",
            (url, kind, depth, via, reason),
        )

    def take(self) -> Item | None:
        row = self.db.execute(
            "SELECT id, url, kind, depth, hops, redirects FROM urls WHERE state = 'queued'"
            " ORDER BY kind = 'page', id LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        self.db.execute("UPDATE urls SET state = 'active' WHERE id = ?", (row[0],))
        return Item(row[1], row[2], int(row[3]), int(row[4] or 0), int(row[5] or 0))

    def done(self, url: str, state: str = "done", reason: str | None = None) -> None:
        self.db.execute("UPDATE urls SET state = ?, reason = ? WHERE url = ?", (state, reason, url))

    def queued(self) -> int:
        return int(
            self.db.execute("SELECT COUNT(*) FROM urls WHERE state = 'queued'").fetchone()[0]
        )

    def skipped(self) -> dict[str, int]:
        rows = self.db.execute(
            "SELECT reason, COUNT(*) FROM urls WHERE state = 'skipped' GROUP BY reason"
        )
        return {str(reason): int(count) for reason, count in rows}

    def close(self) -> None:
        self.db.close()


@dataclass(frozen=True)
class Item:
    """A queued URL: ``depth`` counts links from a seed, ``hops`` requisite steps from a page."""

    url: str
    kind: str
    depth: int
    hops: int = 0
    redirects: int = 0


@dataclass
class Stats:
    pages: int = 0
    requisites: int = 0
    revisits: int = 0
    errors: int = 0
    bytes: int = 0
    statuses: Counter[int] = field(default_factory=Counter)


class Crawl:
    def __init__(
        self,
        ctx: JobContext,
        candidate: ResourceCandidate,
        opts: WebSiteHttpOptions,
        *,
        dry_run: bool = False,
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        self.dry_run = dry_run
        network = ctx.network or {}
        self.robots_policy: str = network.get("robots_policy") or "pages"
        self.limiter = HostLimiter(
            float(network.get("per_host_rps") or 2.0), int(network.get("per_host_connections") or 2)
        )
        raw_seeds = [candidate.canonical_url, *opts.seeds]
        self.seeds: list[str] = [c for u in raw_seeds if (c := self.canonical(u)) is not None]
        if not self.seeds:
            raise UsageError("no valid start URL")
        self.scope = (
            opts.scope
            if opts.scope != "auto"
            else ("page" if candidate.scope == "page" else "host")
        )
        # start URLs, including targets of their redirects, define the scope (FR-CRW-01)
        self.seed_urls: set[str] = set()
        self.scope_netlocs: set[str] = set()
        self.prefixes: set[tuple[str, str]] = set()
        self.domains: set[str] = set()
        for seed in self.seeds:
            self._extend_scope(seed)
        self.ignore = IgnoreRules(opts.ignore_sets)
        self.ignore.compile(self.scope_netlocs)
        self.encoding = None if opts.remote_encoding == "auto" else opts.remote_encoding
        self.include = [re.compile(p) for p in opts.include]
        self.exclude = [re.compile(p) for p in opts.exclude]
        self._robots: dict[str, RobotFileParser | None] = {}
        self._robots_texts: dict[str, str] = {}
        self._active = 0
        self._host_failures: Counter[str] = Counter()
        self.dead_hosts: set[str] = set()
        self._failed: set[str] = set()
        self._variants: Counter[tuple[str, str]] = Counter()
        self.stats = Stats()

    # --- URL rules ---------------------------------------------------------------------

    def canonical(self, url: str) -> str | None:
        # percent escapes of the query are kept as they are: they may be in the
        # encoding of the page the link comes from (FR-CRW-03)
        url, _ = urldefrag(encode_url(url.strip()))
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        query = "&".join(
            pair
            for pair in parts.query.split("&")
            if pair
            and not any(
                fnmatch.fnmatch(unquote(pair.split("=", 1)[0]).lower(), pattern)
                for pattern in self.opts.strip_params
            )
        )
        netloc = parts.hostname.lower()
        if parts.port and not (
            (parts.scheme == "http" and parts.port == 80)
            or (parts.scheme == "https" and parts.port == 443)
        ):
            netloc += f":{parts.port}"
        return urlunsplit((parts.scheme, netloc, parts.path or "/", query, ""))

    def _extend_scope(self, url: str) -> None:
        parts = urlsplit(url)
        netloc = parts.netloc.lower()
        path = parts.path if parts.path.endswith("/") else parts.path.rsplit("/", 1)[0] + "/"
        self.seed_urls.add(url)
        self.scope_netlocs.add(netloc)
        self.prefixes.add((netloc, path))
        self.domains.add((parts.hostname or "").lower().removeprefix("www."))

    def add_seed(self, url: str) -> None:
        """A start URL redirects to ``url``: the crawl scope grows from it (FR-CRW-01)."""
        if url in self.seed_urls:
            return
        netlocs = set(self.scope_netlocs)
        self._extend_scope(url)
        self.frontier.add_seed(url)
        if self.scope_netlocs != netlocs:
            self.ignore.compile(self.scope_netlocs)
            self.ctx.events.emit(
                "log", level="info", message=f"start URL redirects to {url}: host added to scope"
            )

    def in_area(self, url: str) -> bool:
        """The URL is inside the scope before include and exclude rules."""
        parts = urlsplit(url)
        if self.scope == "page":
            return url in self.seed_urls
        if self.scope == "domain":
            host = (parts.hostname or "").lower()
            return any(host == base or host.endswith("." + base) for base in self.domains)
        netloc = parts.netloc.lower()
        if self.scope == "prefix":
            return any(netloc == n and parts.path.startswith(p) for n, p in self.prefixes)
        return netloc in self.scope_netlocs

    def in_scope(self, url: str) -> bool:
        if not self.in_area(url):
            return False
        if self.include and not any(p.search(url) for p in self.include):
            return False
        return not any(p.search(url) for p in self.exclude)

    def trap(self, url: str) -> str | None:
        if len(url) > MAX_URL_LENGTH:
            return "trap:url_length"
        parts = urlsplit(url)
        segments = [s for s in parts.path.split("/") if s]
        if len(segments) > MAX_PATH_DEPTH:
            return "trap:path_depth"
        for i in range(len(segments) - 2):
            if segments[i] == segments[i + 1] == segments[i + 2]:
                return "trap:repeated_segments"
        if parts.query:
            key = (parts.netloc, parts.path)
            self._variants[key] += 1
            if self._variants[key] > self.opts.max_query_variants:
                return "trap:query_variants"
        return None

    # --- robots.txt and sitemaps -----------------------------------------------------------

    async def robots_for(self, url: str) -> RobotFileParser | None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        robots_url = origin + "/robots.txt"
        parser: RobotFileParser | None = None
        try:
            if self.dry_run:
                fetched = await self.ctx.http.fetch(robots_url, max_bytes=500_000)
                status, body = fetched.status, fetched.body
            else:
                result = await self._capture_and_record(robots_url)
                status = result[0].status if result else 0
                body = result[0].body_path.read_bytes() if result else b""
                if result:
                    result[0].body_path.unlink(missing_ok=True)
            if status == 200:
                text = body.decode("utf-8", errors="replace")
                parser = RobotFileParser()
                parser.parse(text.splitlines())
                self._robots_texts[origin] = text
            elif status in (401, 403):
                parser = RobotFileParser()
                parser.parse(["User-agent: *", "Disallow: /"])
        except Exception:
            parser = None
        self._robots[origin] = parser
        delay = parser.crawl_delay(ROBOTS_AGENT) if parser is not None else None
        if delay and self.robots_policy != "ignore":
            self.limiter.delays[parts.netloc.lower()] = min(float(delay), MAX_CRAWL_DELAY)
        return parser

    def crawl_delay(self, url: str) -> float:
        parser = self._robots.get(f"{urlsplit(url).scheme}://{urlsplit(url).netloc}")
        value = parser.crawl_delay(ROBOTS_AGENT) if parser is not None else None
        return float(value) if value else 0.0

    def allowed(self, url: str, kind: str) -> bool:
        if self.robots_policy == "ignore" or (
            self.robots_policy == "pages" and kind == "requisite"
        ):
            return True
        parser = self._robots.get(f"{urlsplit(url).scheme}://{urlsplit(url).netloc}")
        return parser is None or parser.can_fetch(ROBOTS_AGENT, url)

    async def sitemap_urls(self, seed: str) -> list[str]:
        parts = urlsplit(seed)
        origin = f"{parts.scheme}://{parts.netloc}"
        listed = robots_sitemaps(self._robots_texts.get(origin, ""))
        candidates = list(dict.fromkeys([*listed, origin + "/sitemap.xml"]))
        found: list[str] = []
        visited = 0
        while candidates and visited < 10 and len(found) < self.opts.max_pages:
            sitemap = candidates.pop(0)
            visited += 1
            data = await self._fetch_bytes(sitemap)
            if not data:
                continue
            pages, nested = parse_sitemap(data)
            found.extend(pages)
            candidates.extend(nested)
        return found[: self.opts.max_pages]

    async def _fetch_bytes(self, url: str) -> bytes | None:
        try:
            if self.dry_run:
                fetched = await self.ctx.http.fetch(url, max_bytes=20_000_000)
                return fetched.body if fetched.status == 200 else None
            result = await self._capture_and_record(url)
            if result is None:
                return None
            captured = result[0]
            data = captured.body_path.read_bytes() if captured.status == 200 else None
            captured.body_path.unlink(missing_ok=True)
            return data
        except Exception:
            return None

    # --- capture --------------------------------------------------------------------------

    async def _capture_and_record(
        self, url: str, kind: str = "requisite"
    ) -> tuple[Captured, dict[str, str]] | None:
        host = urlsplit(url).netloc.lower()
        if host in self.dead_hosts:
            return None
        async with self.limiter.semaphore(host):
            await self.limiter.wait_turn(host)
            try:
                captured = await self.ctx.http.capture(
                    url,
                    max_bytes=int(self.opts.max_file_bytes),
                    timeout=CRAWL_TIMEOUT,
                    retries=CRAWL_RETRIES,
                )
            except Exception as exc:
                self.stats.errors += 1
                self._failed.add(url)
                self._host_failures[host] += 1
                if self._host_failures[host] >= DEAD_HOST_FAILURES and host not in self.dead_hosts:
                    # stop waiting on a host that does not answer (firewall, dead CDN)
                    self.dead_hosts.add(host)
                    self.ctx.events.warning(
                        f"{host} does not respond; its remaining URLs are skipped"
                    )
                self.ctx.events.warning(f"{url}: {describe_error(exc)}")
                return None
        self._host_failures[host] = 0
        return captured, self._record(captured, kind)

    def _record(self, captured: Captured, kind: str) -> dict[str, str]:
        recorder = self.ctx.recorder
        assert recorder is not None
        digest = "sha1:" + base64.b32encode(bytes.fromhex(captured.sha1)).decode()
        previous = self.frontier.digest(digest)
        if (
            previous is not None
            and captured.status == 200
            and not captured.truncated
            and captured.size > 0
        ):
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
                    truncated="length" if captured.truncated else None,
                )
            record_type = "response"
            if captured.status == 200 and captured.size > 0:
                self.frontier.add_digest(digest, captured.url, ids["date"])
        self.stats.bytes += captured.size
        self.frontier.add_cdx(
            index_entry(
                url=captured.url,
                warc_date=ids["date"],
                mime=captured.mime,
                status=captured.status,
                digest=digest,
                length=ids["length"],
                offset=ids["offset"],
                filename=ids["file"],
                record_type=record_type,
            )
        )
        self.frontier.add_result(captured.url, kind, captured.status, captured.size, record_type)
        ids["record_type"] = record_type
        return ids

    # --- main loop ------------------------------------------------------------------------

    async def run(self) -> RunOutput:
        package = self.ctx.require_package()
        frontier = Frontier(package.tmp / "frontier.sqlite")
        self.frontier = frontier
        resuming = frontier.resumed
        if resuming:
            self.stats = frontier.totals()
            self.ctx.events.emit(
                "log",
                level="info",
                message=(
                    f"resuming crawl: {self.stats.pages} pages saved, {frontier.queued()} queued"
                ),
            )
        self.ctx.start_warc("web/archive", prefix="maruvan")
        limits = Limits(
            max_pages=self.opts.max_pages,
            max_bytes=int(self.opts.max_bytes),
            deadline=time.monotonic() + _seconds(self.opts.max_duration),
        )
        try:
            for url in frontier.seed_rows():  # targets of seed redirects of an earlier run
                self._extend_scope(url)
            self.ignore.compile(self.scope_netlocs)
            for seed in [] if resuming else self.seeds:
                frontier.add_seed(seed)
                await self.robots_for(seed)
                if not self.allowed(seed, "page") and not self.opts.save_disallowed_seeds:
                    raise UsageError(
                        f"robots.txt disallows {seed}; set the strategy option "
                        "save_disallowed_seeds: true to save it anyway, "
                        "or network.robots_policy: ignore (ADR-0006)"
                    )
                frontier.add(seed, "page", 0, None)
            if not resuming:
                self.ctx.events.emit(
                    "log",
                    level="info",
                    message=(
                        f"crawling {', '.join(self.seeds)} (scope {self.scope}, "
                        f"robots {self.robots_policy}; limits: {self.opts.max_pages} pages, "
                        f"{self.opts.max_bytes.human_readable(decimal=True, separator=' ')}, "
                        f"{self.opts.max_duration})"
                    ),
                )
            if self.opts.use_sitemaps and self.scope != "page" and not resuming:
                from_sitemaps = await self.sitemap_urls(self.seeds[0])
                for url in from_sitemaps:
                    self._enqueue(frontier, url, "page", 1, "sitemap")
                if from_sitemaps:
                    self.ctx.events.emit(
                        "log",
                        level="info",
                        message=f"sitemaps: {len(from_sitemaps)} page URLs found",
                    )
            workers = [
                asyncio.create_task(self._worker(frontier, limits))
                for _ in range(self.opts.concurrency)
            ]
            await asyncio.gather(*workers)
            queued_left = frontier.queued()
            skipped = frontier.skipped()
            totals = frontier.totals()
            index = WebIndex(package.data / "web")
            index.entries = frontier.cdx_rows()
            index.pages = frontier.page_rows()
            entities = frontier.entity_rows()
        finally:
            frontier.close()
        recorder = self.ctx.recorder
        if recorder is not None:
            recorder.close()
        written = index.write(
            title=self.ctx.warc_info.get("description", "Website"), main_page=self.seeds[0]
        )
        roles = {"pages.jsonl": "pages", "index.cdxj": "cdxj"}
        for path in written:
            package.register(path.relative_to(package.data).as_posix(), roles.get(path.name, "raw"))
        partial = limits.stop_reason is not None
        coverage: dict[str, Any] = {
            "complete": not partial,
            "scope": self.scope,
            "skipped": [
                {"reason": reason, "count": count} for reason, count in sorted(skipped.items())
            ],
        }
        if partial:
            coverage["stopped_by"] = limits.stop_reason
            coverage["queued_left"] = queued_left
        output = RunOutput(
            entities=entities,
            stats={
                "entities": {"page": len(entities)},
                "pages": totals.pages,
                "requisites": totals.requisites,
                "revisits": totals.revisits,
                "bytes": totals.bytes,
                "errors": totals.errors,
                "statuses": {str(k): v for k, v in sorted(totals.statuses.items())},
            },
            coverage=coverage,
            status="partial" if partial else "complete",
            robots_policy=self.robots_policy,
        )
        if partial:
            output.message = (
                f"stopped: {limits.stop_reason} reached, {queued_left} URLs left in the queue; "
                "raise the limit in the strategy options to save more"
            )
        return output

    async def _worker(self, frontier: Frontier, limits: Limits) -> None:
        idle_rounds = 0
        while True:
            if limits.stop_reason is None:
                if self.stats.pages >= limits.max_pages:
                    limits.stop_reason = "max_pages"
                elif self.stats.bytes >= limits.max_bytes:
                    limits.stop_reason = "max_bytes"
                elif time.monotonic() > limits.deadline:
                    limits.stop_reason = "max_duration"
            if limits.stop_reason is not None:
                return
            item = frontier.take()
            if item is None:
                # other workers may still add URLs: wait a little before giving up
                idle_rounds += 1
                if idle_rounds > 20 or self._active == 0:
                    return
                await asyncio.sleep(0.05)
                continue
            idle_rounds = 0
            self._active += 1
            try:
                await self._process(frontier, item)
            except Exception as exc:
                # a page the parser or the recorder cannot handle: note it and go on
                self.stats.errors += 1
                frontier.done(item.url, "failed", "error")
                self.ctx.events.warning(f"{item.url}: {describe_error(exc)}")
                log.debug("failed to process %s", item.url, exc_info=exc)
            finally:
                self._active -= 1

    async def _process(self, frontier: Frontier, item: Item) -> None:
        url, kind = item.url, item.kind
        if kind == "page" or self.robots_policy == "all":
            await self.robots_for(url)
            # a redirect may lead to a host whose robots.txt was unknown when it was queued
            if not self.allowed(url, kind) and not (
                url in self.seed_urls and self.opts.save_disallowed_seeds
            ):
                frontier.done(url, "skipped", "robots.txt")
                return
        result = await self._capture_and_record(url, kind)
        if result is None:
            host = urlsplit(url).netloc.lower()
            if url not in self._failed and host in self.dead_hosts:
                frontier.done(url, "skipped", "host_unreachable")
            else:
                frontier.done(url, "failed", "network")
            return
        captured, ids = result
        try:
            if kind == "page":
                self.stats.pages += 1
            else:
                self.stats.requisites += 1
            self.ctx.events.emit(
                "log",
                level="debug",
                message=(
                    f"{captured.status} {kind} {url} ({captured.size} bytes"
                    f"{', revisit' if ids['record_type'] == 'revisit' else ''})"
                ),
            )
            self.ctx.events.progress(
                "crawl", done=self.stats.pages, bytes_=self.stats.bytes, current=url
            )
            location = captured.location if 300 <= captured.status < 400 else None
            if location:
                self._redirect(frontier, item, location)
            elif captured.status == 200 and captured.mime in HTML_TYPES:
                self._html(frontier, item, captured, ids)
            elif captured.status == 200 and captured.mime == "text/css":
                data = captured.body_path.read_bytes()
                css = decode(data, css_encoding(data, captured.header("content-type")))
                for link in parse_css(css, captured.url):
                    self._enqueue(frontier, link, "requisite", item.depth, url, hops=item.hops + 1)
            frontier.done(url)
        finally:
            captured.body_path.unlink(missing_ok=True)

    def _html(
        self, frontier: Frontier, item: Item, captured: Captured, ids: dict[str, str]
    ) -> None:
        data = captured.body_path.read_bytes()
        encoding = html_encoding(data, captured.header("content-type"), self.encoding)
        parsed = parse_html(decode(data, encoding), captured.url, encoding)
        if item.kind == "page":
            frontier.add_page(
                page_entry(url=captured.url, warc_date=ids["date"], title=parsed.title, status=200)
            )
            frontier.add_entity(
                self._page_entity(captured, ids, parsed.title, parsed.text, parsed.lang)
            )
        # outside the scope (redirect targets, requisites such as frames) only requisites
        # are taken, links to pages are not followed (FR-CRW-01, FR-CRW-02)
        follow = self.in_area(item.url)
        for link, link_kind in parsed.links:
            if link_kind == "page":
                if follow:
                    self._enqueue(frontier, link, "page", item.depth + 1, item.url)
            else:
                self._enqueue(frontier, link, "requisite", item.depth, item.url, hops=item.hops + 1)

    def _redirect(self, frontier: Frontier, item: Item, location: str) -> None:
        target = self.canonical(location)
        if target is None:
            return
        if item.redirects >= self.opts.max_redirects:
            frontier.skip(target, item.kind, item.depth, item.url, "max_redirects")
            return
        if item.kind == "page" and item.url in self.seed_urls:
            self.add_seed(target)
        self._enqueue(
            frontier,
            target,
            item.kind,
            item.depth,
            item.url,
            hops=item.hops,
            redirects=item.redirects + 1,
            redirect=True,
        )

    def _enqueue(
        self,
        frontier: Frontier,
        raw: str,
        kind: str,
        depth: int,
        via: str | None,
        *,
        hops: int = 0,
        redirects: int = 0,
        redirect: bool = False,
    ) -> None:
        url = self.canonical(raw)
        if url is None:
            return
        excluded = bool(self.exclude) and any(p.search(url) for p in self.exclude)
        if kind == "page":
            # the target of a redirect is fetched even outside the scope (FR-CRW-01)
            if not (self.in_scope(url) or (redirect and not excluded)):
                return
            if self.opts.max_depth and depth > self.opts.max_depth:
                frontier.skip(url, kind, depth, via, "max_depth")
                return
        else:
            external = urlsplit(url).netloc.lower() not in self.scope_netlocs
            if (external and not self.opts.external_requisites) or excluded:
                return
            if hops > self.opts.requisites_depth:
                frontier.skip(url, kind, depth, via, "requisites_depth")
                return
        ignored = self.ignore.match(url)
        if ignored:
            frontier.skip(url, kind, depth, via, f"ignore:{ignored}")
            return
        if urlsplit(url).netloc.lower() in self.dead_hosts:
            frontier.skip(url, kind, depth, via, "host_unreachable")
            return
        reason = self.trap(url)
        if reason:
            frontier.skip(url, kind, depth, via, reason)
            return
        if not self.allowed(url, kind):
            frontier.skip(url, kind, depth, via, "robots.txt")
            return
        frontier.add(url, kind, depth, via, hops, redirects)

    def _page_entity(
        self,
        captured: Captured,
        ids: dict[str, str],
        title: str | None,
        text: str,
        lang: str | None,
    ) -> dict[str, Any]:
        return {
            "id": new_id("ent"),
            "project_id": self.ctx.project_id,
            "kind": "page",
            "platform": None,
            "native_id": captured.url,
            "url": captured.url,
            "title": title,
            "text": text or None,
            "lang": lang,
            "extra": {"status": captured.status, "mime": captured.mime},
            "raw_ref": {
                "capture_id": self.ctx.capture_id,
                "artifact": f"data/web/archive/{ids['file']}",
                "locator": f"offset:{ids['offset']}",
            },
            "first_seen_capture_id": self.ctx.capture_id,
            "last_seen_capture_id": self.ctx.capture_id,
            "deleted_detected_at": None,
            "content_hash": f"sha256:{captured.sha256}",
        }


def _seconds(duration: str) -> float:
    value, unit = int(duration[:-1]), duration[-1]
    return float(value * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit])


__all__ = ["WebSiteHttp", "WebSiteHttpOptions"]
