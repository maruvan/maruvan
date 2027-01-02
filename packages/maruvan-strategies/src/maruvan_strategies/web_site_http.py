"""Strategy ``web.site.http``: website crawl into WARC without JavaScript (catalog, section 1.1)."""

from __future__ import annotations

import asyncio
import fnmatch
import gzip
import json
import logging
import math
import os
import random
import re
import shutil
import sqlite3
import time
import zlib
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal, NamedTuple
from urllib.parse import quote, unquote, urldefrag, urlsplit, urlunsplit

from pydantic import BaseModel, ByteSize, ConfigDict, Field, field_validator

from maruvan_core.addresses import is_internal, names_internal
from maruvan_core.chain import is_incremental
from maruvan_core.context import JobContext
from maruvan_core.cookies import ends_session
from maruvan_core.diskspace import disk_space, gigabytes
from maruvan_core.encoding import css_encoding, decode, encode_url, html_encoding, normalize
from maruvan_core.errors import (
    Blocked,
    BrokenOff,
    ConnectionLost,
    InternalAddress,
    MaruvanError,
    Unavailable,
    UsageError,
)
from maruvan_core.events import utc_now
from maruvan_core.export import stored_project
from maruvan_core.history import HistoryUnavailable, access_of
from maruvan_core.hosts import ascii_host, readable_url
from maruvan_core.http import (
    DEFAULT_TIMEOUTS,
    REDIRECT_STATUSES,
    REFUSALS,
    Captured,
    HttpSession,
    certificate_hint,
    certificate_problem,
    describe_error,
    error_class,
    proxy_hint,
)
from maruvan_core.ids import new_id
from maruvan_core.pacing import HostPacer
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    CrawlHook,
    HookResponse,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
    Text,
)
from maruvan_core.registry import discover_crawl_hooks
from maruvan_core.routes import route_of
from maruvan_core.sessionids import is_session_param, strip_path
from maruvan_core.system import available_memory
from maruvan_core.units import parse_duration
from maruvan_core.warc import mask_url
from maruvan_core.warcread import Saved, saved_at, saved_responses
from maruvan_core.web import WebIndex, index_entry, page_entry
from maruvan_core.webchain import earlier_line
from maruvan_core.writing import WriteFailed

from . import cms
from . import seeds as seed_lists
from . import site_absent as absent
from . import site_unchanged as unchanged
from .dupes import fingerprint
from .filetypes import URL_CLASSES, TypeFilter, check_rule, url_class
from .formats import extra_schema
from .htmlparse import (
    MAX_SITEMAP_BYTES,
    ParsedPage,
    join,
    js_urls,
    parse_css,
    parse_html,
    parse_sitemap,
)
from .ignoresets import DEFAULT_SETS, IgnoreRules, IgnoreSet, available, is_file, load_file
from .robots import CLOSED, RobotsRules, read_robots
from .site_documents import document_entity, saved_document

log = logging.getLogger(__name__)

Scope = Literal["auto", "page", "prefix", "host", "domain"]
Goal = Literal["replay", "content", "text", "pages"]
QueueOrder = Literal["replay", "content"]
CONTENT_ORDER = (
    "page",
    "frame",
    "document",
    "archive",
    "image",
    "audio",
    "video",
    "stylesheet",
    "font",
    "script",
)
"""``priority: content``: the queue order by URL class; other classes go last (FR-CRW-18)."""
GOALS: dict[str, tuple[QueueOrder, tuple[str, ...]]] = {
    "replay": ("replay", ()),
    "content": ("content", ()),
    "text": ("content", ("document",)),
    "pages": ("content", ("text/html",)),
}
"""``goal``: the ``priority`` and ``accept_types`` it sets when they are not given (FR-CRW-19)."""
DEFAULT_STRIP = ["utm_*", "fbclid", "gclid", "yclid", "_openstat"]
MAX_URL_LENGTH = 2048
MAX_PATH_DEPTH = 20
MAX_CRAWL_DELAY = 30.0
AUX_RETRIES = 1  # robots.txt and sitemaps; queued URLs are retried later (FR-CRW-09)
MAX_RETRY_DELAY = 600.0
DEAD_HOST_FAILURES = 2
HOST_PAUSE_FIRST = 30.0  # the first wait for a host that stopped answering (FR-CRW-09)
HOST_PAUSE_MAX = 300.0
BLOCK_SIGNS = 10  # URLs refused in a row before the crawl checks for a block (FR-JOB-15)
BLOCKED = "blocked"  # skipped: the site refuses this client, the next run asks again
COOKIE_SAVE_EVERY = 20
IDLE_WAIT = 0.05  # seconds before a worker without work looks into the queue again
CONTINUED = "continued"  # frontier state of a capture that continues another (FR-JOB-08)
REPLAY_BATCH = 500  # saved responses read back between two checkpoints
QUERY_TRAP = "trap:query_variants"  # skipped: its path has max_query_variants queries
SEED_NOTES = 10  # start URLs the log names
TRAP_NOTES = 20  # paths the log names when the guard starts to skip their queries
ROBOTS = "robots "  # frontier state: how the site answered for the robots.txt of an origin
STARTED = "started"  # frontier state: whether all start URLs and sitemaps are queued
GROWN = "grown"  # frontier state: the last link left out before the scope grew (FR-CRW-01)
OUTSIDE = "external_requisites"  # skipped: a file at a host that is not one of the site
CMS = "cms"  # frontier state: the system of the site and its crawl profile (FR-DET-14)
LINKS = "links"  # frontier state: the link rules the saved pages were read with
LINK_RULES = 4
"""Version of the rules that find links in a saved response (FR-CRW-14).

A capture keeps the version its pages were read with. When a capture that other rules
started is resumed, its saved pages are read again, so the links that only the rules of
this version find are queued too. Raise it when the rules find more links.
2: event handlers, ``javascript:`` links and the ``background`` attribute.
3: links to the host of the site with or without ``www.`` (:meth:`Crawl.home`).
4: links after one that is not an address, ``&section=`` in a link, commas in ``srcset``,
international host names, pages that differ in the numbers of their links only. 0.5.0 has these
rules too, under the number 3.
"""
MAX_SITEMAPS = 1000
"""Sitemaps of a site that a capture reads (FR-CRW-21).

It only stops an index that names new sitemaps without end: ``max_pages`` limits the pages.
Large sites have an index of more than a hundred parts.
"""
USUAL_SITEMAP = "/sitemap.xml"  # asked for also when robots.txt does not name it
SITEMAP_LIMIT = "sitemap_limit"  # skipped: a sitemap beyond MAX_SITEMAPS
DRY_RUN_SITEMAPS_TIME = 60.0  # seconds that a dry run reads sitemaps, at the rate of the host
SITEMAP_NOTES = 3  # sitemaps a warning names
OTHERS = "sitemap_others"  # frontier state: the addresses of sitemaps that are only counted
OTHERS_LISTED = 1000
"""Addresses of the sitemaps outside the project that ``logs/skipped.tsv`` lists (FR-CRW-21).

A project may keep a small part of a site whose sitemaps name millions of pages. The others
are only counted, by reason, in ``coverage.skipped``.
"""
INTERNAL = "internal_address"  # skipped: a public site leads to the user's own network
SITE_INTERNAL = "site_internal"  # frontier state: whether the site itself is in that network
HTML_TYPES = ("text/html", "application/xhtml+xml")
JS_TYPES = (
    "application/javascript",
    "text/javascript",
    "application/x-javascript",
    "application/ecmascript",
    "text/ecmascript",
)
MAX_HOOK_WAIT = 60.0
MEMORY_CHECK_EVERY = 1.0  # seconds between checks of free memory (FR-CRW-17)
MEMORY_PAUSE = 5.0
MAX_HOOK_BODY = 20_000_000


PLATFORM_NOTE: Text = {
    "ru": "Для этой платформы может подойти стратегия через API",
    "en": "A strategy through the API may fit this platform better",
}


def needs_browser(candidate: ResourceCandidate) -> bool:
    """Whether detection saw that JavaScript builds the pages of a site (FR-DET-13)."""
    return candidate.attributes.get("rendering") == "javascript"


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
    continue_partial: bool = Field(
        default=False,
        description=(
            "Continue the latest capture of the project when a limit or an outage cut it "
            "short: its responses are copied, not downloaded again, and the crawl goes on "
            "with the rest (FR-JOB-08)."
        ),
    )
    max_query_variants: int = Field(
        default=100,
        ge=1,
        description=(
            "Trap guard: the URLs of one path that differ only in the query. The crawl "
            "takes this many, the next ones are skipped. Raise it for a site that serves "
            "its pages from one script; a resumed capture then queues the skipped URLs."
        ),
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
    crawl_profile: str = Field(
        default="auto",
        description=(
            "Rules for the sites of a content management system (FR-DET-14): auto takes those of "
            "the system that the first page shows, none takes no such rules, a name such as "
            "bitrix takes its rules in any case, a .yaml file next to project.yaml is a profile "
            "of your own. A profile does not follow links to logins, editing, searches and "
            "printed versions, and keeps every page that a sitemap names."
        ),
    )
    external_links: Literal["none", "depth1"] = Field(
        default="none",
        description="depth1: also save pages of other sites linked from the scope (FR-CRW-06).",
    )
    skip_types: list[str] = Field(
        default_factory=list,
        description=(
            "Types to skip: a category (video, audio, archive, disk_image, executable, "
            "document, image, stylesheet, font, script), a MIME type such as image/* or an "
            "extension such as .iso (FR-CRW-07)."
        ),
    )
    accept_types: list[str] = Field(
        default_factory=list,
        description="If set, only these types are saved besides HTML pages (FR-CRW-07).",
    )
    goal: Goal = Field(
        default="replay",
        description=(
            "What the capture is for: replay (the site as it looks), content (all of it, "
            "pages and documents first), text (pages, frames and documents only), pages "
            "(HTML only); sets priority and an empty accept_types (FR-CRW-19)."
        ),
    )
    priority: QueueOrder | list[str] | None = Field(
        default=None,
        description=(
            "Queue order: replay (requisites of a page before the next pages), content "
            "(pages, frames, documents, then images, media, styles, scripts) or a list of "
            "URL classes such as [page, document]; unlisted classes go last. Classes: page, "
            "frame, document, archive, image, audio, video, stylesheet, font, script, "
            "disk_image, executable, other. Default: from goal (FR-CRW-18)."
        ),
    )
    stream_limit: str = Field(
        default="60s",
        pattern=r"^[0-9]+(s|m|h)$",
        description="Endless audio and video streams are cut after this time (FR-CRW-07).",
    )
    strip_session_ids: bool = Field(
        default=True, description="Remove session ids such as ;jsessionid= (FR-CRW-08)."
    )
    max_retries: int = Field(
        default=2,
        ge=0,
        le=10,
        description="Deferred retries of timeouts, network errors, retry_statuses (FR-CRW-09).",
    )
    retry_statuses: list[int] = Field(
        default_factory=lambda: [429, 500, 502, 503, 504],
        description="HTTP statuses retried later in the crawl (FR-CRW-09).",
    )
    max_host_outage: str = Field(
        default="15m",
        pattern=r"^[0-9]+(s|m|h)$",
        description=(
            "How long a host that answered before may stay silent before it is given up; "
            "its URLs wait meanwhile (FR-CRW-09)."
        ),
    )
    dupe_detection: bool = Field(
        default=True,
        description=(
            "Do not follow links of a page whose content repeats an earlier page "
            "(FR-CRW-13); directory listings are never treated as copies."
        ),
    )
    js_link_extraction: bool = Field(
        default=True,
        description="Take URL-like strings of JavaScript that fall inside the scope (FR-CRW-14).",
    )
    hooks: list[str] = Field(
        default_factory=list,
        description="Crawl hooks to use, by entry point name (FR-CRW-15).",
    )
    escaped_fragment: bool = Field(
        default=False,
        description=(
            "Old AJAX sites: fetch #! URLs as ?_escaped_fragment_= and follow "
            "<meta name=fragment content=!> (FR-CRW-16)."
        ),
    )
    min_free_memory: ByteSize = Field(
        default=ByteSize(200_000_000),
        description="Pause the crawl while free memory is below this; 0 turns it off (FR-CRW-17).",
    )
    seeds_file: str | None = Field(
        default=None,
        description="File of start URLs next to project.yaml, one per line (FR-CRW-11).",
    )
    strip_params: list[str] = Field(default_factory=lambda: list(DEFAULT_STRIP))
    save_disallowed_seeds: bool = Field(
        default=False, description="Save start URLs that robots.txt disallows (ADR-0006)."
    )
    concurrency: int = Field(default=4, ge=1, le=16)

    @field_validator("remote_encoding", check_fields=False)  # web.site.browser has no such one
    @classmethod
    def _known_encoding(cls, value: str) -> str:
        if value != "auto" and normalize(value) is None:
            raise ValueError(f"unknown encoding {value!r}")
        return value

    @field_validator("ignore_sets")
    @classmethod
    def _known_sets(cls, value: list[str]) -> list[str]:
        unknown = sorted(name for name in set(value) - set(available()) if not is_file(name))
        if unknown:
            raise ValueError(f"unknown ignore sets {unknown}; available: {available()}")
        return value

    @field_validator("crawl_profile")
    @classmethod
    def _known_profile(cls, value: str) -> str:
        known = ["auto", "none", *cms.available()]
        if value not in known and not is_file(value):
            raise ValueError(f"unknown crawl profile {value!r}; available: {known}")
        return value

    @field_validator("skip_types", "accept_types")
    @classmethod
    def _known_types(cls, value: list[str]) -> list[str]:
        return [check_rule(rule) for rule in value]

    @field_validator("priority")
    @classmethod
    def _known_classes(cls, value: QueueOrder | list[str] | None) -> QueueOrder | list[str] | None:
        if not isinstance(value, list):
            return value
        if not value:
            raise ValueError("an empty list; use replay, content or a list of URL classes")
        unknown = [name for name in value if name not in URL_CLASSES]
        if unknown:
            raise ValueError(f"unknown URL classes {unknown}; available: {list(URL_CLASSES)}")
        if len(set(value)) != len(value):
            raise ValueError("a URL class is listed twice")
        return value

    def queue_order(self) -> QueueOrder | list[str]:
        """``priority``, or the one of ``goal``, with ``content`` spelled out as a list."""
        order = self.priority if self.priority is not None else GOALS[self.goal][0]
        return list(CONTENT_ORDER) if order == "content" else order

    def effective_accept_types(self) -> list[str]:
        """``accept_types``, or the ones of ``goal`` when it is empty (FR-CRW-19)."""
        return self.accept_types or list(GOALS[self.goal][1])


def _known(candidate: ResourceCandidate, *kinds: str) -> int | None:
    """The sum of these numbers of the candidate, or ``None`` when detection has none."""
    found = [v for kind in kinds if isinstance(v := candidate.estimate.get(kind), int)]
    return sum(found) if found else None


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
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Сайт выглядит как в оригинале и открывается в просмотрщике веб-архивов",),
        "en": ("The site looks like the original and opens in a web archive viewer",),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Не выполняет JavaScript: содержимое, которое строит скрипт, не сохранится",),
        "en": ("Does not run JavaScript: what a script builds is not saved",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"website", "web.page"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {"warc_output", "resumable", "incremental"}
    )
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset(
        {"network", "credentials:client_cert", "credentials:cookies"}
    )
    # FR-JOB-17: how fast and how far, read again in every run. max_pages is not one of
    # them: it also cuts the start URLs and the sitemap list, which are read once
    adjustable_options: ClassVar[frozenset[str]] = frozenset(
        {"concurrency", "max_bytes", "max_duration", "max_query_variants"}
    )
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"page", "file"}),
        platform=None,
        extra_schema=extra_schema("web.site.http"),
    )
    Options: ClassVar[type[BaseModel]] = WebSiteHttpOptions
    disallowed_note: ClassVar[str] = (
        "robots.txt disallows the start URL (save_disallowed_seeds: true to save it)"
    )
    """What a dry run says when robots.txt does not let the first page be opened."""

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        cons: list[Text] = []
        warnings: list[Text] = []
        estimate: dict[str, Any] = {}
        if candidate.scope == "page" and route_of(candidate.canonical_url):
            rating = Rating(completeness=0.0, speed=0.9, reliability=0.8)
            warnings.append(
                {
                    "ru": (
                        "Адрес этой страницы стоит после #, и открыть её может только браузер: "
                        "HTTP-обход сохранит вместо неё страницу по адресу без этой части"
                    ),
                    "en": (
                        "The address of this page is after the #, and only a browser can open it: "
                        "a crawl over HTTP saves the page at the address without that part instead"
                    ),
                }
            )
        elif needs_browser(candidate):
            speed = 0.5 if candidate.resource_type == "website" else 0.9
            rating = Rating(completeness=0.3, speed=speed, reliability=0.8)
            warnings.append(
                {
                    "ru": (
                        "Страницы этого сайта строит JavaScript: HTTP-обход сохранит их почти "
                        "без текста и ссылок"
                    ),
                    "en": (
                        "JavaScript builds the pages of this site: a crawl over HTTP saves them "
                        "almost without text and links"
                    ),
                }
            )
        elif candidate.resource_type == "website":
            rating = Rating(completeness=0.7, speed=0.5, reliability=0.8)
        elif candidate.resource_type == "web.page":
            rating = Rating(completeness=0.5, speed=0.9, reliability=0.8)
        else:  # a platform: archives and service pages repeat the content, sources are lost
            rating = Rating(completeness=0.5, speed=0.3, reliability=0.7)
            cons.append(PLATFORM_NOTE)
            limit = WebSiteHttpOptions().max_pages
            pages = _known(candidate, "posts", "pages")
            if pages is not None:
                files = _known(candidate, "media", "files") or 0
                estimate = {"pages": pages, "requests": min(pages, limit) + files}
                cons.append(
                    {
                        "ru": (
                            "Архивы, метки и служебные страницы повторяют содержимое: "
                            "запросов будет больше, чем в оценке"
                        ),
                        "en": (
                            "Archives, tags and service pages repeat the content: expect more "
                            "requests than estimated"
                        ),
                    }
                )
                if pages > limit:
                    warnings.append(
                        {
                            "ru": (
                                f"На сайте не меньше {pages} страниц, больше лимита по "
                                f"умолчанию max_pages={limit}"
                            ),
                            "en": (
                                f"the site has at least {pages} pages, more than the default "
                                f"limit max_pages={limit}"
                            ),
                        }
                    )
        return Assessment(
            applicable=True, rating=rating, cons=cons, warnings=warnings, estimate=estimate
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        crawl = self.crawl(ctx, candidate, options, dry_run=True)
        opts = crawl.opts
        seed = crawl.first_seed
        warnings = await crawl.robots_warnings(self.disallowed_note)
        pages: int | None = None
        sitemaps = opts.use_sitemaps and crawl.scope != "page"
        end = await crawl.follow_start() if sitemaps or crawl.cms_due else seed
        if sitemaps:
            crawl.sitemaps_until = time.monotonic() + DRY_RUN_SITEMAPS_TIME
            pages = sum([len(urls) async for urls in crawl.sitemap_urls(seed, end)]) or None
            warnings.extend(crawl.sitemap_warnings)
        if crawl.sitemaps_ended == "max_pages":
            warnings.append(
                f"the count of pages ends at max_pages ({opts.max_pages}), there may be more: "
                f"sitemaps that were not read to the end: {crawl.sitemaps_unread}"
            )
        elif crawl.sitemaps_left or crawl.sitemaps_ended:
            warnings.append(
                "the site has more pages than counted: not all of its sitemaps were read "
                f"(a dry run reads them for {DRY_RUN_SITEMAPS_TIME:.0f} s, {MAX_SITEMAPS} at most)"
            )
        elif pages is None and crawl.sitemap_others:
            warnings.append(
                f"page count is unknown: the sitemaps name {crawl.sitemap_others} addresses, but "
                "no pages inside the scope (scope, include, exclude)"
            )
        elif pages is None:
            warnings.append("page count is unknown: no sitemap")
        plan: dict[str, Any] = {
            "url": mask_url(seed),
            "scope": crawl.scope,
            "robots_policy": crawl.robots_policy,
            "estimate": {"pages": pages, "requests": None, "bytes": None},
            "limits": {"max_pages": opts.max_pages, "max_bytes": int(opts.max_bytes)},
            "rules": crawl.rules(),
            "warnings": warnings,
        }
        continued = opts.continue_partial and not ctx.previous.incremental
        earlier = crawl.earlier_capture() if continued else None
        if earlier is not None:
            # FR-JOB-08: the run takes what this capture saved instead of downloading it
            plan["continues"] = crawl.continued_plan(earlier[1], warnings)
        return plan

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        return await self.crawl(ctx, candidate, options).run()

    def crawl(
        self,
        ctx: JobContext,
        candidate: ResourceCandidate,
        options: BaseModel,
        *,
        dry_run: bool = False,
    ) -> Crawl:
        # what the project does not say stays unset: a crawl profile may have another value
        opts = WebSiteHttpOptions.model_validate(options.model_dump(exclude_unset=True))
        return Crawl(ctx, candidate, opts, dry_run=dry_run)


@dataclass
class Limits:
    max_pages: int
    max_bytes: int
    deadline: float
    stop_reason: str | None = None


class HostLimiter:
    """Per-host politeness: connection limit and minimal interval (FR-NET-05)."""

    def __init__(
        self,
        rps: float,
        connections: int,
        jitter: float = 0.0,
        *,
        pacer: HostPacer | None = None,
    ) -> None:
        self.interval = 1.0 / rps if rps > 0 else 0.0
        self.connections = connections
        self.jitter = jitter
        """Random share of each interval, so requests do not come like clockwork (FR-NET-14)."""
        self.pacer = pacer or HostPacer()
        """Turns shared with the other jobs and processes of Maruvan (FR-NET-15)."""
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self.delays: dict[str, float] = {}

    def semaphore(self, host: str) -> asyncio.Semaphore:
        return self._semaphores.setdefault(host, asyncio.Semaphore(self.connections))

    async def wait_turn(self, host: str) -> None:
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            interval = max(self.interval, self.delays.get(host, 0.0))
            if self.jitter:
                interval *= 1 + random.uniform(-self.jitter, self.jitter)
            await self.pacer.wait(host, interval)


def url_host(url: str | None) -> str:
    """``host[:port]`` of a URL, as the crawl keys hosts."""
    return urlsplit(url or "").netloc.lower()


def url_path(url: str | None) -> str:
    """The path of a URL, without its query."""
    return urlsplit(url or "").path


class Held(NamedTuple):
    """A link that waits for the redirect of a start URL (:meth:`Frontier.hold`)."""

    id: int
    url: str
    kind: str
    page: str
    """The page outside the scope that has the link; empty when the links of its page count."""
    via: str | None
    depth: int
    hops: int
    redirects: int
    cls: str | None
    script: int


class Frontier:
    """Durable crawl state in SQLite (NFR-PERF-06, FR-JOB-06).

    Queue, index entries, pages, entities and payload digests survive ``kill -9``:
    the connection is in autocommit mode with WAL, so a new run continues the crawl.
    What grows with the site stays here to the end of the capture: the index, the lists of
    pages and entities and the logs are written row by row, never collected in memory.
    ``maruvan captures queue`` reads the ``urls`` table while the crawl runs (FR-CLI-11).
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS urls (id INTEGER PRIMARY KEY, url TEXT UNIQUE, kind TEXT,"
        " depth INTEGER, via TEXT, state TEXT DEFAULT 'queued', reason TEXT,"
        " hops INTEGER DEFAULT 0, redirects INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,"
        " not_before REAL, ts TEXT, cls TEXT, rank INTEGER DEFAULT 0)",
        # target: where the redirect of a start URL leads, a start URL too (FR-CRW-01);
        # opened: it answered with a page or a redirect, so it cannot lead elsewhere any more
        "CREATE TABLE IF NOT EXISTS seeds (url TEXT PRIMARY KEY, target TEXT, opened INTEGER)",
        "CREATE TABLE IF NOT EXISTS offsite (url TEXT PRIMARY KEY, via TEXT, reason TEXT, ts TEXT)",
        # links that only the redirect of a start URL may bring into the scope (:meth:`hold`)
        "CREATE TABLE IF NOT EXISTS held (id INTEGER PRIMARY KEY, url TEXT, kind TEXT,"
        " page TEXT, via TEXT, depth INTEGER, hops INTEGER, redirects INTEGER, cls TEXT,"
        " script INTEGER, UNIQUE (url, kind, page, script))",
        "CREATE TABLE IF NOT EXISTS cdx (id INTEGER PRIMARY KEY, surt TEXT, ts TEXT, data TEXT)",
        "CREATE TABLE IF NOT EXISTS pages (id INTEGER PRIMARY KEY, data TEXT)",
        "CREATE TABLE IF NOT EXISTS entities (id INTEGER PRIMARY KEY, data TEXT)",
        # the saved documents that have an entity: one for each content of an address
        "CREATE TABLE IF NOT EXISTS documents (url TEXT, digest TEXT,"
        " PRIMARY KEY (url, digest)) WITHOUT ROWID",
        "CREATE TABLE IF NOT EXISTS digests (digest TEXT PRIMARY KEY, url TEXT, date TEXT)",
        "CREATE TABLE IF NOT EXISTS fingerprints (digest TEXT PRIMARY KEY, url TEXT)",
        "CREATE TABLE IF NOT EXISTS results (id INTEGER PRIMARY KEY, url TEXT, kind TEXT,"
        " status INTEGER, bytes INTEGER, record_type TEXT, ts TEXT, mime TEXT, ip TEXT,"
        " truncated TEXT)",
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
        # where the payload of a digest is in the WARC files read back (FR-JOB-08)
        "CREATE TABLE IF NOT EXISTS payloads (digest TEXT PRIMARY KEY, file TEXT, offset INTEGER)",
        # the trap guard: how many URLs of a path with a query were queued (FR-JOB-17)
        "CREATE TABLE IF NOT EXISTS variants (host TEXT, path TEXT, taken INTEGER,"
        " PRIMARY KEY (host, path)) WITHOUT ROWID",
        # the answers that a browser got for the resources of its pages (:mod:`.web_site_browser`)
        "CREATE TABLE IF NOT EXISTS loaded (key TEXT PRIMARY KEY) WITHOUT ROWID",
        *absent.SCHEMA,
        *unchanged.SCHEMA,
    )
    # columns added after the first release: a frontier of an earlier version gets them
    COLUMNS: ClassVar[dict[str, dict[str, str]]] = {
        "urls": {
            "hops": "INTEGER DEFAULT 0",
            "redirects": "INTEGER DEFAULT 0",
            "attempts": "INTEGER DEFAULT 0",
            "not_before": "REAL",
            "ts": "TEXT",
            "cls": "TEXT",
            "rank": "INTEGER DEFAULT 0",
        },
        "results": {"ts": "TEXT", "mime": "TEXT", "ip": "TEXT", "truncated": "TEXT"},
        "seeds": {"opened": "INTEGER"},
    }

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.create_function("url_host", 1, url_host, deterministic=True)
        self.db.create_function("url_path", 1, url_path, deterministic=True)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        for statement in self.SCHEMA:
            self.db.execute(statement)
        for table, wanted in self.COLUMNS.items():
            columns = {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}
            for column, kind in wanted.items():
                if column not in columns:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        self._note_redirects()
        self.db.execute("CREATE INDEX IF NOT EXISTS urls_queue ON urls (state, attempts, rank, id)")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS seeds_awaited ON seeds (url) WHERE opened IS NULL"
        )
        self.resumed = bool(self.db.execute("SELECT COUNT(*) FROM urls").fetchone()[0])
        # URLs in flight when the previous run stopped are fetched again, and so are the
        # URLs of a host that stopped answering or refused this client: the next run may
        # find it back (FR-CRW-09, FR-JOB-15)
        self.db.execute("UPDATE urls SET state = 'queued' WHERE state = 'active'")
        self._forget_refusals()
        self.db.execute(
            "UPDATE urls SET state = 'queued', reason = NULL, not_before = NULL"
            " WHERE state = 'skipped' AND reason IN ('host_unreachable', ?)",
            (BLOCKED,),
        )

    def _note_redirects(self) -> None:
        """Bring the start URLs of a version before 0.6 up to date.

        It read the sitemaps before it knew where the start URLs lead, and left out what they
        name at that host (FR-CRW-21): with such a redirect they are read again. The links that
        it left out are judged again too (FR-CRW-01).
        """
        if any(row[1] == "target" for row in self.db.execute("PRAGMA table_info(seeds)")):
            return
        with self.batch():
            self.db.execute("ALTER TABLE seeds ADD COLUMN target TEXT")
            moved = self.db.execute(
                "SELECT url, via FROM urls WHERE redirects > 0 AND kind = 'page'"
                " AND url IN (SELECT url FROM seeds) AND via IN (SELECT url FROM seeds)"
            ).fetchall()
            self.db.executemany("UPDATE seeds SET target = ? WHERE url = ?", moved)
            if moved:
                self.set_meta(STARTED, False)
                self.set_meta(GROWN, self.last_offsite())

    def _forget_refusals(self) -> None:
        """Drop the refusals of the URLs that are asked again: the new answer counts.

        Their records stay in the WARC files. In the index they would stand beside the
        page itself, and a replay could show the refusal instead.
        """
        statuses = ", ".join(str(status) for status in sorted(REFUSALS))
        refused = {
            str(row[0])
            for row in self.db.execute(
                f"SELECT DISTINCT r.url FROM results r JOIN urls u ON u.url = r.url"
                f" WHERE u.state = 'skipped' AND u.reason = ? AND r.status IN ({statuses})",
                (BLOCKED,),
            )
        }
        for key, value in self.db.execute(
            "SELECT key, value FROM meta WHERE substr(key, 1, ?) = ?", (len(ROBOTS), ROBOTS)
        ):
            if json.loads(value) not in (401, 403):  # a robots.txt that opened before
                refused.add(str(key)[len(ROBOTS) :] + "/robots.txt")
        if not refused:
            return
        self.db.executemany(
            f"DELETE FROM results WHERE url = ? AND status IN ({statuses})",
            [(url,) for url in refused],
        )
        shown = {mask_url(url) for url in refused}  # as the index has them
        known = {str(status) for status in REFUSALS}
        stale = []
        for number, data in self.db.execute("SELECT id, data FROM cdx"):
            entry = json.loads(data)
            if entry.get("status") in known and entry["url"] in shown:
                stale.append((number,))
        self.db.executemany("DELETE FROM cdx WHERE id = ?", stale)

    def opened(self, host: str | None = None) -> list[str]:
        """The first and the last page that opened, of a host or of the whole crawl."""
        where = f"kind = 'page' AND {unchanged.OPENED}"
        params: tuple[str, ...] = ()
        if host is not None:
            where, params = where + " AND url_host(url) = ?", (host,)
        found = [
            self.db.execute(
                f"SELECT url FROM results WHERE {where} ORDER BY id {order} LIMIT 1", params
            ).fetchone()
            for order in ("ASC", "DESC")
        ]
        return list(dict.fromkeys(str(row[0]) for row in found if row is not None))

    def refused_start(self) -> tuple[str, int] | None:
        """A start URL that the site answered with a refusal or a request to log in."""
        statuses = ", ".join(str(status) for status in sorted({401, *REFUSALS}))
        row = self.db.execute(
            "SELECT r.url, r.status FROM results r JOIN seeds s ON s.url = r.url"
            f" WHERE r.status IN ({statuses}) ORDER BY r.id LIMIT 1"
        ).fetchone()
        return (str(row[0]), int(row[1])) if row else None

    def block_host(self, host: str, refused: Iterable[str]) -> None:
        """Leave the queued URLs of a host, and those it refused, for the next run."""
        self.db.execute(
            "UPDATE urls SET state = 'skipped', reason = ?, ts = ?"
            " WHERE state = 'queued' AND url_host(url) = ?",
            (BLOCKED, utc_now(), host),
        )
        for url in refused:
            self.done(url, "skipped", BLOCKED)

    def meta(self, key: str) -> Any:
        """A value kept with the crawl state, or ``None``."""
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_meta(self, key: str, value: Any) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, json.dumps(value))
        )

    def begin(self) -> None:
        """Start a batch: its changes reach the disk together, or not at all."""
        self.db.execute("BEGIN")

    def commit(self) -> None:
        self.db.execute("COMMIT")

    def rollback(self) -> None:
        if self.db.in_transaction:
            self.db.execute("ROLLBACK")

    @contextmanager
    def batch(self) -> Iterator[None]:
        """What belongs to one response reaches the disk together, or not at all (AC-04).

        Without it a kill between two steps would leave a page in the lists of the capture
        with its URL still to be fetched, and the resumed crawl would list the page twice.
        An error keeps the steps before it: the response is in the WARC file already. Inside
        another batch this one is a part of that.
        """
        if self.db.in_transaction:
            yield
            return
        self.begin()
        try:
            yield
        except Exception:
            if self.db.in_transaction:
                self.commit()
            raise
        except BaseException:
            self.rollback()
            raise
        self.commit()

    def find(self, url: str) -> tuple[Item, str] | None:
        """A URL the crawl knows, with its state."""
        row = self.db.execute(
            "SELECT url, kind, depth, hops, redirects, attempts, cls, state FROM urls"
            " WHERE url = ?",
            (url,),
        ).fetchone()
        if row is None:
            return None
        item = Item(
            row[0],
            row[1],
            int(row[2]),
            int(row[3] or 0),
            int(row[4] or 0),
            int(row[5] or 0),
            row[6] or ("page" if row[1] == "page" else "other"),
        )
        return item, str(row[7])

    def add_payload(self, digest: str, file: str, offset: int) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO payloads (digest, file, offset) VALUES (?, ?, ?)",
            (digest, file, offset),
        )

    def payload(self, digest: str) -> tuple[str, int] | None:
        """The WARC file and the offset of the response record with this payload."""
        row = self.db.execute(
            "SELECT file, offset FROM payloads WHERE digest = ?", (digest,)
        ).fetchone()
        return (str(row[0]), int(row[1])) if row else None

    def add_cdx(self, entry: tuple[str, str, dict[str, Any]]) -> None:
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

    def add_document(self, url: str, digest: str) -> bool:
        """Whether this content of the address is new, so it gets an entity."""
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO documents (url, digest) VALUES (?, ?)", (url, digest)
        )
        return cursor.rowcount > 0

    def digest(self, digest: str) -> tuple[str, str] | None:
        row = self.db.execute(
            "SELECT url, date FROM digests WHERE digest = ?", (digest,)
        ).fetchone()
        return (row[0], row[1]) if row else None

    def fingerprint(self, digest: str, url: str) -> str | None:
        """The first URL with this page fingerprint, or ``None`` if ``url`` is the first."""
        self.db.execute(
            "INSERT OR IGNORE INTO fingerprints (digest, url) VALUES (?, ?)", (digest, url)
        )
        row = self.db.execute("SELECT url FROM fingerprints WHERE digest = ?", (digest,)).fetchone()
        return str(row[0]) if row else None

    def add_digest(self, digest: str, url: str, date: str) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO digests (digest, url, date) VALUES (?, ?, ?)",
            (digest, url, date),
        )

    def add_result(
        self,
        url: str,
        kind: str,
        status: int,
        size: int,
        record_type: str,
        ts: str,
        mime: str,
        ip: str | None,
        truncated: str | None,
    ) -> None:
        self.db.execute(
            "INSERT INTO results (url, kind, status, bytes, record_type, ts, mime, ip, truncated)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (url, kind, status, size, record_type, ts, mime, ip, truncated),
        )

    def cdx_rows(self) -> Iterator[tuple[str, str, dict[str, Any]]]:
        rows = self.db.execute("SELECT surt, ts, data FROM cdx ORDER BY surt, ts, id")
        return ((key, ts, json.loads(data)) for key, ts, data in rows)

    def page_rows(self) -> Iterator[dict[str, Any]]:
        rows = self.db.execute("SELECT data FROM pages ORDER BY id")
        return (json.loads(row[0]) for row in rows)

    def entity_counts(self) -> dict[str, int]:
        """How many entities of each kind there are."""
        (entities,) = self.db.execute("SELECT COUNT(*) FROM entities").fetchone()
        (documents,) = self.db.execute(
            # those that did not change have none
            "SELECT (SELECT COUNT(*) FROM documents)"
            " - (SELECT COUNT(*) FROM same WHERE kind = 'file')"
        ).fetchone()
        counts = {"page": int(entities) - int(documents)}
        return {**counts, "file": int(documents)} if documents else counts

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
        cls: str = "page",
        rank: int = 0,
    ) -> bool:
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO urls (url, kind, depth, via, hops, redirects, cls, rank)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (url, kind, depth, via, hops, redirects, cls, rank),
        )
        return cursor.rowcount > 0

    def rerank(self, order: dict[str, int] | None) -> None:
        """Rank the queue for ``priority`` (FR-CRW-18): ``None`` is ``replay``.

        A queue of an earlier version, or of a run with another ``priority``, continues in
        the new order; URLs queued before classes existed are ``page`` or ``other``. A URL
        that was skipped before it was queued stays without a class: :meth:`count_variants`
        tells it by that.
        """
        self.db.execute(
            "UPDATE urls SET cls = CASE kind WHEN 'page' THEN 'page' ELSE 'other' END"
            " WHERE cls IS NULL AND state != 'skipped'"
        )
        if order is None:
            self.db.execute(
                "UPDATE urls SET rank = CASE kind WHEN 'page' THEN 1 ELSE 0 END"
                " WHERE state = 'queued'"
            )
            return
        cases = " ".join("WHEN ? THEN ?" for _ in order)
        params = [value for pair in order.items() for value in pair]
        self.db.execute(
            f"UPDATE urls SET rank = CASE cls {cases} ELSE ? END WHERE state = 'queued'",
            (*params, len(order)),
        )

    def add_seed(self, url: str) -> bool:
        """Note a start URL; false when the crawl knows it already."""
        cursor = self.db.execute("INSERT OR IGNORE INTO seeds (url) VALUES (?)", (url,))
        return cursor.rowcount > 0

    def knows(self, url: str) -> bool:
        """The URL was queued or skipped before, whatever became of it."""
        row = self.db.execute("SELECT 1 FROM urls WHERE url = ?", (url,)).fetchone()
        return row is not None

    def is_seed(self, url: str) -> bool:
        row = self.db.execute("SELECT 1 FROM seeds WHERE url = ?", (url,)).fetchone()
        return row is not None

    def seed_opened(self, url: str) -> None:
        """A page or a redirect came for this address: a start URL is not awaited any more."""
        self.db.execute("UPDATE seeds SET opened = 1 WHERE url = ?", (url,))

    def awaits_seed(self) -> bool:
        """Whether a start URL has not opened yet: its redirect may still make the scope grow.

        One that failed counts too, because a resumed capture may ask for it again.
        """
        row = self.db.execute("SELECT 1 FROM seeds WHERE opened IS NULL LIMIT 1").fetchone()
        return row is not None

    def lead(self, url: str, target: str) -> None:
        """Note where the redirect of a start URL leads."""
        self.db.execute("UPDATE seeds SET target = ? WHERE url = ?", (target, url))

    def end_of(self, url: str) -> str:
        """Where the redirects of a start URL lead in the end, as far as they are known."""
        way = [url]
        while True:
            row = self.db.execute("SELECT target FROM seeds WHERE url = ?", (way[-1],)).fetchone()
            if row is None or row[0] is None or row[0] in way:
                return way[-1]
            way.append(str(row[0]))

    def seed_note(self) -> str:
        """The first start URLs, for the log, and how many more there are."""
        rows = self.db.execute("SELECT url FROM seeds ORDER BY rowid LIMIT ?", (SEED_NOTES,))
        shown = ", ".join(mask_url(str(row[0])) for row in rows)
        left = int(self.db.execute("SELECT COUNT(*) FROM seeds").fetchone()[0]) - SEED_NOTES
        return f"{shown} and {left} more" if left > 0 else shown

    def seed_rows(self) -> Iterator[str]:
        return (str(row[0]) for row in self.db.execute("SELECT url FROM seeds"))

    def skip(
        self,
        url: str,
        kind: str,
        depth: int,
        via: str | None,
        reason: str,
        hops: int = 0,
        redirects: int = 0,
    ) -> bool:
        """Note a URL that is not queued; false when the crawl knows the URL already."""
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO urls (url, kind, depth, via, hops, redirects, state, reason,"
            " ts) VALUES (?, ?, ?, ?, ?, ?, 'skipped', ?, ?)",
            (url, kind, depth, via, hops, redirects, reason, utc_now()),
        )
        return cursor.rowcount > 0

    # reasons that only a URL which was never queued has: a queue of an earlier version
    # gave such URLs a class when it was resumed, so there the class does not tell
    NEVER_QUEUED = (
        "trap:%",
        "ignore:%",
        "profile:%",
        "hook:%",
        "max_depth",
        "requisites_depth",
        "max_redirects",
    )

    def variants(self, url: str) -> int:
        """How many URLs of the path of ``url`` with a query were queued."""
        row = self.db.execute(
            "SELECT taken FROM variants WHERE host = ? AND path = ?", (url_host(url), url_path(url))
        ).fetchone()
        return int(row[0]) if row else 0

    def add_variant(self, url: str) -> None:
        self.db.execute(
            "INSERT INTO variants (host, path, taken) VALUES (?, ?, 1)"
            " ON CONFLICT (host, path) DO UPDATE SET taken = taken + 1",
            (url_host(url), url_path(url)),
        )

    def count_variants(self) -> None:
        """Count the queued URLs with a query again, whatever became of them.

        The trap guard goes by them (FR-JOB-17). A URL that was skipped before it was
        queued has no class. A frontier of an earlier version has no counts, and a run that
        was killed may have queued a URL without counting it.
        """
        never = " OR ".join("reason LIKE ?" for _ in self.NEVER_QUEUED)
        self.db.execute("DELETE FROM variants")
        self.db.execute(
            "INSERT INTO variants (host, path, taken)"
            " SELECT url_host(url), url_path(url), COUNT(*) FROM urls WHERE instr(url, '?') > 0"
            f" AND NOT (state = 'skipped' AND (cls IS NULL OR {never})) GROUP BY 1, 2",
            self.NEVER_QUEUED,
        )

    def skipped_for(self, reason: str) -> Iterator[tuple[str, str]]:
        """URLs skipped for a reason, with their kinds, in the order they were found.

        They are read in parts, so the caller may change the state of those it has got.
        """
        last = 0
        while True:
            # NOT INDEXED: the index of the queue would sort all of them for every part
            rows = self.db.execute(
                "SELECT id, url, kind FROM urls NOT INDEXED"
                " WHERE id > ? AND state = 'skipped' AND reason = ? ORDER BY id LIMIT 1000",
                (last, reason),
            ).fetchall()
            if not rows:
                return
            for number, url, kind in rows:
                yield str(url), str(kind)
                last = int(number)

    def forget_skipped(self, url: str, reason: str) -> None:
        """Ask the rules about a URL again that was skipped for ``reason`` (a LIKE pattern)."""
        self.db.execute(
            "DELETE FROM urls WHERE url = ? AND state = 'skipped' AND reason LIKE ?", (url, reason)
        )

    def unskip(self, url: str, cls: str, rank: int) -> None:
        """Queue a URL that was skipped before it was queued."""
        self.db.execute(
            "UPDATE urls SET state = 'queued', reason = NULL, ts = NULL, not_before = NULL,"
            " cls = ?, rank = ? WHERE url = ? AND state = 'skipped'",
            (cls, rank, url),
        )

    def offsite(self, url: str, via: str | None, reason: str) -> None:
        """A link not queued because of the scope: only logged (FR-CRW-10).

        Kept apart from ``urls`` so the same URL can still be queued as a requisite.
        """
        self.db.execute(
            "INSERT OR IGNORE INTO offsite (url, via, reason, ts) VALUES (?, ?, ?, ?)",
            (url, via, reason, utc_now()),
        )

    def hold(
        self,
        url: str,
        kind: str,
        depth: int,
        via: str | None,
        *,
        hops: int = 0,
        redirects: int = 0,
        cls: str | None = None,
        script: bool = False,
        page: str | None = None,
    ) -> None:
        """Write a link down that the crawl would take if a start URL led to its host.

        Unlike :meth:`offsite` this is no part of the coverage: what scripts name (``script``)
        is often no address of a page, and the links of a ``page`` outside the scope are not
        those of the site. When all start URLs have opened the scope cannot grow, and nothing is
        written: a usual capture has no such links.
        """
        if self.awaits_seed():
            self.db.execute(
                "INSERT OR IGNORE INTO held (url, kind, page, via, depth, hops, redirects, cls,"
                " script) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (url, kind, page or "", via, depth, hops, redirects, cls, script),
            )

    HELD = "SELECT id, url, kind, page, via, depth, hops, redirects, cls, script FROM held"

    def held(self) -> Iterator[Held]:
        """The links that are held, in the order they were found; the caller may drop them."""
        last = 0
        while rows := self.db.execute(
            f"{self.HELD} WHERE id > ? ORDER BY id LIMIT 500", (last,)
        ).fetchall():
            for row in rows:
                yield Held(*row)
            last = int(rows[-1][0])

    def held_at(self, url: str) -> list[Held]:
        """The links to one address that are held."""
        rows = self.db.execute(f"{self.HELD} WHERE url = ? ORDER BY id", (url,))
        return [Held(*row) for row in rows]

    def release(self, link: Held) -> None:
        """The crawl takes the link: it is not left out any more."""
        self.db.execute("DELETE FROM held WHERE id = ?", (link.id,))
        if link.kind == "requisite":
            self.db.execute("DELETE FROM offsite WHERE url = ? AND reason = ?", (link.url, OUTSIDE))

    def last_offsite(self) -> int:
        """The number of the last link that was left out; 0 when there is none."""
        return int(self.db.execute("SELECT COALESCE(MAX(rowid), 0) FROM offsite").fetchone()[0])

    def take_offsite(
        self, reason: str, wanted: Callable[[str], bool], until: int | None = None
    ) -> Iterator[tuple[str, str | None, int]]:
        """Take links back that were left out for ``reason``: URL, where it was found, depth.

        ``until`` is the number of the last one to look at, all without it.
        """
        last, end = 0, self.last_offsite() if until is None else until
        while rows := self.db.execute(
            "SELECT offsite.rowid, offsite.url, offsite.via, COALESCE(urls.depth, 0) + 1"
            " FROM offsite LEFT JOIN urls ON urls.url = offsite.via"
            " WHERE offsite.rowid > ? AND offsite.rowid <= ? AND offsite.reason = ?"
            " ORDER BY offsite.rowid LIMIT 500",
            (last, end, reason),
        ).fetchall():
            for last, url, via, depth in rows:  # the next rows start after this one
                if wanted(str(url)):
                    self.db.execute("DELETE FROM offsite WHERE rowid = ?", (last,))
                    yield str(url), via, int(depth)

    def take_one_offsite(self, reason: str, url: str) -> tuple[str | None, int] | None:
        """Take one link back that was left out for ``reason``: where it was found, depth."""
        row = self.db.execute(
            "SELECT offsite.via, COALESCE(urls.depth, 0) + 1"
            " FROM offsite LEFT JOIN urls ON urls.url = offsite.via"
            " WHERE offsite.url = ? AND offsite.reason = ?",
            (url, reason),
        ).fetchone()
        if row is None:
            return None
        self.db.execute("DELETE FROM offsite WHERE url = ?", (url,))
        return row[0], int(row[1])

    def take(self, now: float) -> Item | None:
        # retried URLs (more attempts) go after the others (FR-CRW-09), then the order of
        # priority (FR-CRW-18), then the order they were found in
        row = self.db.execute(
            "SELECT id, url, kind, depth, hops, redirects, attempts, cls FROM urls"
            " WHERE state = 'queued' AND (not_before IS NULL OR not_before <= ?)"
            " ORDER BY attempts, rank, id LIMIT 1",
            (now,),
        ).fetchone()
        if row is None:
            return None
        self.db.execute("UPDATE urls SET state = 'active' WHERE id = ?", (row[0],))
        return Item(
            row[1],
            row[2],
            int(row[3]),
            int(row[4] or 0),
            int(row[5] or 0),
            int(row[6] or 0),
            row[7] or ("page" if row[2] == "page" else "other"),
        )

    def first_time(self, key: str) -> bool:
        """Whether an answer to a browser is new to this capture."""
        cursor = self.db.execute("INSERT OR IGNORE INTO loaded (key) VALUES (?)", (key,))
        return cursor.rowcount > 0

    def has_answer(self, key: str) -> bool:
        """:meth:`first_time` was asked about this answer before."""
        row = self.db.execute("SELECT 1 FROM loaded WHERE key = ?", (key,)).fetchone()
        return row is not None

    def loaded(self, url: str, cls: str, depth: int, via: str, hops: int) -> None:
        """A page loaded a requisite itself: it is not asked for once more."""
        self.db.execute(
            "INSERT INTO urls (url, kind, depth, via, hops, cls, state, ts)"
            " VALUES (?, 'requisite', ?, ?, ?, ?, 'done', ?)"
            " ON CONFLICT (url) DO UPDATE SET state = 'done', reason = NULL, ts = excluded.ts"
            " WHERE kind = 'requisite' AND state = 'queued'",
            (url, depth, via, hops, cls, utc_now()),
        )

    def take_out_of_turn(self, url: str, now: float) -> Item | None:
        """Take one URL before those that were queued earlier; ``None`` when it does not wait
        in the queue, or waits for a retry."""
        cursor = self.db.execute(
            "UPDATE urls SET state = 'active' WHERE url = ? AND state = 'queued'"
            " AND (not_before IS NULL OR not_before <= ?)",
            (url, now),
        )
        found = self.find(url) if cursor.rowcount else None
        return found[0] if found else None

    def next_retry(self) -> float | None:
        """Time of the earliest deferred retry, if one is waiting."""
        row = self.db.execute(
            "SELECT MIN(not_before) FROM urls WHERE state = 'queued' AND not_before IS NOT NULL"
        ).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    def defer(self, url: str, not_before: float, reason: str) -> None:
        self.db.execute(
            "UPDATE urls SET state = 'queued', attempts = attempts + 1, not_before = ?,"
            " reason = ?, ts = ? WHERE url = ?",
            (not_before, reason, utc_now(), url),
        )

    def postpone(self, url: str, not_before: float) -> None:
        """Queue a URL again until ``not_before`` without counting an attempt."""
        self.db.execute(
            "UPDATE urls SET state = 'queued', not_before = ? WHERE url = ?", (not_before, url)
        )

    def pause_host(self, host: str, until: float) -> None:
        """Queued URLs of a host that does not answer wait until ``until`` (FR-CRW-09)."""
        self.db.execute(
            "UPDATE urls SET not_before = ? WHERE state = 'queued' AND url_host(url) = ?"
            " AND (not_before IS NULL OR not_before < ?)",
            (until, host, until),
        )

    def unpause_host(self, host: str, until: float) -> None:
        """URLs that waited for a host until ``until`` can be taken at once."""
        self.db.execute(
            "UPDATE urls SET not_before = NULL WHERE state = 'queued' AND not_before = ?"
            " AND url_host(url) = ?",
            (until, host),
        )

    def give_up_host(self, host: str) -> None:
        """Queued URLs of a host that was given up are skipped (FR-CRW-09)."""
        self.db.execute(
            "UPDATE urls SET state = 'skipped', reason = 'host_unreachable', ts = ?"
            " WHERE state = 'queued' AND url_host(url) = ?",
            (utc_now(), host),
        )

    def answered(self, host: str) -> bool:
        """Whether a response of the host was saved, in this run or an earlier one."""
        row = self.db.execute("SELECT 1 FROM results WHERE url_host(url) = ? LIMIT 1", (host,))
        return row.fetchone() is not None

    def done(self, url: str, state: str = "done", reason: str | None = None) -> None:
        self.db.execute(
            "UPDATE urls SET state = ?, reason = ?, ts = ? WHERE url = ?",
            (state, reason, utc_now(), url),
        )

    def ask_again(self, url: str) -> None:
        """Queue a URL that was answered in a run before this one."""
        self.db.execute(
            "UPDATE urls SET state = 'queued', reason = NULL, ts = NULL, not_before = NULL,"
            " attempts = 0 WHERE url = ? AND state = 'done'",
            (url,),
        )

    def queued(self) -> int:
        return int(
            self.db.execute("SELECT COUNT(*) FROM urls WHERE state = 'queued'").fetchone()[0]
        )

    def skipped(self) -> dict[str, int]:
        rows = self.db.execute(
            "SELECT reason, COUNT(*) FROM urls WHERE state = 'skipped' GROUP BY reason"
            " UNION ALL SELECT reason, COUNT(*) FROM offsite"
            " WHERE url NOT IN (SELECT url FROM urls) GROUP BY reason"
        )
        counts: Counter[str] = Counter(self.meta(OTHERS) or {})
        for reason, count in rows:
            counts[str(reason)] += int(count)
        return dict(counts)

    def crawl_log(self) -> Iterator[tuple[Any, ...]]:
        """Rows of ``logs/crawl.log.tsv``: fetched URLs, then failed ones."""
        yield from self.db.execute(
            "SELECT r.ts, r.status, r.bytes, r.mime, r.ip, r.url, u.via, u.depth, r.kind,"
            " r.record_type, COALESCE(r.truncated, u.reason) FROM results r"
            " LEFT JOIN urls u ON u.url = r.url"
            " ORDER BY r.id"
        )
        yield from self.db.execute(
            "SELECT ts, NULL, 0, '', '', url, via, depth, kind, '', reason FROM urls"
            " WHERE state = 'failed' ORDER BY ts, id"
        )

    def skipped_log(self) -> Iterator[tuple[Any, ...]]:
        """Rows of ``logs/skipped.tsv``: URLs not saved and why."""
        return self.db.execute(
            "SELECT ts, url, via, reason FROM urls WHERE state = 'skipped'"
            " UNION ALL SELECT ts, url, via, reason FROM offsite"
            " WHERE url NOT IN (SELECT url FROM urls) ORDER BY 1, 2"
        )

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
    attempts: int = 0
    cls: str = "page"
    """Class of the URL (FR-CRW-18): ``page``, ``frame``, a type category or ``other``."""


@dataclass
class HostHealth:
    """Failures of a host in a row since its last answer (FR-CRW-09)."""

    failures: int = 0
    urls: set[str] = field(default_factory=set)
    since: float = 0.0
    """``time.time()`` of the first failure in a row."""
    answered: bool | None = None
    """Whether the host answered in this capture; ``None`` until a failure asks."""
    paused_until: float = 0.0
    pauses: int = 0
    refused: dict[str, float] = field(default_factory=dict)
    """URLs refused in a row, with the time of the answer (FR-JOB-15)."""
    refusal: int = 0
    """The status of the last refusal."""
    block_signs: int = BLOCK_SIGNS
    checking: bool = False


@dataclass
class Stats:
    pages: int = 0
    requisites: int = 0
    revisits: int = 0
    errors: int = 0
    bytes: int = 0
    statuses: Counter[int] = field(default_factory=Counter)


class Crawl:
    fatal: ClassVar[tuple[type[Exception], ...]] = (WriteFailed,)
    """Errors of an address that end the crawl instead: no other page can be saved either. The
    address stays in the queue for the run that continues."""
    makes_entities: ClassVar[bool] = True
    """Whether its pages and documents are objects of the capture. They are not when they only
    show records that another step has (:mod:`.web_copy`)."""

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
            float(network.get("per_host_rps") or 2.0),
            int(network.get("per_host_connections") or 2),
            float(network.get("jitter") or 0.0),
            pacer=ctx.pacer,
        )
        self._memory_checked = 0.0
        self.target_url = candidate.canonical_url
        seed_lists.check_count(self._seed_lines(), opts.max_pages)
        first = next(self.start_urls(), None)
        if first is None:
            raise UsageError("no valid start URL")
        self.first_seed: str = first
        self.types = TypeFilter(opts.skip_types, opts.effective_accept_types())
        self.queue_order = opts.queue_order()
        self.ranks: dict[str, int] | None = (
            None
            if self.queue_order == "replay"
            else {name: i for i, name in enumerate(self.queue_order)}
        )
        self.stream_limit = parse_duration(opts.stream_limit)
        self._since_cookie_save = 0
        self.scope = (
            opts.scope
            if opts.scope != "auto"
            else ("page" if candidate.scope == "page" else "host")
        )
        # start URLs, including targets of their redirects, define the scope (FR-CRW-01)
        self.scope_netlocs: set[str] = set()
        self.prefixes: set[tuple[str, str]] = set()
        self.domains: set[str] = set()
        self.start_hosts: set[str] = set()
        for seed in self.start_urls():
            self._extend_scope(seed)
            self.start_hosts.add(urlsplit(seed).hostname or "")
        # whether the site is in the network of the user, an intranet; None: not known yet
        self.site_internal: bool | None = any(map(names_internal, self.start_hosts)) or None
        self.sitemap_warnings: list[str] = []
        sets: list[IgnoreSet | str] = [
            load_file(seed_lists.project_path(ctx.project_dir, name, "ignore_sets"))
            if is_file(name)
            else name
            for name in opts.ignore_sets
        ]
        self.ignore = IgnoreRules(sets)
        self.cms: cms.Found | None = None
        """The system of the site, when there is a crawl profile for it (FR-DET-14)."""
        self._cms_rules: IgnoreRules | None = None
        self.cms_due = opts.crawl_profile == "auto" and self.scope != "page"
        """Whether the first page is still to tell it."""
        if opts.crawl_profile not in ("auto", "none"):
            self._use_cms(cms.Found(self._named_profile(), ("crawl_profile",)))
        self._compile_rules()
        installed = discover_crawl_hooks()
        missing = sorted(set(opts.hooks) - set(installed))
        if missing:
            raise UsageError(
                f"crawl hooks not installed: {', '.join(missing)}; "
                f"installed: {', '.join(sorted(installed)) or 'none'}"
            )
        self.hooks: list[tuple[str, CrawlHook]] = [(name, installed[name]()) for name in opts.hooks]
        self.encoding = None if opts.remote_encoding == "auto" else opts.remote_encoding
        self.include = [re.compile(p) for p in opts.include]
        self.exclude = [re.compile(p) for p in opts.exclude]
        self._robots: dict[str, RobotsRules | None] = {}
        self._active = 0
        self._health: dict[str, HostHealth] = {}
        self.max_outage = parse_duration(opts.max_host_outage)
        self.dead_hosts: set[str] = set()
        self.lost_hosts: set[str] = set()
        """Hosts that answered, then stayed silent for ``max_host_outage``."""
        self.blocked_hosts: dict[str, int] = {}
        """Hosts of the site that refuse this client, with the status they answer."""
        self._sent: dict[str, float] = {}  # when the URLs in flight were asked for
        self._robots_refused: dict[str, int] = {}
        self._host_errors: dict[str, str] = {}  # the last failure of each host, for messages
        # the paths the log has named, up to TRAP_NOTES: their URLs are counted in the frontier
        self._trapped: set[tuple[str, str]] = set()
        # sitemaps read back from an earlier capture (FR-JOB-08): the ones other sitemaps
        # name, the ones that were read (MAX_SITEMAPS of each) and how many pages of the
        # project they listed
        self._saved_nested: set[str] = set()
        self._saved_sitemaps: set[str] = set()
        self._saved_sitemap_pages = 0
        self.sitemaps_until = math.inf
        """When reading sitemaps ends: the deadline of the capture or of the dry run."""
        self.sitemaps_left = False
        """The site has more than ``MAX_SITEMAPS`` sitemaps: those beyond were not read."""
        self.sitemaps_ended: str | None = None
        """The limit that ended the reading: ``max_pages``, ``max_bytes`` or ``max_duration``,
        which for a dry run is a time of its own."""
        self.sitemaps_unread = 0
        """The sitemaps known by then that were not read to the end."""
        self.sitemap_others = 0
        """Addresses of the sitemaps that scope, include and exclude leave out."""
        self._others_listed = 0  # of them, those that the log lists
        self._answered_before = 0
        """The last answer that the queue had before this run (:mod:`.site_absent`)."""
        self.start_failure: Exception | None = None
        """In a dry run: why the first start URL did not answer (:meth:`follow_start`)."""
        self.earlier: unchanged.EarlierSite | None = None
        """Of an incremental capture: what the captures before it have (FR-VER-02)."""
        self.stats = Stats()

    # --- the system of the site (FR-DET-14, ADR-0063) --------------------------------------

    def _compile_rules(self) -> None:
        """The ignore sets and the crawl profile, for the hosts of the start URLs."""
        self.ignore.compile(self.scope_netlocs)
        if self._cms_rules is not None:
            self._cms_rules.compile(self.scope_netlocs)

    def _named_profile(self) -> cms.Profile:
        name = self.opts.crawl_profile
        if is_file(name):
            return cms.load_file(seed_lists.project_path(self.ctx.project_dir, name, CMS))
        return cms.load(name)

    def _use_cms(self, found: cms.Found | None) -> None:
        self.cms, self.cms_due = found, False
        self._cms_rules = IgnoreRules([found.profile.ignore]) if found is not None else None
        self._compile_rules()

    def _recall_cms(self, frontier: Frontier, resuming: bool) -> None:
        """A capture keeps the profile that it started with, and one that an earlier version
        started has none: its rules do not change on the way."""
        if self.opts.crawl_profile != "auto":
            return
        if not resuming:
            frontier.set_meta(CMS, {"due": self.cms_due})
            return
        noted = frontier.meta(CMS) or {}
        if noted.get("due"):
            return
        name = str(noted.get("id", ""))
        known = name in cms.available()
        self._use_cms(cms.Found(cms.load(name), tuple(noted["evidence"])) if known else None)

    def _recognize(self, url: str, captured: Captured) -> bool:
        """Learn the system of the site from the page where the first start URL leads."""
        if captured.status != 200 or captured.mime not in HTML_TYPES:
            return False
        text = decoded_body(captured)[: cms.READ].decode("utf-8", "replace")
        self._use_cms(cms.recognize(url, captured.response_headers, text))
        return True

    def _learn_cms(self, frontier: Frontier, item: Item, captured: Captured) -> None:
        if not self.cms_due or item.url != frontier.end_of(self.first_seed):
            return
        if not self._recognize(captured.url, captured):
            return
        found = self.cms
        if found is None:
            frontier.set_meta(CMS, {"due": False})
            return
        name = found.profile.id
        frontier.set_meta(CMS, {"due": False, "id": name, "evidence": list(found.evidence)})
        self._note(
            f"the site runs on {found.profile.name} ({'; '.join(found.evidence)}): the crawl "
            f"profile {name} leaves out its service pages, crawl_profile: none turns it off"
        )

    def _of_profile(self, url: str, kind: str, via: str | None) -> bool:
        """Whether the crawl profile leaves out this link. Files of a page stay, for its looks,
        and so do a page that a sitemap names, because the site itself calls it content, and
        the page where a start URL leads."""
        if self._cms_rules is None or kind != "page" or via == "sitemap":
            return False
        return self._cms_rules.match(url) is not None and not self.frontier.is_seed(url)

    @property
    def query_variants(self) -> int:
        """``max_query_variants`` of the project, or the one of the profile when that is more
        and the project says nothing."""
        own = self.opts.max_query_variants
        if self.cms is None or "max_query_variants" in self.opts.model_fields_set:
            return own
        return max(own, self.cms.profile.max_query_variants or 0)

    # --- start URLs ----------------------------------------------------------------------

    def _seed_lines(self) -> Iterator[str]:
        """The target, ``seeds`` and the lines of ``seeds_file``, as they are written."""
        yield self.target_url
        yield from self.opts.seeds
        if self.opts.seeds_file:
            yield from seed_lists.read_file(self.ctx.project_dir, self.opts.seeds_file)

    def start_urls(self) -> Iterator[str]:
        """The start URLs of the project (FR-CRW-11); one may come twice.

        Read again every time: the crawl keeps them in the frontier, not in memory.
        """
        for line in self._seed_lines():
            for expanded in seed_lists.expand(line):
                # the same before and after the crawl knows the system of the site
                url = self.canonical(expanded, profile=False)
                if url is not None:
                    yield url

    # --- URL rules ---------------------------------------------------------------------

    def canonical(self, url: str, *, sessions: bool = True, profile: bool = True) -> str | None:
        # percent escapes of the query are kept as they are: they may be in the
        # encoding of the page the link comes from (FR-CRW-03)
        url = url.strip()
        if self.opts.escaped_fragment and "#!" in url:
            # the AJAX crawling scheme: #!state is served as ?_escaped_fragment_=state
            base, state = url.split("#!", 1)
            joiner = "&" if "?" in base else "?"
            url = f"{base}{joiner}_escaped_fragment_={quote(state, safe='/=:;,$()*@![]~')}"
        try:
            url, _ = urldefrag(encode_url(url))
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return None  # not an address, such as http://host:abc/
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        strip_sessions = sessions and self.opts.strip_session_ids
        netloc = parts.hostname.lower()
        if not netloc.isascii():
            netloc = ascii_host(netloc)  # one host, however its name is written
        elif ":" in netloc:
            netloc = f"[{netloc}]"
        if port and (parts.scheme, port) not in (("http", 80), ("https", 443)):
            netloc += f":{port}"
        names: tuple[str, ...] = tuple(self.opts.strip_params)
        if profile and sessions and self.cms is not None and self._is_own(netloc):
            names += self.cms.profile.strip_params
        query = "&".join(
            pair
            for pair in parts.query.split("&")
            if pair and not _stripped(pair, names, strip_sessions)
        )
        path = strip_path(parts.path) if strip_sessions else parts.path
        return urlunsplit((parts.scheme, netloc, path or "/", query, ""))

    def _is_own(self, netloc: str) -> bool:
        return netloc in self.scope_netlocs or _other_form(netloc) in self.scope_netlocs

    def rules(self) -> dict[str, Any]:
        """The crawl rules after expansion, shown by ``--dry-run`` (FR-CRW-12)."""
        opts = self.opts
        area: dict[str, Any] = {"hosts": sorted(self.scope_netlocs)}
        if self.scope in ("host", "prefix"):
            area["same_site"] = sorted(
                set(map(_other_form, self.scope_netlocs)) - self.scope_netlocs
            )
        if self.scope == "prefix":
            area["prefixes"] = sorted(f"{n}{p}" for n, p in self.prefixes)
        elif self.scope == "domain":
            area["domains"] = sorted(self.domains)
        elif self.scope == "page":
            area["pages"] = sorted({mask_url(url) for url in self.start_urls()})
        network = self.ctx.network or {}
        return {
            "scope": self.scope,
            **area,
            "seeds": len(set(self.start_urls())),
            "include": opts.include,
            "exclude": opts.exclude,
            "ignore_sets": [
                {"id": item.id, "patterns": len(item.patterns), "source": item.source}
                for item in self.ignore.sets
            ],
            "crawl_profile": None
            if self.cms is None
            else {
                "id": self.cms.profile.id,
                "name": self.cms.profile.name,
                "evidence": list(self.cms.evidence),
                "patterns": len(self.cms.profile.ignore.patterns),
                "strip_params": list(self.cms.profile.strip_params),
                "source": self.cms.profile.source,
            },
            "dupe_detection": opts.dupe_detection,
            "js_link_extraction": opts.js_link_extraction,
            "hooks": opts.hooks,
            "strip_params": opts.strip_params,
            "strip_session_ids": opts.strip_session_ids,
            "goal": opts.goal,
            "priority": self.queue_order,
            "skip_types": opts.skip_types,
            "accept_types": opts.effective_accept_types(),
            "stream_limit": opts.stream_limit,
            "requisites_depth": opts.requisites_depth,
            "external_requisites": opts.external_requisites,
            "external_links": opts.external_links,
            "max_redirects": opts.max_redirects,
            "max_retries": opts.max_retries,
            "retry_statuses": opts.retry_statuses,
            "robots_policy": self.robots_policy,
            "timeouts": {**DEFAULT_TIMEOUTS, **(network.get("timeouts") or {})},
            "limits": {
                "max_pages": opts.max_pages,
                "max_bytes": int(opts.max_bytes),
                "max_duration": opts.max_duration,
                "max_file_bytes": int(opts.max_file_bytes),
                "max_depth": opts.max_depth,
                "max_query_variants": self.query_variants,
            },
        }

    def _extend_scope(self, url: str) -> bool:
        """Add a start URL to the scope; whether the scope has grown."""
        known = len(self.scope_netlocs) + len(self.prefixes) + len(self.domains)
        parts = urlsplit(url)
        netloc = parts.netloc.lower()
        path = parts.path if parts.path.endswith("/") else parts.path.rsplit("/", 1)[0] + "/"
        self.scope_netlocs.add(netloc)
        if self.scope == "prefix":
            self.prefixes.add((netloc, path))
        self.domains.add((parts.hostname or "").lower().removeprefix("www."))
        return len(self.scope_netlocs) + len(self.prefixes) + len(self.domains) > known

    def add_seed(self, url: str, source: str) -> None:
        """The start URL ``source`` redirects to ``url``: the crawl scope grows from it
        (FR-CRW-01). The sitemaps are due then, also when they were read before (FR-CRW-21),
        and so are the links that were left out until now (:meth:`_take_back`)."""
        self.frontier.lead(source, url)
        if not self.frontier.add_seed(url):
            return
        netlocs = set(self.scope_netlocs)
        grown = self._extend_scope(url)
        if grown:
            self.frontier.set_meta(GROWN, self.frontier.last_offsite())
        if grown or self.frontier.end_of(self.first_seed) == url:
            self.frontier.set_meta(STARTED, False)
            self._saved_sitemap_pages = 0  # an earlier capture read them again here too
        if self.scope_netlocs != netlocs:
            self._compile_rules()
            self.ctx.events.emit(
                "log",
                level="info",
                message=f"start URL redirects to {mask_url(url)}: host added to scope",
            )

    def home(self, url: str) -> str:
        """The address of a page at the host of the project, when the link has the same host
        with ``www.`` or without it (FR-CRW-20).

        Sites write both in their links and sitemaps. The host of the project is known to
        answer, the other one may not exist, and one address for both saves a page once. A
        host that the project or a redirect of a start URL names is taken as it is written.
        """
        netloc = urlsplit(url).netloc
        if netloc in self.scope_netlocs or self.scope not in ("host", "prefix"):
            return url
        return _at_other_form(url) if _other_form(netloc) in self.scope_netlocs else url

    def in_area(self, url: str) -> bool:
        """The URL is inside the scope before include and exclude rules."""
        url = self.home(url)
        parts = urlsplit(url)
        if self.scope == "page":
            return self.frontier.is_seed(url)
        if self.scope == "domain":
            host = (parts.hostname or "").lower()
            return any(host == base or host.endswith("." + base) for base in self.domains)
        netloc = parts.netloc.lower()
        if self.scope == "prefix":
            return any(netloc == n and parts.path.startswith(p) for n, p in self.prefixes)
        return netloc in self.scope_netlocs

    def _external(self, url: str) -> bool:
        """A file at a host that is not one of the site (``external_requisites``)."""
        return urlsplit(self.home(url)).netloc.lower() not in self.scope_netlocs

    def _in_area_now(self, url: str) -> bool:
        """:meth:`in_area` for an address that another version wrote down, maybe with an
        international host in letters."""
        address = self.canonical(url)
        return address is not None and self.in_area(address)

    def in_scope(self, url: str) -> bool:
        if not self.in_area(url):
            return False
        if self.include and not _found(self.include, url):
            return False
        return not _found(self.exclude, url)

    def _guarded(self, url: str) -> bool:
        """The user did not name the host: it must not be one of the user's own network,
        unless the site is there too (FR-CRW-02)."""
        return not self.site_internal and urlsplit(url).hostname not in self.start_hosts

    def _leads_inside(self, url: str) -> bool:
        return self._guarded(url) and names_internal(urlsplit(url).hostname or "")

    def trap(self, frontier: Frontier, url: str) -> str | None:
        if len(url) > MAX_URL_LENGTH:
            return "trap:url_length"
        parts = urlsplit(url)
        segments = [s for s in parts.path.split("/") if s]
        if len(segments) > MAX_PATH_DEPTH:
            return "trap:path_depth"
        for i in range(len(segments) - 2):
            if segments[i] == segments[i + 1] == segments[i + 2]:
                return "trap:repeated_segments"
        # distinct URLs count, not links: the crawl takes max_query_variants of a path
        taken = frontier.variants(url) if parts.query else 0
        return QUERY_TRAP if taken >= self.query_variants else None

    def _queue(
        self,
        frontier: Frontier,
        url: str,
        kind: str,
        depth: int,
        via: str | None,
        hops: int = 0,
        redirects: int = 0,
        cls: str | None = None,
    ) -> None:
        """Queue a URL the rules have let through; a new one counts for the trap guard."""
        cls = cls or url_class(url, kind)
        if frontier.add(url, kind, depth, via, hops, redirects, cls, self._rank(kind, cls)):
            self._count_variant(frontier, url)

    def _count_variant(self, frontier: Frontier, url: str) -> None:
        if urlsplit(url).query:
            frontier.add_variant(url)

    def _trap_note(self, url: str) -> None:
        """Say once that the queries of a path are skipped from now on."""
        parts = urlsplit(url)
        key = (parts.netloc, parts.path)
        if key in self._trapped or len(self._trapped) >= TRAP_NOTES:
            return
        self._trapped.add(key)
        more = " (further paths are not named, see logs/skipped.tsv)"
        self._note(
            f"trap guard: {self.query_variants} URLs of "
            f"{mask_url(f'{parts.scheme}://{parts.netloc}{parts.path}')} with different "
            "queries are taken, the next ones are skipped; if they are pages of the site, "
            "raise max_query_variants: a resumed capture takes the new value and queues them"
            + (more if len(self._trapped) == TRAP_NOTES else "")
        )

    def _retake(self, frontier: Frontier) -> None:
        """Queue the URLs the trap guard skipped that the limit has room for (FR-JOB-17).

        ``max_query_variants`` may be raised when a capture is resumed, and a version that
        counted links, not URLs, skipped more than the limit says. The URLs go in the
        order they were found, as in a crawl that had this limit from its start; their
        class in the queue comes from the URL alone, the tag that linked them is not kept.
        """
        limit, taken = self.query_variants, 0
        frontier.begin()
        try:
            frontier.count_variants()
            for url, kind in frontier.skipped_for(QUERY_TRAP):
                if frontier.variants(url) >= limit:
                    continue
                cls = url_class(url, kind)
                frontier.unskip(url, cls, self._rank(kind, cls))
                frontier.add_variant(url)
                taken += 1
            frontier.commit()
        except BaseException:
            frontier.rollback()
            raise
        if taken:
            self._note(
                f"trap guard: {taken} URLs skipped as query variants are queued now "
                f"(max_query_variants {limit})"
            )

    # --- robots.txt and sitemaps -----------------------------------------------------------

    async def robots_for(self, url: str) -> RobotsRules | None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        robots_url = origin + "/robots.txt"
        rules: RobotsRules | None = None
        try:
            if self.dry_run:
                fetched = await self.ctx.http.fetch(robots_url, max_bytes=500_000)
                status, body = fetched.status, fetched.body
            else:
                result = await self._capture_and_record(robots_url)
                status = result[0].status if result else 0
                body = decoded_body(result[0]) if result else b""
                if result:
                    result[0].body_path.unlink(missing_ok=True)
            rules = self._read_robots(origin, status, body)
            if not self.dry_run:
                self._robots_answered(origin, status)
        except self.fatal:
            raise
        except Exception:
            rules = None
        self._robots[origin] = rules
        if rules is not None and rules.crawl_delay and self.robots_policy != "ignore":
            self.limiter.delays[parts.netloc.lower()] = min(rules.crawl_delay, MAX_CRAWL_DELAY)
        return rules

    def _robots_answered(self, origin: str, status: int) -> None:
        """Note a robots.txt that the site refuses now and did not refuse before (FR-JOB-15).

        Taken for a rule, it would skip the whole queue of a capture that continues.
        """
        host = urlsplit(origin).netloc.lower()
        if status and self.frontier.meta(ROBOTS + origin) is None:
            self.frontier.set_meta(ROBOTS + origin, status)
        elif self._robots_lost(origin, status) and host in self.scope_netlocs:
            self._block(host, status, [])

    def _robots_lost(self, origin: str, status: int) -> bool:
        """The site refuses a robots.txt that it gave before: the rules known stay."""
        before = self.frontier.meta(ROBOTS + origin)
        return status in (401, 403) and before is not None and before not in (401, 403)

    def _read_robots(self, origin: str, status: int, body: bytes) -> RobotsRules | None:
        """The rules of a robots.txt response; ``None`` when the site has none."""
        self._robots_refused.pop(origin, None)
        rules = read_robots(status, body)
        if rules is CLOSED:
            self._robots_refused[origin] = status
        return rules

    def robots_refusal(self, url: str) -> MaruvanError | None:
        """The error when the site refuses its robots.txt itself (FR-JOB-15)."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        status = self._robots_refused.get(origin)
        return robots_refusal(self.ctx.http, origin, status) if status else None

    async def robots_warnings(self, disallowed: str) -> list[str]:
        """In a dry run: what the robots.txt of the first start URL means for the capture.
        ``disallowed`` is said when it does not let that page be opened."""
        seed, warnings = self.first_seed, []
        robots = await self.robots_for(seed)
        if self.robots_policy != "ignore" and robots is not None and not robots.allows(seed):
            refused = self.robots_refusal(seed)
            warnings.append(str(refused) if refused is not None else disallowed)
        delay = self.crawl_delay(seed)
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
        return warnings

    def crawl_delay(self, url: str) -> float:
        rules = self._robots.get(f"{urlsplit(url).scheme}://{urlsplit(url).netloc}")
        return rules.crawl_delay if rules is not None else 0.0

    def allowed(self, url: str, kind: str) -> bool:
        if self.robots_policy == "ignore" or (
            self.robots_policy == "pages" and kind == "requisite"
        ):
            return True
        rules = self._robots.get(f"{urlsplit(url).scheme}://{urlsplit(url).netloc}")
        return rules is None or rules.allows(url)

    def _named_sitemaps(self, origin: str) -> tuple[str, ...]:
        """The sitemaps that the robots.txt of a site names."""
        rules = self._robots.get(origin)
        return rules.sitemaps if rules is not None else ()

    async def follow_start(self) -> str:
        """In a dry run: where the redirects of the first start URL lead (FR-CRW-21).

        The scope grows on the way, as in a capture. Only the headers of the answers are read.
        """
        url = self.first_seed
        for _ in range(self.opts.max_redirects):
            await self.robots_for(url)
            if not self.allowed(url, "page") and not self.opts.save_disallowed_seeds:
                break
            await self.limiter.wait_turn(urlsplit(url).netloc.lower())
            try:
                answer = await self.ctx.http.capture(
                    url,
                    retries=AUX_RETRIES,
                    max_bytes=cms.READ,
                    check=lambda answer: (
                        None if self.cms_due and not answer.location else "only its headers count"
                    ),
                    internal=not self._guarded(url),
                )
            except Exception as exc:
                log.debug("%s: %s", mask_url(url), describe_error(exc))
                self.start_failure = exc
                break
            try:
                if self.cms_due and answer.rejected is None:
                    self._recognize(url, answer)
            finally:
                answer.body_path.unlink(missing_ok=True)
            if self.site_internal is None and answer.ip:
                self.site_internal = is_internal(answer.ip)  # as _locate learns it in a capture
            moved = answer.location if 300 <= answer.status < 400 else None
            target = self.canonical(moved) if moved else None
            if target is None or target == url or self._leads_inside(target):
                break
            self._extend_scope(target)
            url = target
        self._compile_rules()
        return url

    async def sitemap_urls(self, start: str, end: str) -> AsyncIterator[list[str]]:
        """The pages of the sitemaps of the site, up to ``max_pages``, one sitemap at a time.

        ``end`` is where the redirects of the start URL lead: the site may have moved there.
        Only the pages that scope, include and exclude keep are given and count: those of one
        section may be in the last sitemap of a large site. ``MAX_SITEMAPS`` of them are taken,
        each one once (FR-CRW-21). Those beyond are not kept in memory: a capture logs them as
        skipped. Reading also ends at a limit of the capture (:attr:`sitemaps_ended`).
        :attr:`sitemap_warnings` says afterwards which sitemaps could not be read.

        A capture whose scope grows reads them once more: what it says and counts about the
        sitemaps is that of the last reading.
        """
        candidates: deque[str] = deque()
        names: set[str] = set()
        seen: set[str] = set()
        unread: list[str] = []

        def add(found: Iterable[str], via: str) -> None:
            beyond = []
            for written in found:
                name = self._sitemap_address(written)
                if name is None:
                    unread.append(f"one in {mask_url(via)} that is not an address")
                    continue
                if name in names or name in seen:
                    continue
                if len(names) < MAX_SITEMAPS:
                    names.add(name)
                    candidates.append(name)
                else:
                    beyond.append(name)
            if beyond:
                self._leave_sitemaps(beyond, via)

        listed: set[str] = set()
        usual: set[str] = set()
        for site in _sites(start, end):
            await self.robots_for(site + "/")
            named = self._named_sitemaps(site)
            listed.update(named)
            # where the system of the site puts its sitemap, when the site does not say
            places = () if named or self.cms is None else self.cms.profile.sitemaps
            places = (USUAL_SITEMAP, *places)
            usual.update(site + place for place in places)
            add([*named, *(site + place for place in places)], site + "/robots.txt")
        usual -= listed
        self.sitemaps_ended = None
        self.sitemap_others = self._others_listed = 0
        left = self.opts.max_pages
        whole = True
        others: Counter[str] = Counter()
        while candidates:
            if candidates[0] in seen:
                candidates.popleft()  # another one has led to it
                continue
            if left <= 0:
                self.sitemaps_ended = "max_pages"
            elif time.monotonic() >= self.sitemaps_until:
                self.sitemaps_ended = "max_duration"
            elif self.stats.bytes >= int(self.opts.max_bytes):
                self.sitemaps_ended = "max_bytes"
            if self.sitemaps_ended:
                break
            sitemap = candidates.popleft()
            try:
                data = await self._fetch_sitemap(sitemap, seen)
                pages, nested = parse_sitemap(data) if data is not None else ([], [])
            except ValueError as exc:
                log.debug("%s: %s", mask_url(sitemap), exc)
                if sitemap not in usual:  # many sites have none there and name none
                    unread.append(mask_url(sitemap))
                continue
            add(nested, sitemap)
            kept, whole = self._kept_pages(pages, left, others)
            if kept:
                yield kept
                left -= len(kept)
        if not whole:
            self.sitemaps_ended = "max_pages"
        self.sitemaps_unread = (not whole) + sum(name not in seen for name in candidates)
        if not self.dry_run:
            self.frontier.set_meta(OTHERS, others)
        self.sitemap_warnings = []
        if unread:
            shown = ", ".join(unread[:SITEMAP_NOTES])
            more = ", ..." if len(unread) > SITEMAP_NOTES else ""
            self.sitemap_warnings.append(
                f"sitemaps that could not be read: {len(unread)} ({shown}{more}). Of their pages "
                "the crawl finds only those that other pages link to"
            )

    def _kept_pages(
        self, pages: list[str], limit: int, others: Counter[str]
    ) -> tuple[list[str], bool]:
        """The pages of a sitemap that the project keeps, up to ``limit``, and whether these are
        all of them.

        A capture logs the first ``OTHERS_LISTED`` addresses that are left out, ``others``
        counts the next ones by reason: they may be most of a large site. As for links, an
        address that ``include`` does not name has no reason: it is not logged.
        """
        kept: list[str] = []
        listed: list[tuple[str, str]] = []
        whole = True
        for page in pages:
            judged = self._judge_listed(page)
            if judged is None:
                continue
            url, reason = judged
            if reason is None:
                whole = len(kept) < limit
                if not whole:
                    break
                kept.append(page)
                continue
            self.sitemap_others += 1
            if reason == "include":
                continue
            if self._others_listed < OTHERS_LISTED:
                self._others_listed += 1
                listed.append((url, reason))
            else:
                others[reason] += 1
        if listed and not self.dry_run:
            with self.frontier.batch():
                for url, reason in listed:
                    self.frontier.offsite(url, "sitemap", reason)
        return kept, whole

    def _judge_listed(self, raw: str) -> tuple[str, str | None] | None:
        """The address of a page that a sitemap names and the rule of the project that leaves it
        out: ``out_of_scope``, ``include`` or ``exclude``, as :meth:`_enqueue` applies them.
        ``None``: it is not an address."""
        url = self.canonical(raw)
        if url is None:
            return None
        if not _found(self.exclude, url):  # a rule may name the address as the sitemap has it
            url = self.home(url)
            if self.in_scope(url):
                return url, None
        if _found(self.exclude, url):
            return url, "exclude"
        return url, "include" if self.in_area(url) else "out_of_scope"

    def _sitemaps_due(self, frontier: Frontier, rereading: bool) -> bool:
        """Whether a resumed capture that has read its sitemaps reads them again (FR-CRW-21).

        A version before 0.6 counted all their addresses for ``max_pages``, so in a crawl of a
        part of a site it may have stopped before the pages of that part. And when other link
        rules started the capture, the addresses that are only counted are judged again too.
        """
        if not self.opts.use_sitemaps or self.scope == "page":
            return False
        others = frontier.meta(OTHERS)
        if others is None:
            return self.scope == "prefix" or bool(self.include or self.exclude)
        return rereading and bool(others)

    def _sitemap_address(self, name: str) -> str | None:
        """The address of a sitemap as it is asked for: at the host of the project
        (:meth:`home`), an international name in punycode. ``None``: it is not an address."""
        try:
            parts = urlsplit(encode_url(name))
            port = f":{parts.port}" if parts.port else ""
        except ValueError:
            return None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        if not parts.netloc.isascii():
            parts = parts._replace(netloc=ascii_host(parts.hostname) + port)
        return self.home(urlunsplit(parts))

    def _leave_sitemaps(self, urls: list[str], via: str) -> None:
        """Sitemaps beyond ``MAX_SITEMAPS``: the capture names them, a dry run only knows."""
        self.sitemaps_left = True
        if not self.dry_run:
            with self.frontier.batch():
                for url in urls:
                    self.frontier.offsite(url, via, SITEMAP_LIMIT)

    async def _fetch_sitemap(self, url: str, seen: set[str]) -> bytes | None:
        """The sitemap at ``url`` or where its redirects lead; ``seen`` gets the addresses.

        ``None`` when they lead to one that was asked for before. ``ValueError``: it cannot
        be read.
        """
        way: set[str] = set()
        try:
            if self.dry_run:
                await self.limiter.wait_turn(urlsplit(url).netloc.lower())
                fetched = await self.ctx.http.fetch(url, max_bytes=MAX_SITEMAP_BYTES)
                known = fetched.url in seen
                seen |= {url, fetched.url}
                if known:
                    return None
                if fetched.status != 200:
                    raise ValueError(f"status {fetched.status}")
                return fetched.body
            for _ in range(self.opts.max_redirects + 1):
                seen.add(url)
                way.add(url)
                result = await self._capture_and_record(url)
                if result is None:
                    raise ValueError("no answer")
                captured = result[0]
                data = decoded_body(captured) if captured.status == 200 else b""
                captured.body_path.unlink(missing_ok=True)
                if captured.status == 200:
                    return data
                if captured.status not in REDIRECT_STATUSES or not captured.location:
                    raise ValueError(f"status {captured.status}")
                url = captured.location
                if url in way:
                    break
                if url in seen:
                    return None
            raise ValueError("redirects without an end")
        except ValueError:
            raise
        except self.fatal:
            raise
        except Exception as exc:
            raise ValueError(f"{type(exc).__name__}: {exc}") from exc

    # --- capture --------------------------------------------------------------------------

    async def _ask(
        self,
        url: str,
        kind: str,
        *,
        check: Callable[[Captured], str | None] = lambda _: None,
        **options: Any,
    ) -> Captured:
        """One request; for a content that an earlier capture has the answer is an
        :class:`~.site_unchanged.Unchanged` (FR-VER-02). ``check`` may refuse an answer."""
        earlier = self.earlier.find(url, kind == "page") if self.earlier is not None else None
        if self.earlier is None or earlier is None:
            return await self._ask_whole(url, check=check, **options)
        condition = earlier.condition

        def judge(answer: Captured) -> str | None:
            not_modified = condition and answer.status == unchanged.NOT_MODIFIED
            return None if not_modified else check(answer)

        captured = await self._ask_whole(url, check=judge, headers=condition, **options)
        if not condition or captured.status != unchanged.NOT_MODIFIED:
            if unchanged.same_content(earlier, captured):
                return unchanged.Unchanged.of(captured, earlier)
            return captured
        restored = self.earlier.restore(earlier, captured, int(self.opts.max_file_bytes))
        if restored is not None:
            restored.rejected = check(restored)  # the rules of the project may be new
            return restored
        captured.body_path.unlink(missing_ok=True)
        await self.limiter.wait_turn(urlsplit(url).netloc.lower())
        return await self._ask_whole(url, check=check, **options)

    async def _ask_whole(self, url: str, **options: Any) -> Captured:
        """One request. :class:`InternalAddress` when a public site leads to the network of
        the user: a page of it could have the answer of a router saved and published."""
        if self._leads_inside(url):
            raise InternalAddress("the address is of this computer or of its network")
        # a name shows its address only when it is connected to
        refused = self.site_internal is False and self._guarded(url)
        captured = await self.ctx.http.capture(url, internal=not refused, **options)
        self._locate(self.frontier, captured)
        return captured

    def _locate(self, frontier: Frontier, captured: Captured) -> None:
        """Learn from an answer of the site whether it is in the network of the user."""
        if self.site_internal is None and captured.ip and not self._guarded(captured.url):
            self.site_internal = is_internal(captured.ip)
            frontier.set_meta(SITE_INTERNAL, self.site_internal)

    async def _capture_and_record(
        self, url: str, kind: str = "requisite"
    ) -> tuple[Captured, dict[str, str]] | None:
        host = urlsplit(url).netloc.lower()
        while (until := self._paused_until(host)) and host not in self.dead_hosts:
            await asyncio.sleep(min(until - time.time(), 1.0))  # the host is down for a while
        if host in self.dead_hosts:
            return None
        async with self.limiter.semaphore(host):
            await self.limiter.wait_turn(host)
            try:
                captured = await self._ask(
                    url, kind, max_bytes=int(self.opts.max_file_bytes), retries=AUX_RETRIES
                )
            except InternalAddress as exc:
                self.ctx.events.warning(f"{mask_url(url)}: {exc}; not saved")
                return None
            except self.fatal:
                raise
            except Exception as exc:
                self.stats.errors += 1
                self._host_failed(host, url, error_class(exc), exc)
                self.ctx.events.warning(f"{mask_url(url)}: {describe_error(exc)}")
                return None
        self._host_answered(host)
        with self.frontier.batch():
            return captured, self._record(captured, kind)

    def _host_failed(self, host: str, url: str, error: str, exc: BaseException) -> bool:
        """Count a failure; ``True`` when the host is down and its URLs wait (FR-CRW-09).

        A host that never answered (firewall, dead CDN, lost domain) is given up after
        ``DEAD_HOST_FAILURES`` failures, at once on a DNS error. A host that answered before
        is down when that many different URLs failed in a row: its URLs wait with growing
        pauses without losing attempts, and it is given up when it stays silent for
        ``max_host_outage``. There an answer that broke off is no silence: some networks cut the
        large files of a site whose pages come whole.
        """
        now = time.time()
        health = self._health.setdefault(host, HostHealth())
        if not health.failures:
            health.since = now
        health.failures += 1
        health.urls.add(url)
        problem = certificate_problem(exc)
        self._host_errors[host] = describe_error(exc) + (
            certificate_hint(problem) if problem else ""
        )
        if host in self.dead_hosts:
            return False
        if health.answered is None:
            health.answered = self.frontier.answered(host)
        if not health.answered:
            if error == "dns" or health.failures >= DEAD_HOST_FAILURES:
                self._give_up(host)
            return False
        if isinstance(exc, BrokenOff):
            self._host_answered(host)
            return False
        if len(health.urls) < DEAD_HOST_FAILURES:
            return False  # one URL that fails is a problem of that URL, not of its host
        silent = now - health.since
        if silent >= self.max_outage:
            self.lost_hosts.add(host)
            self._give_up(host, f" for {silent:.0f} s")
            return True
        if health.paused_until <= now:
            pause = min(
                HOST_PAUSE_FIRST * 2**health.pauses, HOST_PAUSE_MAX, self.max_outage - silent
            )
            health.pauses += 1
            health.paused_until = now + pause
            self.frontier.pause_host(host, health.paused_until)
            self.ctx.events.wait(
                pause,
                f"{host} does not answer ({error}): its URLs wait {pause:.0f} s; "
                f"it is given up after {self.opts.max_host_outage} of silence",
            )
        return True

    def _host_answered(self, host: str) -> None:
        """A response came: the failures of the host in a row are over."""
        health = self._health.setdefault(host, HostHealth())
        if health.pauses:
            self.ctx.events.emit(
                "log",
                level="info",
                message=f"{host} answers again after {time.time() - health.since:.0f} s",
            )
            if health.paused_until > time.time():
                self.frontier.unpause_host(host, health.paused_until)
        health.answered = True
        health.failures, health.urls, health.pauses, health.paused_until = 0, set(), 0, 0.0

    async def _judge(self, frontier: Frontier, url: str, status: int) -> None:
        """Tell a block of this client from pages that are closed to everyone (FR-JOB-15).

        Pages that answer 403 are common, so refusals alone prove nothing. After
        ``BLOCK_SIGNS`` different URLs of the site in a row, the crawl asks again for pages
        that opened before: when they are refused too, or no page of the host ever opened,
        the site refuses the client, and its other URLs are left for the next run.
        """
        host = urlsplit(url).netloc.lower()
        sent = self._sent.pop(url, 0.0)
        if host not in self.scope_netlocs:
            return  # a closed subdomain or a CDN does not stop the capture of the site
        health = self._health.setdefault(host, HostHealth())
        if status not in REFUSALS:
            # an answer to a request that was on its way before a refusal does not refute it
            health.refused = {u: at for u, at in health.refused.items() if at >= sent}
            return
        health.refusal = status
        if host in self.blocked_hosts:
            frontier.done(url, "skipped", BLOCKED)  # it was asked before the block was seen
            return
        health.refused[url] = time.monotonic()
        if len(health.refused) >= health.block_signs and not health.checking:
            await self._check_block(host, health, frontier.opened(host))

    async def _check_block(self, host: str, health: HostHealth, known: list[str]) -> None:
        """Ask again for ``known`` pages of a host that refused the last URLs (FR-JOB-15)."""
        health.checking = True
        try:
            for url in known:
                if not await self._refused(url):
                    health.refused.clear()
                    health.block_signs *= 2  # the site has closed pages: ask less often
                    return
        finally:
            health.checking = False
        if health.refused:  # empty: the site answered another URL meanwhile
            self._block(host, health.refusal, health.refused)

    async def _check_end(self) -> None:
        """A block that came with the last URLs: too few of them for :meth:`_judge`."""
        for host, health in list(self._health.items()):
            known = self.frontier.opened(host) if health.refused else []
            if known and host in self.scope_netlocs and host not in self.blocked_hosts:
                await self._check_block(host, health, known)

    def _block(self, host: str, status: int, refused: Iterable[str]) -> None:
        self.blocked_hosts[host] = status
        self.frontier.block_host(host, refused)
        self.ctx.events.warning(
            f"{host} refuses every request (HTTP {status}): the crawl stops asking it"
        )

    async def _refused(self, url: str) -> bool:
        """Whether a page that opened is refused now. Silence is not a refusal: the rules of an
        outage judge it."""
        return await self._status_now(url) in REFUSALS

    async def _status_now(self, url: str) -> int:
        """Ask once more for a page that opened; only the status counts, it is not saved.
        0 without an answer."""
        host = urlsplit(url).netloc.lower()
        async with self.limiter.semaphore(host):
            await self.limiter.wait_turn(host)
            try:
                captured = await self.ctx.http.capture(
                    url, max_bytes=int(self.opts.max_file_bytes), retries=AUX_RETRIES
                )
            except self.fatal:
                raise
            except Exception:
                return 0
        captured.body_path.unlink(missing_ok=True)
        return captured.status

    def _refused_at_once(self, error: MaruvanError) -> MaruvanError:
        """The error of a site that refused the first requests; the next run starts over."""
        if isinstance(error, Blocked) and not self.frontier.opened():
            error.nothing_saved = True
        return error

    def _refusal_note(self, blocked: list[str], left: int) -> str:
        """Why the crawl of a site that refuses this client stopped, and what to do."""
        shown = ", ".join(f"{host} (HTTP {self.blocked_hosts[host]})" for host in blocked)
        login = "check that the login has not ended, or " if self.logged_in(self.first_seed) else ""
        proxy = proxy_hint(self.ctx.http.proxied(self.first_seed))
        return (
            f"the site started to refuse requests: {shown}; {left} URLs are left. Run the same "
            f"command later to continue; {login}{proxy}"
        )

    def _paused_until(self, host: str) -> float:
        """When the URLs of a host that does not answer may be tried again; 0 if now."""
        health = self._health.get(host)
        return health.paused_until if health and health.paused_until > time.time() else 0.0

    def _give_up(self, host: str, silence: str = "") -> None:
        # stop waiting on a host that does not answer
        self.dead_hosts.add(host)
        self.frontier.give_up_host(host)
        self.ctx.events.warning(f"{host} does not respond{silence}; its remaining URLs are skipped")

    def _host_waits(self, frontier: Frontier, url: str, host: str) -> bool:
        """Settle a URL of a given-up host, or queue it again while its host is down."""
        if host in self.dead_hosts:
            frontier.done(url, "skipped", "host_unreachable")
            return True
        if host in self.blocked_hosts:
            frontier.done(url, "skipped", BLOCKED)
            return True
        if until := self._paused_until(host):
            frontier.postpone(url, until)
            return True
        return False

    def _failures(self, hosts: list[str]) -> str:
        """The last failure of each given-up host, for the final message."""
        return "; ".join(f"{host}: {self._host_errors.get(host, 'no answer')}" for host in hosts)

    async def _fetch(self, frontier: Frontier, item: Item) -> Captured | None:
        """Fetch a queued URL. ``None``: the URL is settled (failed, skipped or deferred)."""
        url = item.url
        host = urlsplit(url).netloc.lower()
        if self._host_waits(frontier, url, host):
            return None
        async with self.limiter.semaphore(host):
            await self.limiter.wait_turn(host)
            if self._host_waits(frontier, url, host):  # the host went down meanwhile
                return None
            extra = sum(self._hook(name, hook.wait_time, 0.0, url) for name, hook in self.hooks)
            if extra > 0:  # hooks may only slow the crawl down (FR-AGT-07)
                await asyncio.sleep(min(extra, MAX_HOOK_WAIT))
            self._sent[url] = time.monotonic()
            try:
                captured = await self._ask(
                    url,
                    item.kind,
                    max_bytes=int(self.opts.max_file_bytes),
                    retries=0,
                    check=lambda response: self._check_response(item, response),
                    stream_limit=self.stream_limit,
                )
            except InternalAddress:
                frontier.done(url, "skipped", INTERNAL)
                return None
            except self.fatal:
                raise
            except Exception as exc:
                error = error_class(exc)
                for name, hook in self.hooks:
                    self._hook(name, hook.on_error, None, url, error)
                if self._host_failed(host, url, error, exc):
                    # the host is down: the URL waits for it without losing an attempt
                    if host in self.dead_hosts:
                        frontier.done(url, "skipped", "host_unreachable")
                    else:
                        frontier.postpone(url, self._health[host].paused_until)
                    return None
                retry = error in ("timeout", "network") and host not in self.dead_hosts
                if retry and item.attempts < self.opts.max_retries:
                    frontier.defer(url, time.time() + self._retry_delay(item, None), error)
                    return None
                self.stats.errors += 1
                frontier.done(url, "failed", f"failed:{error}")
                self.ctx.events.warning(f"{mask_url(url)}: {describe_error(exc)}")
                return None
        self._host_answered(host)
        if captured.rejected:
            captured.body_path.unlink(missing_ok=True)
            frontier.done(url, "skipped", captured.rejected)
            return None
        if captured.status in self.opts.retry_statuses and item.attempts < self.opts.max_retries:
            captured.body_path.unlink(missing_ok=True)
            delay = self._retry_delay(item, captured.header("retry-after"))
            frontier.defer(url, time.time() + delay, f"status:{captured.status}")
            return None
        return captured

    def _check_response(self, item: Item, response: Captured) -> str | None:
        # only a successful body is judged by type: redirects and errors pass as they are
        if 200 <= response.status < 300 and (
            reason := self.types.by_mime(response.mime, response.url)
        ):
            return reason
        view = self._hook_view(item, response, None)
        for name, hook in self.hooks:
            reason = self._hook(name, hook.check_response, None, view)
            if reason:
                return f"hook:{name}:{reason}"
        return None

    def _hook_view(self, item: Item, captured: Captured, body: bytes | None) -> HookResponse:
        return HookResponse(
            url=captured.url,
            kind=item.kind,
            depth=item.depth,
            status=captured.status,
            mime=captured.mime,
            headers=tuple(captured.response_headers),
            body=body,
        )

    def _hook(self, name: str, method: Any, default: Any, *args: Any) -> Any:
        """Call a hook; a failing hook is reported and treated as if it changed nothing."""
        try:
            return method(*args)
        except Exception as exc:
            self.ctx.events.warning(f"crawl hook {name}: {describe_error(exc)}")
            return default

    def _retry_delay(self, item: Item, retry_after: str | None) -> float:
        try:
            asked = float(retry_after) if retry_after else 0.0
        except ValueError:
            asked = 0.0
        backoff = self.ctx.http.backoff * 2**item.attempts
        return float(min(max(asked, backoff), MAX_RETRY_DELAY))

    def _record(self, captured: Captured, kind: str) -> dict[str, str]:
        recorder = self.ctx.recorder
        assert recorder is not None
        if isinstance(captured, unchanged.Unchanged):
            return self._record_unchanged(captured, kind)
        digest = unchanged.digest_of(captured)
        previous = self.frontier.digest(digest)
        if (
            previous is not None
            and captured.method == "GET"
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
                ip_address=captured.ip,
                date=captured.date,
            )
            record_type = "revisit"
        else:
            with captured.body_path.open("rb") as payload:
                ids = recorder.write_exchange(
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
                    request_body=captured.request_body,
                    date=captured.date,
                )
            record_type = "response"
        self._index(captured, kind, ids, digest, record_type)
        return ids

    def _record_unchanged(self, captured: unchanged.Unchanged, kind: str) -> dict[str, str]:
        """Record that the content is that of an earlier capture (FR-VER-02)."""
        recorder, earlier = self.ctx.recorder, captured.earlier
        assert recorder is not None and earlier is not None
        answer = unchanged.came(captured)
        ids = recorder.write_revisit(
            method="GET",
            url=captured.url,
            request_headers=captured.request_headers,
            status=answer.status,
            reason=answer.reason,
            http_version=answer.http_version,
            response_headers=answer.response_headers,
            payload_digest=earlier.digest,
            refers_to_url=earlier.content.captured.url,
            refers_to_date=earlier.content.date,
            refers_to=earlier.content.record_id,
            not_modified=answer.status == unchanged.NOT_MODIFIED,
            ip_address=captured.ip,
            date=captured.date,
        )
        self._index(captured, kind, ids, earlier.digest, "revisit")
        return ids

    def _index(
        self, captured: Captured, kind: str, ids: dict[str, str], digest: str, record_type: str
    ) -> None:
        """Enter a recorded response into the index, the crawl log and the totals."""
        came = unchanged.came(captured)  # a content that the site did not send is not counted
        earlier = captured.earlier if isinstance(captured, unchanged.Unchanged) else None
        original = record_type == "response" and captured.method == "GET"
        if original and captured.status == 200 and captured.size > 0:
            self.frontier.add_digest(digest, captured.url, ids["date"])
        self.stats.bytes += came.size
        self.frontier.add_cdx(
            index_entry(
                # WARC masks secret URL parameters: so do the index, pages, entities and logs
                url=mask_url(captured.url),
                warc_date=ids["date"],
                mime=captured.mime,
                status=came.status,
                digest=digest,
                length=ids["length"],
                offset=ids["offset"],
                filename=ids["file"],
                record_type=record_type,
                method=captured.method,
                request_type=next(
                    (v for name, v in captured.request_headers if name.lower() == "content-type"),
                    None,
                ),
                request_body=captured.request_body,
                earlier=(
                    earlier_line(earlier.capture_id, earlier.records)
                    if earlier is not None
                    else None
                ),
            )
        )
        self.frontier.add_result(
            self._address(captured),
            kind,
            came.status,
            came.size,
            record_type,
            ids["date"][:19] + "Z",
            captured.mime,
            captured.ip,
            captured.truncated,
        )
        ids["record_type"] = record_type
        self._document(captured, ids, digest)

    def _address(self, captured: Captured) -> str:
        """The address that a response answers, as the queue has it."""
        return captured.url

    def _document(self, captured: Captured, ids: dict[str, str], digest: str) -> None:
        """A saved document becomes an entity, so the search finds it (FR-SRCH-02)."""
        name = saved_document(captured) if self.makes_entities else None
        if name is None or not captured.size:
            return
        if not self.frontier.add_document(mask_url(captured.url), digest):
            return
        if isinstance(captured, unchanged.Unchanged):
            unchanged.add(self.frontier.db, "file", captured, name)
        else:
            self.frontier.add_entity(
                document_entity(captured, name, **self._origin(new_id("ent"), ids))
            )

    def _origin(self, entity_id: str, ids: dict[str, str]) -> dict[str, Any]:
        """What the entity of a saved response says of the capture and of its record."""
        return {
            "entity_id": entity_id,
            "project_id": self.ctx.project_id,
            "capture_id": self.ctx.capture_id,
            # a response read back from an earlier capture was first seen there (FR-JOB-08)
            "first_seen": ids.get("capture_id"),
            "raw_ref": {
                "capture_id": self.ctx.capture_id,
                "artifact": f"data/web/archive/{ids['file']}",
                "locator": f"offset:{ids['offset']}",
            },
        }

    # --- main loop ------------------------------------------------------------------------

    async def run(self) -> RunOutput:
        package = self.ctx.require_package()
        frontier = Frontier(package.tmp / "frontier.sqlite")
        self.frontier = frontier
        resuming = frontier.resumed
        # FR-JOB-08: a capture that continues an earlier one keeps here how far it has
        # read the responses of that capture back
        continued: dict[str, Any] | None = frontier.meta(CONTINUED)
        incremental = self.ctx.previous.incremental  # it does not need the copies either
        if continued is None and not resuming and self.opts.continue_partial and not incremental:
            try:
                continued = await self._adopt(frontier, package)
            except BaseException:
                frontier.close()
                raise
        replaying = continued is not None and not continued["done"]
        # start URLs, robots.txt and sitemaps are due, also when the run before was stopped
        # while it queued them (FR-JOB-06); a queue of an earlier version has no such mark
        starting = not resuming or replaying or frontier.meta(STARTED) is False
        if starting:
            frontier.set_meta(STARTED, False)
        # FR-CRW-14: a capture that other link rules started has its saved pages read
        # again; the files are listed before the WARC file of this run is opened
        links: dict[str, Any] | None = frontier.meta(LINKS)
        if not resuming:
            links = {"rules": LINK_RULES, "done": True}
            frontier.set_meta(LINKS, links)
        elif links is None or links.get("rules") != LINK_RULES:
            archive = package.data / "web" / "archive"
            links = {
                "rules": LINK_RULES,
                "files": sorted(path.name for path in archive.glob("*.warc.gz")),
                "file": 0,
                "offset": 0,
                "records": 0,
                "done": False,
            }
            frontier.set_meta(LINKS, links)
        rereading = not links["done"]
        self._recall_cms(frontier, resuming)
        if not starting and self._sitemaps_due(frontier, rereading):
            starting = True
            frontier.set_meta(STARTED, False)
        if resuming:
            self.stats = frontier.totals()
            try:
                self._retake(frontier)
            except BaseException:
                frontier.close()
                raise
            self.ctx.events.emit(
                "log",
                level="info",
                message=(
                    f"resuming crawl: {self.stats.pages} pages saved, {frontier.queued()} queued"
                ),
            )
        pages_before = self.stats.pages
        frontier.rerank(self.ranks)  # FR-CRW-18: a resumed queue follows this priority
        try:
            self.ctx.start_warc("web/archive", prefix="maruvan")
        except BaseException:
            frontier.close()  # Windows does not delete an empty capture with an open file
            raise
        limits = Limits(
            max_pages=self.opts.max_pages,
            max_bytes=int(self.opts.max_bytes),
            deadline=time.monotonic() + parse_duration(self.opts.max_duration),
        )
        self.cookie_path = package.tmp / "cookies.lwp"  # FR-NET-11: survives a resume
        if resuming:
            restored = self.ctx.http.load_cookies(self.cookie_path)
            if restored:
                self.ctx.events.emit(
                    "log", level="debug", message=f"cookie jar restored: {restored} cookies"
                )
        try:
            if incremental:
                await self._know_earlier(package)
            if self.site_internal is None:
                self.site_internal = frontier.meta(SITE_INTERNAL)
            for url in frontier.seed_rows():  # targets of seed redirects of an earlier run
                self._extend_scope(url)
            self._compile_rules()
            if continued is not None and replaying:
                # the earlier capture holds the responses of the start URLs: they are queued
                # before it is read, and robots.txt is asked after it, as the site has it now
                for seed in self.start_urls():
                    frontier.add_seed(seed)
                    self._queue(frontier, seed, "page", 0, None)
                await self._replay(frontier, package, continued)
                pages_before = self.stats.pages
            if rereading:
                await self._reread(frontier, package, links)
            self._answered_before = absent.last_answer(frontier.db)
            if replaying or rereading:
                # reading saved responses is not crawling: max_duration counts from here
                limits.deadline = time.monotonic() + parse_duration(self.opts.max_duration)
            for seed in self.start_urls() if starting else []:
                frontier.add_seed(seed)
                saved = frontier.find(seed) if resuming and not replaying else None
                if saved is not None and saved[1] == "done":
                    continue  # the sitemaps are read again, not the start URLs
                await self.robots_for(seed)
                if (
                    not self.allowed(seed, "page")
                    and not self.opts.save_disallowed_seeds
                    and urlsplit(seed).netloc.lower() not in self.blocked_hosts
                ):
                    if (refused := self.robots_refusal(seed)) is not None:
                        raise self._refused_at_once(refused)
                    self._disallowed_start(frontier, seed)
                    continue
                self._queue(frontier, seed, "page", 0, None)
            if starting:
                self.ctx.events.emit(
                    "log",
                    level="info",
                    message=(
                        f"crawling {frontier.seed_note()} (scope {self.scope}, "
                        f"robots {self.robots_policy}{self._goal_note()}; "
                        f"limits: {self.opts.max_pages} pages, "
                        f"{self.opts.max_bytes.human_readable(decimal=True, separator=' ')}, "
                        f"{self.opts.max_duration})"
                    ),
                )
            sitemaps = self.opts.use_sitemaps and self.scope != "page" and not self.blocked_hosts
            if sitemaps and starting:
                await self._begin(frontier, limits)
            elif not self.blocked_hosts:
                frontier.set_meta(STARTED, True)
            await self._crawl(frontier, limits)
            learned = not self.blocked_hosts and await self._learn(package)
            if learned and limits.stop_reason is None and self._ask_about_known(frontier):
                await self._crawl(frontier, limits)
            if limits.stop_reason is None:
                await self._check_end()
            queued_left = frontier.queued()
            skipped = frontier.skipped()
            totals = frontier.totals()
            # hosts of the site itself (start URLs and their redirects) that were given up;
            # a dead host of an external requisite only shows in coverage.skipped
            unreachable = sorted(self.dead_hosts & self.scope_netlocs)
            if unreachable and not totals.pages:
                # not a capture of the site: nothing of it was saved (exit code 8)
                raise Unavailable(
                    "the site cannot be reached, nothing was saved: " + self._failures(unreachable)
                )
            if not frontier.opened() and (start := frontier.refused_start()) is not None:
                # FR-JOB-15: a page that says "access denied" is not a capture of the site
                raise self._refused_at_once(self.ctx.http.refusal(*start))
            blocked = sorted(self.blocked_hosts.keys() & self.scope_netlocs)
            if blocked and limits.stop_reason is None:
                # the runner keeps the partial capture; the next run asks for the rest
                raise Blocked(self._refusal_note(blocked, skipped.get(BLOCKED, 0)))
            lost = sorted(self.lost_hosts & self.scope_netlocs)
            if lost and limits.stop_reason is None and totals.pages > pages_before:
                # FR-JOB-07: the site went away for a while; the runner keeps the partial
                # capture with its queue, and a run that saves nothing new finishes it
                raise ConnectionLost(
                    f"the site stopped answering, {skipped.get('host_unreachable', 0)} URLs are "
                    "left; run the same command later, when it answers again, to continue: "
                    + self._failures(lost)
                )
            whole = learned and await self._settle_known(frontier)
            entities = frontier.entity_counts()
            self._write_raw(frontier, package)
            # logs are written first: the datapackage of the WACZ lists them (FR-CRW-10),
            # with the closed WARC files
            logs = write_logs(frontier, package.data / "web" / "logs")
            if self.ctx.recorder is not None:
                self.ctx.recorder.close()
            written = WebIndex(package.data / "web").write(
                title=self.ctx.warc_info.get("description", "Website"),
                main_page=mask_url(self.first_seed),
                entries=frontier.cdx_rows(),
                pages=self._page_rows(frontier),
            )
        finally:
            self.ctx.http.save_cookies(self.cookie_path)
            frontier.close()
        roles = {"pages.jsonl": "pages", "index.cdxj": "cdxj"}
        for path in written:
            package.register(path.relative_to(package.data).as_posix(), roles.get(path.name, "raw"))
        for path in logs:
            package.register(path.relative_to(package.data).as_posix(), "log")
        partial = limits.stop_reason is not None or bool(unreachable)
        coverage: dict[str, Any] = {
            "complete": not partial,
            "scope": self.scope,
            "skipped": [
                {"reason": reason, "count": count} for reason, count in sorted(skipped.items())
            ],
            # a crawl proves nothing about what it did not find, so it claims no area: it asks
            # about each page that was known (FR-VER-04)
            "checked": [] if whole else None,
        }
        if self.opts.goal != "replay" or self.opts.priority is not None:
            coverage["goal"] = self.opts.goal  # FR-CRW-19: not a capture made for replay
            coverage["priority"] = self.queue_order
        if self.cms is not None:
            coverage["crawl_profile"] = self.cms.profile.id  # FR-DET-14: whose rules applied
        if limits.stop_reason is not None:
            coverage["stopped_by"] = limits.stop_reason
            coverage["queued_left"] = queued_left
        if unreachable:
            coverage["unreachable_hosts"] = unreachable
        if blocked:
            coverage["blocked_hosts"] = blocked
        if continued is not None:
            # FR-JOB-08: the WARC files of that capture are part of this one
            coverage["continues"] = {
                "capture_id": continued["capture_id"],
                "responses": continued["records"],
            }
            for name in continued["files"]:
                package.register(f"web/archive/{name}", "warc", "application/warc")
        output = RunOutput(
            entities=saved_entities(package.tmp / "frontier.sqlite"),
            checked=(
                absent.saved_lines(package.tmp / "frontier.sqlite")
                if learned or incremental
                else None
            ),
            stats={
                "entities": entities,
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
            parent_capture_id=(
                continued["capture_id"] if continued is not None else self.ctx.previous.parent
            ),
            mode=self.ctx.previous.mode,
        )
        messages = []
        if unreachable:
            messages.append(
                "the site stopped responding, the rest of it was not saved (see coverage): "
                + self._failures(unreachable)
            )
        if blocked:
            messages.append(self._refusal_note(blocked, skipped.get(BLOCKED, 0)))
        if limits.stop_reason is not None:
            messages.append(
                f"stopped: {limits.stop_reason} reached, {queued_left} URLs left in the queue; "
                f"raise the limit in the strategy options to save more; {self._next_run()}"
            )
        if messages:
            output.message = "; ".join(messages)
        return output

    def _disallowed_start(self, frontier: Frontier, seed: str) -> None:
        """A start URL that robots.txt does not let the crawl open."""
        raise UsageError(
            f"robots.txt disallows {mask_url(seed)}; set the strategy option "
            "save_disallowed_seeds: true to save it anyway, "
            "or network.robots_policy: ignore (ADR-0006)"
        )

    def _page_rows(self, frontier: Frontier) -> Iterator[dict[str, Any]]:
        """The pages; one that was outside the scope when it was read may belong to the site."""
        for row in frontier.page_rows():
            if row.get("external") and self._in_area_now(row["url"]):
                del row["external"]
            yield row

    def _next_run(self) -> str:
        """What the next run does with a capture that a limit stopped."""
        if self.opts.continue_partial:
            return "the next run goes on from this capture (continue_partial)"
        return (
            "with continue_partial: true the next run goes on from this capture "
            "instead of downloading it again"
        )

    def _write_raw(self, frontier: Frontier, package: PackageWriter) -> None:
        """What only the crawl knows and its normalizer needs: here the WARC files have all."""

    async def _know_earlier(self, package: PackageWriter) -> None:
        """Learn what the captures before have, for a capture of only what changed."""
        path = package.tmp / "frontier.sqlite"
        count = await asyncio.to_thread(unchanged.load, path, self.ctx, self.encoding)
        self.earlier = unchanged.EarlierSite(self.ctx.previous, self.frontier.db, package.tmp)
        if count:
            self._note(f"the captures before have {count} versions of pages and documents")

    # --- the pages that earlier captures had (FR-VER-04, ADR-0049) -------------------------

    async def _learn(self, package: PackageWriter) -> bool:
        """Read from the history of the project what the captures before had."""
        path = package.tmp / "frontier.sqlite"
        try:
            await asyncio.to_thread(absent.learn, path, self.ctx.previous)
        except HistoryUnavailable as exc:
            self.ctx.events.warning(f"it is not known whether the missing pages are deleted: {exc}")
            return False
        return True

    def _ask_about_known(self, frontier: Frontier) -> bool:
        """Queue the known addresses that no link led to, under the rules of the project, and
        those that another run got a 404 for. Whether there are any."""
        depth = self.opts.max_depth or 1  # how far they are from a start URL is not known
        queued = frontier.queued()
        for url, answered in absent.unanswered(frontier.db, self._answered_before):
            if answered:
                frontier.ask_again(url)
            elif self._still_wanted(url) and not absent.opens_elsewhere(frontier.db, url):
                self._enqueue(frontier, url, "page", depth, absent.EARLIER)
        asked = frontier.queued() - queued
        if asked:
            self._note(
                f"{asked} addresses of earlier captures were not found by links: "
                "asking the site about them"
            )
        return asked > 0

    def _still_wanted(self, url: str) -> bool:
        """Whether a known address is one that this project could find: the options may have
        changed since. The queue takes care of the other rules."""
        if "_escaped_fragment_=" in url and not self.opts.escaped_fragment:
            return False
        return self.in_scope(url) and self.canonical(url) == url

    async def _settle_known(self, frontier: Frontier) -> bool:
        """Judge the answers about the known addresses: whether all of them say something."""
        trusted = {}
        for host in absent.doubted_hosts(frontier.db, self._answered_before):
            opened = [] if host in self.dead_hosts else frontier.opened(host)
            trusted[host] = bool(opened) and 200 <= await self._status_now(opened[-1]) < 300
            if not trusted[host]:
                self.ctx.events.warning(
                    f"{host} answers that known pages do not exist, but "
                    + ("the page that opened last does not open now" if opened else "none opens")
                    + ": this does not count as a deletion, the next capture asks again"
                )
        with frontier.batch():
            return absent.settle(frontier.db, self._answered_before, trusted)

    # --- continuing a capture that stopped early (FR-JOB-08) -----------------------------

    def _note(self, message: str) -> None:
        self.ctx.events.emit("log", level="info", message=message)

    def earlier_capture(self) -> tuple[Path, dict[str, Any]] | None:
        """The latest finished capture of the project, if it stopped before the end."""
        folder = self.ctx.captures_dir
        found: tuple[Path, dict[str, Any]] | None = None
        for path in sorted(folder.iterdir(), reverse=True) if folder and folder.is_dir() else []:
            if not path.is_dir() or path.name.endswith((".partial", ".abandoned")):
                continue
            try:
                manifest = json.loads((path / "maruvan.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(manifest, dict):
                found = (path, manifest)
                break
        if found is None:
            self._note("continue_partial: the project has no earlier capture, starting a new one")
            return None
        path, manifest = found
        if (manifest.get("strategy") or {}).get("id") != WebSiteHttp.id:
            reason = "was made by another strategy"
        elif manifest.get("status") != "partial":
            reason = "is complete"
        elif is_incremental(manifest):
            reason = "has only what changed since the one before"
        elif (manifest.get("project") or {}).get("canonical_url") != mask_url(self.target_url):
            reason = "has another start URL"
        elif access_of(stored_project(path)) != self.ctx.previous.access:
            reason = "was made with other credentials"  # another account may see something else
        elif not any((path / "data" / "web" / "archive").glob("*.warc.gz")):
            reason = "has no WARC files"
        else:
            return found
        self._note(
            f"continue_partial: the latest capture {manifest.get('capture_id') or path.name} "
            f"{reason}, starting a new one"
        )
        return None

    def _reached(self, manifest: dict[str, Any]) -> str | None:
        """Why a capture cannot be continued under the limits of this run."""
        stats = manifest.get("stats") or {}
        for option, limit, saved, unit in (
            ("max_pages", self.opts.max_pages, stats.get("pages"), "pages"),
            ("max_bytes", int(self.opts.max_bytes), stats.get("bytes"), "bytes"),
        ):
            if isinstance(saved, int) and saved >= limit:
                return (
                    f"capture {manifest.get('capture_id')} has {saved} {unit} and {option} "
                    f"is {limit}; raise {option} in the strategy options to save more"
                )
        return None

    def continued_plan(self, manifest: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
        """What a dry run says about the capture the run would continue."""
        stats, coverage = manifest.get("stats") or {}, manifest.get("coverage") or {}
        reached = self._reached(manifest)
        if reached:
            warnings.append(f"continue_partial: {reached}")
        return {
            "capture_id": manifest.get("capture_id"),
            "pages": stats.get("pages"),
            "bytes": stats.get("bytes"),
            "stopped_by": coverage.get("stopped_by"),
            "queued_left": coverage.get("queued_left"),
        }

    async def _adopt(self, frontier: Frontier, package: PackageWriter) -> dict[str, Any] | None:
        """Copy the WARC files of the capture to continue into this one.

        Returns the state of reading them back, which the frontier keeps, or ``None`` when
        there is nothing to continue. The earlier capture is only read.
        """
        earlier = self.earlier_capture()
        if earlier is None:
            return None
        path, manifest = earlier
        capture_id = str(manifest.get("capture_id") or path.name)
        reached = self._reached(manifest)
        if reached:
            # the crawl would stop at once, with one more copy of what is saved
            raise UsageError(f"continue_partial: {reached}")
        files = sorted((path / "data" / "web" / "archive").glob("*.warc.gz"))
        size = sum(file.stat().st_size for file in files)
        space = disk_space(package.root)
        if size > space.usable:
            raise MaruvanError(
                f"continue_partial: the WARC files of capture {capture_id} take "
                f"{gigabytes(size)}, but the disk of {space.path} has {gigabytes(space.free)} "
                f"free and keeps {gigabytes(space.reserve)} free (FR-JOB-09); free space or "
                "use another storage"
            )
        self._note(
            f"continuing capture {capture_id}: copying {len(files)} WARC files ({size} bytes)"
        )
        archive = package.path("web/archive/.keep").parent
        for file in files:
            target = archive / file.name
            if target.exists() and target.stat().st_size == file.stat().st_size:
                continue  # copied by a run that was interrupted
            part = package.tmp / f"{file.name}.copy"
            await asyncio.to_thread(shutil.copyfile, file, part)
            os.replace(part, target)
        state: dict[str, Any] = {
            "capture_id": capture_id,
            "files": [file.name for file in files],
            "file": 0,
            "offset": 0,
            "records": 0,
            "done": False,
        }
        frontier.set_meta(CONTINUED, state)
        return state

    async def _replay(
        self, frontier: Frontier, package: PackageWriter, state: dict[str, Any]
    ) -> None:
        """Read the copied WARC files back instead of asking the site again.

        The records go through the crawl in the order they were written, so links are
        found, and the queue is filled, as in the capture that is continued. Nothing is
        requested here. The position is saved with every batch: an interrupted run goes on
        from it.
        """
        archive = package.data / "web" / "archive"
        names: list[str] = state["files"]
        first, start, records = int(state["file"]), int(state["offset"]), int(state["records"])
        self._note(
            f"continuing capture {state['capture_id']}: reading its saved responses "
            f"({len(names) - first} WARC files)"
        )
        frontier.begin()
        try:
            for number in range(first, len(names)):
                path = archive / names[number]
                for saved in saved_responses(path, package.tmp, start=start):
                    captured = saved.captured
                    try:
                        self._take(frontier, saved, archive, package.tmp)
                    except Exception as exc:
                        # a response the parser cannot handle: note it and go on
                        self.stats.errors += 1
                        frontier.done(captured.url, "failed", "error")
                        self.ctx.events.warning(f"{mask_url(captured.url)}: {describe_error(exc)}")
                        log.debug("failed to read back %s", mask_url(captured.url), exc_info=exc)
                    finally:
                        captured.body_path.unlink(missing_ok=True)
                    records += 1
                    if records % REPLAY_BATCH == 0:
                        state.update(file=number, offset=saved.end, records=records)
                        frontier.set_meta(CONTINUED, state)
                        frontier.commit()
                        self.ctx.events.progress(
                            "continue",
                            done=self.stats.pages,
                            bytes_=self.stats.bytes,
                            current=mask_url(captured.url),
                        )
                        await asyncio.sleep(0)  # a cancel gets in between two batches
                        frontier.begin()
                start = 0
                state.update(file=number + 1, offset=0, records=records)
            state["done"] = True
            frontier.set_meta(CONTINUED, state)
            frontier.commit()
        except BaseException:
            frontier.rollback()
            raise
        # the live crawl asks robots.txt again: the rules read back may be out of date
        self._robots.clear()
        self.stats = frontier.totals()
        self._note(
            f"capture {state['capture_id']} continued: {records} saved responses taken "
            f"({self.stats.pages} pages), {frontier.queued()} URLs in the queue"
        )

    def _take(self, frontier: Frontier, saved: Saved, archive: Path, tmp: Path) -> None:
        """One saved record: into the index, and through the crawl when its URL is queued."""
        captured = saved.captured
        self._locate(frontier, captured)
        self._take_saved_back(frontier, captured.url)
        if captured.status in REFUSALS and frontier.find(captured.url) is not None:
            # the site may have refused that crawl, not the page: a later record of the URL
            # counts, or the URL stays in the queue and is asked again (FR-JOB-15)
            return
        self._saved_body(frontier, saved, archive, tmp)
        # WARC keeps URLs with secret parameters masked: such a URL is not found here and
        # stays in the queue, so the crawl asks for it again
        found = frontier.find(captured.url)
        kind = found[0].kind if found else "requisite"
        digest = saved.digest or unchanged.digest_of(captured)
        ids = saved.ids()
        self._index(captured, kind, ids, digest, saved.record_type)
        if found is None:
            self._saved_aux(frontier, captured)
            return
        item, state = found
        if state != "queued":
            return  # saved twice, or left out by the options of this run: only indexed
        if kind == "page":
            self.stats.pages += 1
        else:
            self.stats.requisites += 1
        self._follow(frontier, item, captured, ids)

    def _take_saved_back(self, frontier: Frontier, url: str) -> None:
        """Queue the link to a saved page or file that was left out before the scope grew.

        The capture that is continued took it back when its queue was empty, so its record
        comes after the redirect. Without this the page would be asked for again.
        """
        other = _at_other_form(url)  # the page may have named it so (FR-CRW-20)
        links = (url, other) if self.home(other) == url else (url,)
        for link in links if self.in_area(url) else ():
            if (left := frontier.take_one_offsite("out_of_scope", link)) is not None:
                self._enqueue(frontier, link, "page", left[1], left[0])
        for link in links:
            for held in frontier.held_at(link):
                self._release(frontier, held)

    def _saved_body(self, frontier: Frontier, saved: Saved, archive: Path, tmp: Path) -> None:
        """A revisit record gets the body of the response record with the same payload."""
        captured = saved.captured
        if saved.record_type == "revisit":
            place = frontier.payload(saved.digest)
            original = saved_at(archive / place[0], place[1], tmp) if place else None
            if original is not None:
                captured.body_path.unlink(missing_ok=True)
                captured.body_path = original.captured.body_path
                captured.size = original.captured.size
                captured.sha1, captured.sha256 = original.captured.sha1, original.captured.sha256
            elif self.earlier is not None:
                # what did not change is in an earlier capture
                saved.captured = self.earlier.body_of(saved, self._linking) or captured
        elif captured.status == 200 and captured.size > 0 and saved.digest:
            frontier.add_payload(saved.digest, saved.file, saved.offset)

    async def _reread(
        self, frontier: Frontier, package: PackageWriter, state: dict[str, Any]
    ) -> None:
        """Read the saved pages of this capture again, for their links only (FR-CRW-14).

        The capture was started under other link rules, so its saved pages may hold links
        those rules did not see. Every saved page, stylesheet and script goes through the
        rules of this version: a URL the crawl knows stays as it is, a new one is queued.
        Nothing is requested and nothing is recorded here. The position is saved with
        every batch: an interrupted run goes on from it.
        """
        archive = package.data / "web" / "archive"
        names: list[str] = state["files"]
        first, start, records = int(state["file"]), int(state["offset"]), int(state["records"])
        queued, unread = frontier.queued(), 0
        self._note(
            "the rules that find links have changed since this capture started: reading "
            f"its saved pages again ({len(names) - first} WARC files), nothing is requested"
        )
        frontier.begin()
        try:
            for url, via, depth in frontier.take_offsite("out_of_scope", self._in_area_now):
                self._enqueue(frontier, url, "page", depth, via)  # a sitemap may name it only
            for number in range(first, len(names)):
                path = archive / names[number]
                for saved in saved_responses(path, package.tmp, start=start, bodies=self._linking):
                    captured = saved.captured
                    try:
                        if saved.body:
                            self._look_again(frontier, saved, archive, package.tmp)
                    except Exception as exc:
                        # a page the parser cannot handle: its links stay as they were
                        unread += 1
                        log.debug("failed to read %s again", mask_url(captured.url), exc_info=exc)
                    finally:
                        saved.captured.body_path.unlink(missing_ok=True)
                    records += 1
                    if records % REPLAY_BATCH == 0:
                        state.update(file=number, offset=saved.end, records=records)
                        frontier.set_meta(LINKS, state)
                        frontier.commit()
                        self.ctx.events.progress(
                            "links", done=records, current=mask_url(captured.url)
                        )
                        await asyncio.sleep(0)  # a cancel gets in between two batches
                        frontier.begin()
                start = 0
                state.update(file=number + 1, offset=0, records=records)
            state["done"] = True
            frontier.set_meta(LINKS, state)
            frontier.commit()
        except BaseException:
            frontier.rollback()
            raise
        # the crawl asks robots.txt again: the rules read here may be out of date
        self._robots.clear()
        self._note(
            f"saved pages read again: {records} responses, "
            f"{frontier.queued() - queued} more URLs queued"
            + (f"; {unread} responses could not be read and stay as they were" if unread else "")
        )

    def _linking(self, url: str, status: int, mime: str) -> bool:
        """A saved record that may hold links, or a robots.txt that judges them."""
        parts = urlsplit(url)
        if parts.path == "/robots.txt" and not parts.query:
            return True
        if status == unchanged.NOT_MODIFIED and self.earlier is not None:
            return True  # what it is, the record in the earlier capture says
        if status != 200:
            return False
        scripts = self.opts.js_link_extraction and mime in JS_TYPES
        return mime in HTML_TYPES or mime == "text/css" or scripts

    def _look_again(self, frontier: Frontier, saved: Saved, archive: Path, tmp: Path) -> None:
        """The links of one saved response, by the rules of this version."""
        self._locate(frontier, saved.captured)
        self._saved_body(frontier, saved, archive, tmp)
        captured = saved.captured
        parts = urlsplit(captured.url)
        if parts.path == "/robots.txt" and not parts.query:
            # the links are judged by the robots.txt the capture was made with
            origin = f"{parts.scheme}://{parts.netloc}"
            if not self._robots_lost(origin, captured.status):
                body = decoded_body(captured)
                self._robots[origin] = self._read_robots(origin, captured.status, body)
            return
        found = frontier.find(captured.url)
        if found is None or found[1] != "done":
            return  # not a URL of the queue, or one that is still to be fetched
        self._links(frontier, found[0], captured, None)

    def _saved_aux(self, frontier: Frontier, captured: Captured) -> None:
        """A saved robots.txt or sitemap: they were fetched outside the queue.

        The links of the capture read back are judged by the robots.txt it was made with,
        and the pages its sitemaps list are queued before its pages come.
        """
        parts = urlsplit(captured.url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if parts.path == "/robots.txt" and not parts.query:
            if self._robots_lost(origin, captured.status):
                return
            body = decoded_body(captured)
            self._robots[origin] = self._read_robots(origin, captured.status, body)
            if frontier.meta(ROBOTS + origin) is None:
                frontier.set_meta(ROBOTS + origin, captured.status)
            return
        moved = captured.location if captured.status in REDIRECT_STATUSES else None
        if not self.opts.use_sitemaps or self.scope == "page":
            return
        if captured.status != 200 and not moved:
            return
        url = self._sitemap_address(captured.url)
        if url is None:
            return
        if url not in self._saved_nested:
            sites = _sites(self.first_seed, frontier.end_of(self.first_seed))
            named = [name for site in sites for name in self._named_sitemaps(site)]
            named += [site + USUAL_SITEMAP for site in sites]
            if url not in map(self._sitemap_address, named):
                return
        if moved:
            if target := self._sitemap_address(moved):
                self._saved_nested.add(target)
            return
        if url not in self._saved_sitemaps and len(self._saved_sitemaps) >= MAX_SITEMAPS:
            return
        self._saved_sitemaps.add(url)
        try:
            pages, nested = parse_sitemap(decoded_body(captured))
        except ValueError:
            return  # the crawl asks for the sitemaps again and says which it cannot read
        for name in filter(None, map(self._sitemap_address, nested)):
            if len(self._saved_nested) >= MAX_SITEMAPS:
                break  # the crawl reads the sitemaps again and says what it leaves out
            self._saved_nested.add(name)
        for page in pages:
            if self._saved_sitemap_pages >= self.opts.max_pages:
                break
            judged = self._judge_listed(page)
            if judged is None or judged[1] is not None:
                continue  # the crawl reads the sitemaps again and says what it leaves out
            self._saved_sitemap_pages += 1
            self._enqueue(frontier, page, "page", 1, "sitemap")

    async def _begin(self, frontier: Frontier, limits: Limits) -> None:
        """Follow the redirects of the first start URL, then read the sitemaps (FR-CRW-21).

        The scope grows with the redirects (FR-CRW-01) and says which pages of the sitemaps are
        taken. The page where they end is fetched once, and its links are queued after those
        pages, whether the start URL redirects or not.
        """
        opened = await self._open_start(frontier, limits)
        if opened is None:
            await self._read_sitemaps(frontier, limits)
            return
        item, captured = opened
        captured.date = captured.date or utc_now()  # the sitemaps may take long
        try:
            self._learn_cms(frontier, item, captured)  # it says which sitemaps to ask for
            await self._read_sitemaps(frontier, limits)
            try:
                await self._keep(frontier, item, captured)
            except self.fatal:
                raise
            except Exception as exc:
                self._broken(frontier, item, exc)
        finally:
            captured.body_path.unlink(missing_ok=True)

    async def _open_start(self, frontier: Frontier, limits: Limits) -> tuple[Item, Captured] | None:
        """The answer that is not a redirect; a run that is killed asks for it again.

        ``None`` when there is none: it was saved before, failed, or waits for a retry. A
        redirect that comes later has the sitemaps read again (:meth:`_crawl`).
        """
        while not self._at_limit(limits):
            url = frontier.end_of(self.first_seed)
            item = frontier.take_out_of_turn(url, time.time())
            if item is None:
                break
            try:
                captured = await self._answer(frontier, item)
                if captured is None:
                    break
                if not (300 <= captured.status < 400 and captured.location):
                    return item, captured
                await self._keep(frontier, item, captured)
            except self.fatal:
                raise
            except Exception as exc:
                self._broken(frontier, item, exc)
        return None

    async def _read_sitemaps(self, frontier: Frontier, limits: Limits) -> None:
        """Queue the pages that the sitemaps of the site name."""
        from_sitemaps = 0
        self.sitemaps_until = limits.deadline
        async for urls in self.sitemap_urls(self.first_seed, frontier.end_of(self.first_seed)):
            for url in urls:
                self._enqueue(frontier, url, "page", 1, "sitemap")
            from_sitemaps += len(urls)
        if from_sitemaps or self.sitemap_others:
            note = f"sitemaps: {from_sitemaps} page URLs found"
            if self.sitemap_others:
                note += f"; scope, include and exclude leave out {self.sitemap_others} more"
            self._note(note)
        for warning in self.sitemap_warnings:
            self.ctx.events.warning(warning)
        if self.sitemaps_ended:
            unread = self.sitemaps_unread
            self.ctx.events.warning(
                f"{self.sitemaps_ended} was reached while the sitemaps were read: {unread} "
                f"of them {'is' if unread == 1 else 'are'} not read to the end, and the "
                "pages that only they name are missing; raise the limit to save them"
            )
        beyond = frontier.skipped().get(SITEMAP_LIMIT) if self.sitemaps_left else None
        if beyond:
            self.ctx.events.warning(
                f"the site names more than {MAX_SITEMAPS} sitemaps: {beyond} more are not "
                "read, and the pages that only they name are missing "
                f"({SITEMAP_LIMIT} in logs/skipped.tsv)"
            )
        if not self.blocked_hosts:
            frontier.set_meta(STARTED, True)

    async def _crawl(self, frontier: Frontier, limits: Limits) -> None:
        """Crawl until the queue is empty or a limit is reached.

        The scope may grow after the sitemaps were read, with the redirect of another start URL
        or of one that did not answer at first: then they are read once more, and the links that
        pages had to the new host are taken back.
        """
        while True:
            await self._work(frontier, limits)
            due = (
                self.opts.use_sitemaps
                and self.scope != "page"
                and not self.blocked_hosts
                and limits.stop_reason is None
                and frontier.meta(STARTED) is False
            )
            if due:
                await self._read_sitemaps(frontier, limits)
            taken = self._take_back(frontier)
            if not due and not taken:
                return

    def _take_back(self, frontier: Frontier) -> bool:
        """Queue the links that were left out before the scope grew (FR-CRW-01); whether there
        are any.

        Once for all redirects, when the queue is empty: a project may have thousands of start
        URLs, and each of them may lead to a new host. At a limit of the capture they are queued
        too, so that it says how many URLs are left.
        """
        grown = frontier.meta(GROWN)
        if grown is None:
            return False
        queued = frontier.queued()
        with frontier.batch():
            if grown:
                left = frontier.take_offsite("out_of_scope", self._in_area_now, grown)
                for url, via, depth in left:
                    self._enqueue(frontier, url, "page", depth, via)
            for link in frontier.held():
                self._release(frontier, link)
            frontier.set_meta(GROWN, None)
        taken = frontier.queued() - queued
        if taken:
            self._note(
                f"{taken} links to hosts that start URLs redirect to were found before the "
                "redirects: they are queued now"
            )
        return taken > 0

    def _release(self, frontier: Frontier, link: Held) -> None:
        """Queue a link that was held, if the scope has it now (:meth:`Frontier.hold`)."""
        if link.page and not self.in_area(link.page):
            return  # the links of its page do not count
        if link.script:
            wanted = self.in_area(link.url)
        else:
            wanted = link.kind == "page" or not self._external(link.url)
        if not wanted:
            return
        frontier.release(link)
        self._enqueue(
            frontier,
            link.url,
            link.kind,
            link.depth,
            link.via,
            hops=link.hops,
            redirects=link.redirects,
            hint=link.cls,
        )

    async def _work(self, frontier: Frontier, limits: Limits) -> None:
        """Fetch what is in the queue."""
        workers = [
            asyncio.create_task(self._worker(frontier, limits))
            for _ in range(self.opts.concurrency)
        ]
        try:
            await asyncio.gather(*workers)
        except BaseException:
            # the others would go on with a queue that is closed
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise

    def _at_limit(self, limits: Limits) -> bool:
        """Whether a limit of the capture is reached; ``limits`` keeps which one."""
        if limits.stop_reason is None:
            if self.stats.pages >= limits.max_pages:
                limits.stop_reason = "max_pages"
            elif self.stats.bytes >= limits.max_bytes:
                limits.stop_reason = "max_bytes"
            elif time.monotonic() > limits.deadline:
                limits.stop_reason = "max_duration"
        return limits.stop_reason is not None

    async def _worker(self, frontier: Frontier, limits: Limits) -> None:
        while True:
            if self._at_limit(limits):
                return
            if await self._low_memory():
                continue
            item = frontier.take(time.time())
            if item is None:
                retry_at = frontier.next_retry()
                if retry_at is not None:
                    # deferred retries are waiting (FR-CRW-09)
                    await asyncio.sleep(min(max(retry_at - time.time(), 0.01), 1.0))
                    continue
                if self._active == 0:
                    return
                # a page that another worker has, however slow it is, may lead to more
                await asyncio.sleep(IDLE_WAIT)
                continue
            self._active += 1
            try:
                await self._attempt(frontier, item)
            finally:
                self._active -= 1
                self._since_cookie_save += 1
                if self._since_cookie_save >= COOKIE_SAVE_EVERY:
                    self._since_cookie_save = 0
                    self.ctx.http.save_cookies(self.cookie_path)

    async def _attempt(self, frontier: Frontier, item: Item) -> None:
        try:
            await self._process(frontier, item)
        except self.fatal:
            raise
        except Exception as exc:
            self._broken(frontier, item, exc)

    def _broken(self, frontier: Frontier, item: Item, exc: Exception) -> None:
        """A page the parser or the recorder cannot handle: note it and go on. A file that cannot
        be written is not one: it is :attr:`fatal`."""
        self.stats.errors += 1
        frontier.done(item.url, "failed", "error")
        self.ctx.events.warning(f"{mask_url(item.url)}: {describe_error(exc)}")
        log.debug("failed to process %s", mask_url(item.url), exc_info=exc)

    async def _low_memory(self) -> bool:
        """Pause while free memory is short; ``True`` after a pause (FR-CRW-17)."""
        limit = int(self.opts.min_free_memory)
        now = time.monotonic()
        if not limit or now - self._memory_checked < MEMORY_CHECK_EVERY:
            return False
        self._memory_checked = now
        free = available_memory()
        if free is None or free >= limit:
            return False
        self.ctx.events.wait(
            MEMORY_PAUSE,
            f"free memory {free // 1_000_000} MB is below min_free_memory "
            f"({limit // 1_000_000} MB): the crawl waits",
        )
        await asyncio.sleep(MEMORY_PAUSE)
        self._memory_checked = 0.0
        return True

    def logged_in(self, url: str) -> bool:
        """This page is opened with the login of the user."""
        return self.ctx.http.has_login(url)

    async def _process(self, frontier: Frontier, item: Item) -> None:
        captured = await self._answer(frontier, item)
        if captured is not None:
            await self._keep(frontier, item, captured)

    async def _answer(self, frontier: Frontier, item: Item) -> Captured | None:
        """Ask for a URL of the queue. ``None``: it is settled, or waits for a retry."""
        url, kind = item.url, item.kind
        if self.logged_in(url) and ends_session(url):
            # opening it would log the user out on the site, in the browser too (FR-AUTH-12)
            frontier.done(url, "skipped", "logout")
            return None
        if kind == "page" or self.robots_policy == "all":
            await self.robots_for(url)
            if urlsplit(url).netloc.lower() in self.blocked_hosts:
                frontier.done(url, "skipped", BLOCKED)  # it refuses its robots.txt now
                return None
            # a redirect may lead to a host whose robots.txt was unknown when it was queued
            if not self.allowed(url, kind) and not (
                self.opts.save_disallowed_seeds and frontier.is_seed(url)
            ):
                frontier.done(url, "skipped", "robots.txt")
                return None
        captured = await self._fetch(frontier, item)
        if captured is None:
            self._sent.pop(url, None)
        return captured

    async def _keep(self, frontier: Frontier, item: Item, captured: Captured) -> None:
        """Record an answer and queue what it links to."""
        url, kind = item.url, item.kind
        shown = mask_url(url)
        try:
            with frontier.batch():
                ids = self._record(captured, kind)
                if kind == "page":
                    self.stats.pages += 1
                else:
                    self.stats.requisites += 1
                came = unchanged.came(captured)
                self.ctx.events.emit(
                    "log",
                    level="debug",
                    message=(
                        f"{came.status} {kind} {shown} ({came.size} bytes"
                        f"{', revisit' if ids['record_type'] == 'revisit' else ''})"
                    ),
                )
                self.ctx.events.progress(
                    "crawl", done=self.stats.pages, bytes_=self.stats.bytes, current=shown
                )
                self._follow(frontier, item, captured, ids)
        finally:
            captured.body_path.unlink(missing_ok=True)
        await self._judge(frontier, url, captured.status)

    def _follow(
        self, frontier: Frontier, item: Item, captured: Captured, ids: dict[str, str]
    ) -> None:
        """Queue what a recorded response links to, then settle its URL."""
        self._learn_cms(frontier, item, captured)
        if captured.status == 200 or (300 <= captured.status < 400 and captured.location):
            frontier.seed_opened(item.url)
        note = self._links(frontier, item, captured, ids)
        self._after_response(frontier, item, captured)
        frontier.done(item.url, reason=note)

    def _links(
        self, frontier: Frontier, item: Item, captured: Captured, ids: dict[str, str] | None
    ) -> str | None:
        """Queue what a response links to; returns a note for the crawl log.

        ``ids`` is the place of the record that was just written. It is ``None`` for a
        saved page that is read again: that page is in the lists of the capture already.
        """
        url = item.url
        note = None
        location = captured.location if 300 <= captured.status < 400 else None
        if location:
            self._redirect(frontier, item, location)
        elif captured.status == 200 and captured.mime in HTML_TYPES:
            note = self._html(frontier, item, captured, ids)
        elif captured.status == 200 and captured.mime == "text/css":
            data = decoded_body(captured)
            css = decode(data, css_encoding(data, captured.header("content-type")))
            for link in parse_css(css, captured.url):
                self._enqueue(frontier, link, "requisite", item.depth, url, hops=item.hops + 1)
        elif captured.status == 200 and captured.mime in JS_TYPES and self.opts.js_link_extraction:
            script = decoded_body(captured).decode("utf-8", errors="replace")
            self._js_links(frontier, item, js_urls(script))
        return note

    def _after_response(self, frontier: Frontier, item: Item, captured: Captured) -> None:
        """Hooks see the recorded response; their URLs pass the usual checks (FR-CRW-15)."""
        if not self.hooks:
            return
        body = None
        if captured.size <= MAX_HOOK_BODY and not captured.truncated:
            body = decoded_body(captured)
        view = self._hook_view(item, captured, body)
        for name, hook in self.hooks:
            self._hook(name, hook.on_response, None, view)
            for link, kind in self._hook(name, hook.extra_urls, [], view) or []:
                if kind == "page":
                    self._enqueue(frontier, str(link), "page", item.depth + 1, item.url)
                else:
                    self._enqueue(
                        frontier, str(link), "requisite", item.depth, item.url, hops=item.hops + 1
                    )

    def _js_links(
        self,
        frontier: Frontier,
        item: Item,
        found: Iterable[tuple[str, str]],
        outside: str | None = None,
    ) -> None:
        """URL candidates of JavaScript, only inside the scope (FR-CRW-14). ``outside``: the
        page that has them is not."""
        for value, kind in found:
            joined = join(item.url, value)
            link = self.canonical(joined) if joined is not None else None
            if link is None:
                continue
            depth, hops = (item.depth + 1, 0) if kind == "page" else (item.depth, item.hops + 1)
            if outside is None and self.in_area(link):
                self._enqueue(frontier, link, kind, depth, item.url, hops=hops)
            else:
                # not in the coverage: it is often no address at all
                frontier.hold(link, kind, depth, item.url, hops=hops, script=True, page=outside)

    def _html(
        self, frontier: Frontier, item: Item, captured: Captured, ids: dict[str, str] | None
    ) -> str | None:
        """Parse a page and queue its links; returns a note for the crawl log.

        Without ``ids`` the page is not added to the lists of the capture: it is a saved
        page read again for its links.
        """
        text, parsed = self._read_page(captured)
        # outside the scope (redirect targets, external pages, requisites such as frames)
        # only requisites are taken, links to pages are not followed (FR-CRW-01, 02, 06); they
        # are held while a start URL may still bring the page into the scope
        follow = self.in_area(item.url)
        outside = item.url if not follow and frontier.awaits_seed() else None
        # an event handler or a javascript: link names a file relative to the page
        code: list[tuple[str, str]] = []
        if self.opts.js_link_extraction:
            code += (link for script in parsed.scripts for link in js_urls(script))
            code += parsed.handler_links
        note = None
        if follow and item.kind == "page" and self.opts.dupe_detection:
            links = [link for link, _ in parsed.links]
            links += [link for value, _ in code if (link := join(captured.url, value))]
            digest = fingerprint(text, captured.url, links)
            first = frontier.fingerprint(digest, captured.url) if digest else None
            if first is not None and first != captured.url:
                # same content under another URL: a trap such as an endless calendar
                follow = False
                note = f"dupe:{mask_url(first)}"  # the note goes to the crawl log
        if item.kind == "page" and ids is not None:
            page = page_entry(
                url=mask_url(self._address(captured)),
                warc_date=ids["date"],
                title=parsed.title,
                status=200,
            )
            if not follow and note is None:
                page["external"] = True
            frontier.add_page(page)
            if not self.makes_entities:
                pass
            elif isinstance(captured, unchanged.Unchanged):
                unchanged.add(frontier.db, "page", captured, parsed.title)
            else:
                frontier.add_entity(self._page_entity(captured, parsed, ids))
        for link, link_kind in parsed.links:
            hint = parsed.hints.get(link)
            if link_kind == "page":
                if follow or outside:
                    self._enqueue(
                        frontier,
                        link,
                        "page",
                        item.depth + 1,
                        item.url,
                        hint=hint,
                        outside=outside,
                    )
            else:
                self._enqueue(
                    frontier,
                    link,
                    "requisite",
                    item.depth,
                    item.url,
                    hops=item.hops + 1,
                    hint=hint,
                )
        if follow or item.kind == "requisite":
            self._js_links(frontier, item, code)
        elif outside:
            self._js_links(frontier, item, code, outside)
        # <meta name="fragment" content="!">: the page has an HTML snapshot (FR-CRW-16)
        snapshot_wanted = self.opts.escaped_fragment and parsed.fragment_meta
        if snapshot_wanted and (follow or outside) and "_escaped_fragment_=" not in item.url:
            joiner = "&" if "?" in item.url else "?"
            snapshot = f"{item.url}{joiner}_escaped_fragment_="
            self._enqueue(frontier, snapshot, "page", item.depth, item.url, outside=outside)
        return note

    def _read_page(self, captured: Captured) -> tuple[str, ParsedPage]:
        """The HTML of a page and what is in it."""
        return parse_page(captured, self.encoding)

    def _page_entity(
        self, captured: Captured, parsed: ParsedPage, ids: dict[str, str]
    ) -> dict[str, Any]:
        return page_entity(captured, parsed, **self._origin(new_id("ent"), ids))

    def _redirect(self, frontier: Frontier, item: Item, location: str) -> None:
        target = self.canonical(location)
        sessions = True
        if target == item.url:
            # the server sends back to the URL with its session id: take it as it is
            target, sessions = self.canonical(location, sessions=False), False
        if target is None or target == item.url:
            return
        if self._leads_inside(target):
            frontier.offsite(target, item.url, INTERNAL)
            return
        if item.redirects >= self.opts.max_redirects:
            frontier.skip(target, item.kind, item.depth, item.url, "max_redirects")
            return
        if item.kind == "page" and frontier.is_seed(item.url):
            self.add_seed(target, item.url)
        self._enqueue(
            frontier,
            target,
            item.kind,
            item.depth,
            item.url,
            hops=item.hops,
            redirects=item.redirects + 1,
            redirect=True,
            sessions=sessions,
            hint=item.cls,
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
        sessions: bool = True,
        hint: str | None = None,
        outside: str | None = None,
    ) -> None:
        """Queue a URL that the rules let through, else note why not. ``outside``: the page
        that names it is outside the scope, so the link is not followed now."""
        url = self.canonical(raw, sessions=sessions)
        if url is None:
            return
        if outside is not None:
            frontier.hold(url, kind, depth, via, hops=hops, cls=hint, page=outside)
            return
        # the rules of the project may name the address as the page has it
        excluded = _found(self.exclude, url)
        # an address that an earlier capture had is asked about as it is (FR-VER-04)
        if kind == "page" and not redirect and not excluded and via != absent.EARLIER:
            url = self.home(url)
            excluded = _found(self.exclude, url)
        cls = url_class(url, kind, hint)
        if kind == "page":
            # the target of a redirect is fetched even outside the scope (FR-CRW-01);
            # with external_links: depth1, so is a page another site links to (FR-CRW-06)
            linked = (
                self.opts.external_links == "depth1"
                and via not in (None, "sitemap")
                and not self.in_area(url)
            )
            if not (self.in_scope(url) or ((redirect or linked) and not excluded)):
                if not self.in_area(url) or excluded:
                    frontier.offsite(url, via, "exclude" if excluded else "out_of_scope")
                return
            if self.opts.max_depth and depth > self.opts.max_depth:
                frontier.skip(url, kind, depth, via, "max_depth")
                return
        else:
            if excluded or (self._external(url) and not self.opts.external_requisites):
                frontier.offsite(url, via, "exclude" if excluded else OUTSIDE)
                if not excluded:
                    frontier.hold(url, kind, depth, via, hops=hops, redirects=redirects, cls=cls)
                return
            if hops > self.opts.requisites_depth:
                frontier.skip(url, kind, depth, via, "requisites_depth")
                return
        if self._leads_inside(url):
            frontier.offsite(url, via, INTERNAL)
            return
        if self.cms is not None and (via == "sitemap" or (redirect and frontier.is_seed(url))):
            # a page that was read before may have linked it
            frontier.forget_skipped(url, "profile:%")
        if not self.hooks and frontier.knows(url):
            # most links of a page are in its menu and known since the first page: nothing
            # below changes a URL the crawl knows. Hooks are asked about every link.
            return
        by_type = self.types.by_url(url, cls)
        if by_type:
            frontier.skip(url, kind, depth, via, by_type)
            return
        for name, hook in self.hooks:
            if self._hook(name, hook.accept_url, True, url, kind, via) is False:
                frontier.skip(url, kind, depth, via, f"hook:{name}")
                return
        ignored = self.ignore.match(url)
        if ignored:
            frontier.skip(url, kind, depth, via, f"ignore:{ignored}")
            return
        if self.cms is not None and self._of_profile(url, kind, via):
            frontier.skip(url, kind, depth, via, f"profile:{self.cms.profile.id}")
            return
        reason = self.trap(frontier, url)
        if reason:
            if frontier.skip(url, kind, depth, via, reason, hops, redirects) and (
                reason == QUERY_TRAP
            ):
                self._trap_note(url)
            return
        if urlsplit(url).netloc.lower() in self.dead_hosts:
            # the next run queues it (FR-CRW-09), so the trap guard counts it as queued
            if frontier.skip(url, kind, depth, via, "host_unreachable", hops, redirects):
                self._count_variant(frontier, url)
            return
        if not self.allowed(url, kind):
            frontier.skip(url, kind, depth, via, "robots.txt")
            return
        self._queue(frontier, url, kind, depth, via, hops, redirects, cls)

    def _rank(self, kind: str, cls: str) -> int:
        """Place of a URL in the queue (FR-CRW-18); ``replay`` puts requisites first."""
        if self.ranks is None:
            return 1 if kind == "page" else 0
        return self.ranks.get(cls, len(self.ranks))

    def _goal_note(self) -> str:
        if self.opts.goal == "replay" and self.opts.priority is None:
            return ""
        order = self.queue_order
        shown: str = order if isinstance(order, str) else ", ".join(order[:3])
        if isinstance(order, list) and len(order) > 3:
            shown += ", ..."
        return f", goal {self.opts.goal}, queue {shown}"


def _stripped(pair: str, names: Iterable[str], sessions: bool) -> bool:
    """Whether a parameter of a query is left out of an address."""
    name, _, value = pair.partition("=")
    name = unquote(name)
    if any(fnmatch.fnmatch(name.lower(), pattern) for pattern in names):
        return True
    return sessions and is_session_param(name, unquote(value))


def _found(patterns: list[re.Pattern[str]], url: str) -> bool:
    """One of the patterns finds something in the URL, or in it with its host in letters."""
    if not patterns:
        return False
    texts = {url, readable_url(url)}
    return any(pattern.search(text) for pattern in patterns for text in texts)


def _sites(start: str, end: str) -> list[str]:
    """The sites whose sitemaps are read: of the first start URL and of the address where its
    redirects end. The hosts between them only pass the visitor on."""
    parts = (urlsplit(start), urlsplit(end))
    return list(dict.fromkeys(f"{part.scheme}://{part.netloc}" for part in parts))


def _other_form(netloc: str) -> str:
    """The host with ``www.`` for one without it, and the other way round."""
    return netloc[4:] if netloc.startswith("www.") else f"www.{netloc}"


def _at_other_form(url: str) -> str:
    """The same address at the host with ``www.`` or without it."""
    netloc = urlsplit(url).netloc
    scheme, separator, rest = url.partition("://")
    return f"{scheme}{separator}{_other_form(netloc)}{rest[len(netloc) :]}"


def robots_refusal(http: HttpSession, origin: str, status: int) -> MaruvanError:
    """The error of a site that answers 401 or 403 for its robots.txt (FR-JOB-15).

    Such an answer counts as a ban on everything, but it is not a rule of the site: a site
    that refuses the client refuses this file first.
    """
    error = http.refusal(f"{origin}/robots.txt", status)
    return type(error)(
        f"{error}. Without its robots.txt nothing is saved; if the site opens in a browser and "
        "only this file is closed, set network.robots_policy: ignore (ADR-0006)"
    )


def parse_page(captured: Captured, encoding: str | None) -> tuple[str, ParsedPage]:
    """The text and the parsed HTML of a response; ``encoding`` is the forced one."""
    data = decoded_body(captured)
    found = html_encoding(data, captured.header("content-type"), encoding)
    text = decode(data, found)
    return text, parse_html(text, captured.url, found)


def page_entity(
    captured: Captured,
    parsed: ParsedPage,
    *,
    entity_id: str,
    project_id: str,
    capture_id: str,
    first_seen: str | None,
    raw_ref: dict[str, Any],
) -> dict[str, Any]:
    """The entity of a saved page, for the crawl and for :mod:`.web_site_normalize`."""
    shown = mask_url(captured.url)
    return {
        "id": entity_id,
        "project_id": project_id,
        "kind": "page",
        "platform": None,
        "native_id": shown,
        "url": shown,
        "title": parsed.title,
        "text": parsed.text or None,
        "lang": parsed.lang,
        "extra": {"status": captured.status, "mime": captured.mime},
        "raw_ref": raw_ref,
        "first_seen_capture_id": first_seen or capture_id,
        "last_seen_capture_id": capture_id,
        "deleted_detected_at": None,
        "content_hash": f"sha256:{captured.sha256}",
    }


def saved_entities(path: Path) -> Iterator[dict[str, Any]]:
    """The entities of a finished crawl, one by one: the text of a large site does not fit in
    memory (NFR-PERF-06). The runner reads them before it seals the package."""
    db = sqlite3.connect(path)
    try:
        for row in db.execute("SELECT data FROM entities ORDER BY id"):
            yield json.loads(row[0])
    finally:
        db.close()


def decoded_body(captured: Captured) -> bytes:
    """The body for parsing: WARC keeps it as received, compressed or not (FR-REC-01)."""
    data = captured.body_path.read_bytes()
    encoding = (captured.header("content-encoding") or "").strip().lower()
    try:
        if encoding in ("gzip", "x-gzip"):
            return gzip.decompress(data)
        if encoding == "deflate":
            try:
                return zlib.decompress(data)
            except zlib.error:
                return zlib.decompress(data, -zlib.MAX_WBITS)  # raw deflate without a header
    except (OSError, EOFError, zlib.error):
        return data
    return data


CRAWL_LOG_HEADER = (
    "time",
    "status",
    "bytes",
    "mime",
    "ip",
    "url",
    "via",
    "depth",
    "kind",
    "record",
    "note",
)
SKIPPED_LOG_HEADER = ("time", "url", "via", "reason")


def _tsv(values: tuple[Any, ...] | list[Any]) -> str:
    cells = ("" if v is None else str(v).replace("\t", " ").replace("\n", " ") for v in values)
    return "\t".join(cells) + "\n"


def write_logs(frontier: Frontier, directory: Path) -> list[Path]:
    """``logs/crawl.log.tsv`` and ``logs/skipped.tsv`` of the WACZ (FR-CRW-10)."""
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, header, rows in (
        ("crawl.log.tsv", CRAWL_LOG_HEADER, frontier.crawl_log()),
        ("skipped.tsv", SKIPPED_LOG_HEADER, frontier.skipped_log()),
    ):
        # the frontier keeps raw URLs for fetching; the logs show them masked (FR-REC-02)
        urls = {i for i, column in enumerate(header) if column in ("url", "via")}
        path = directory / name
        with path.open("w", encoding="utf-8", newline="") as fh:
            fh.write(_tsv(header))
            for row in rows:
                fh.write(_tsv([mask_url(v) if i in urls and v else v for i, v in enumerate(row)]))
        written.append(path)
    return written


__all__ = ["WebSiteHttp", "WebSiteHttpOptions"]
