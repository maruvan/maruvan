"""Strategy ``web.page.browser``: pages recorded in a browser (strategy catalog, section 1.2).

Chromium (an installed Chrome or Edge) is driven through Playwright. Every response the
browser receives is written to WARC as it arrives; a body the browser cannot hand back,
such as a partial range of a video or a very large file, is fetched again over HTTP.
After loading, behaviors scroll the page, open collapsed content and start media; then
a screenshot, and optionally a PDF and a DOM snapshot, are taken (ADR-0005).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import time
from collections import Counter
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, ClassVar, Literal
from urllib.parse import urldefrag, urlsplit

from pydantic import BaseModel, ByteSize, ConfigDict, Field, field_validator

from maruvan_core.context import JobContext
from maruvan_core.credentials import BROWSER_PROFILE, NAME_PATTERN
from maruvan_core.errors import Blocked, BrokenOff, MaruvanError, UsageError
from maruvan_core.events import utc_now
from maruvan_core.http import Captured, describe_error, proxy_hint
from maruvan_core.ids import new_id
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    NEEDS_INSTALL,
    NEEDS_NOTHING,
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
    Text,
)
from maruvan_core.routes import at_route, route_of
from maruvan_core.warc import mask_url
from maruvan_core.web import WebIndex, index_entry

from . import browser as browsers
from .browser_page import (
    PROFILE_RISK,
    SETTLE_TIMEOUT,
    Answer,
    Session,
    Traffic,
    behave,
    blocked,
    clean,
    first_line,
    header,
    mime_of,
    phrase,
)
from .formats import BROWSER_FORMATS, extra_schema
from .robots import CLOSED, RobotsRules, read_robots
from .saved_files import Owner
from .web_site_http import (
    CRAWL_LOG_HEADER,
    MAX_CRAWL_DELAY,
    SKIPPED_LOG_HEADER,
    HostLimiter,
    decoded_body,
    robots_refusal,
)

if TYPE_CHECKING:
    from playwright.async_api import (
        Browser,
        BrowserContext,
        FloatRect,
        Page,
        Playwright,
        Route,
    )

log = logging.getLogger(__name__)

MAX_PAGES = 1000
MAX_REDIRECTS = 10
MAX_SCREENSHOT_HEIGHT = 20_000
DRAIN_TIMEOUT = 15.0
"""Seconds to wait for responses still loading when a page is done (streams never end)."""
STREAM_LIMIT = 60.0
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


class WebPageBrowserOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    urls: list[str] = Field(
        default_factory=list,
        max_length=MAX_PAGES,
        description="More pages of the snapshot besides the target URL.",
    )
    wait_timeout: int = Field(
        default=30, ge=1, le=600, description="Seconds to wait for load and a quiet network."
    )
    autoscroll: bool = Field(
        default=True, description="Scroll down until the page stops growing (lazy loading)."
    )
    scroll_timeout: int = Field(default=60, ge=1, le=3600, description="Seconds of scrolling.")
    viewport: str = Field(
        default="desktop",
        pattern=r"^(desktop|mobile|[1-9][0-9]{2,4}x[1-9][0-9]{2,4})$",
        description="desktop (1366x768), mobile, or WIDTHxHEIGHT such as 1920x1080.",
    )
    screenshot: bool = Field(default=True, description="Full-page PNG and a WebP thumbnail.")
    pdf: bool = Field(default=False, description="PDF of each page (headless browser only).")
    dom_snapshot: bool = Field(
        default=False, description="The rendered DOM as one HTML file, without scripts."
    )
    headful: bool = Field(default=False, description="Show the browser window.")
    browser: Literal["auto", "chrome", "msedge", "chromium"] = Field(
        default="auto",
        description="auto: installed Chrome, then Edge, then Chromium for Playwright.",
    )
    play_media: bool = Field(
        default=True, description="Start video and audio and save their files whole."
    )
    expand_selectors: list[str] = Field(
        default_factory=list,
        description="CSS selectors of 'show more' buttons, clicked until nothing new appears.",
    )
    max_file_bytes: ByteSize = Field(
        default=ByteSize(500_000_000),
        description="Media and large files fetched over HTTP are cut at this size.",
    )
    save_disallowed_seeds: bool = Field(
        default=False, description="Save pages that robots.txt disallows (ADR-0006)."
    )
    profile: str | None = Field(
        default=None,
        pattern=rf"^{BROWSER_PROFILE}:{NAME_PATTERN}$",
        description=(
            "Browser profile with a login: browser_profile:NAME, created by "
            "`maruvan auth login browser` and listed in the project's credentials, so that "
            "cookies are masked in WARC (ADR-0016, ADR-0018)."
        ),
    )

    @field_validator("urls")
    @classmethod
    def _http_urls(cls, value: list[str]) -> list[str]:
        bad = [url for url in value if urlsplit(url).scheme not in ("http", "https")]
        if bad:
            raise ValueError(f"only http and https URLs can be recorded: {bad[:3]}")
        return value


class WebPageBrowser:
    id: ClassVar[str] = "web.page.browser"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Веб-страница (браузерная запись)",
        "en": "Web page (browser recording)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Запись страниц в браузере: контент из JavaScript, ленивая подгрузка, "
            "прокрутка, скриншот, по желанию PDF; WARC в раскладке WACZ"
        ),
        "en": (
            "Record pages in a browser: JavaScript content, lazy loading, scrolling, "
            "a screenshot and optionally PDF; WARC with a WACZ layout"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Сохраняет содержимое, которое строит JavaScript, ленивую подгрузку и прокрутку",
            "Скриншот всей страницы, по желанию PDF",
        ),
        "en": (
            "Saves what JavaScript builds, lazy loading and scrolling",
            "A screenshot of the whole page, a PDF if you like",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Медленнее HTTP-обхода на порядок",
            "Сохраняет только указанные страницы, по ссылкам не переходит",
        ),
        "en": (
            "About ten times slower than an HTTP crawl",
            "Saves only the pages you name and follows no links",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"web.page"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"warc_output", "needs_browser"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ("browser",)
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset(
        {
            "network",
            "browser",
            "credentials:browser_profile",
            "credentials:client_cert",
        }
    )
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"page"}),
        platform=None,
        extra_schema=extra_schema("web.page.browser"),
        formats=BROWSER_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = WebPageBrowserOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        warnings: list[Text] = []
        access = NEEDS_NOTHING
        if not browsers.playwright_installed():
            access = NEEDS_INSTALL
            warnings.append(
                {
                    "ru": f"Нужен Playwright: {browsers.INSTALL_PLAYWRIGHT}",
                    "en": f"Playwright is needed: {browsers.INSTALL_PLAYWRIGHT}",
                }
            )
        return Assessment(
            applicable=True,
            rating=Rating(completeness=0.9, speed=0.3, access=access, reliability=0.8),
            warnings=warnings,
            requires=["browser"],
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = WebPageBrowserOptions.model_validate(options.model_dump())
        capture = BrowserCapture(ctx, candidate, opts)
        warnings: list[str] = []
        if capture.session.profile is not None:
            warnings.append(PROFILE_RISK)
            warnings.append(
                f"{capture.session.profile.ref}: the capture is made with a login and contains "
                "personal data; cookies are masked in WARC"
            )
        for url in capture.pages:
            await capture.robots.load(url)
            if not capture.robots.allowed(url):
                error = capture.robots.refusal(url)
                warnings.append(
                    f"robots.txt disallows {mask_url(url)} (save_disallowed_seeds: true to save it)"
                    if error is None
                    else str(error)
                )
        browser_info: str | None = None
        try:
            browsers.require_playwright()
            from playwright.async_api import async_playwright

            async with async_playwright() as playwright:
                browser, channel = await browsers.launch(
                    playwright, capture.session.choice, headless=True, proxy=None
                )
                browser_info = f"{channel} {browser.version}"
                await browser.close()
        except browsers.BrowserMissing as exc:
            warnings.append(str(exc))
        return {
            "url": capture.pages[0],
            "pages": capture.pages,
            "robots_policy": capture.robots.policy,
            "browser": browser_info,
            "estimate": {"pages": len(capture.pages), "requests": None, "bytes": None},
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = WebPageBrowserOptions.model_validate(options.model_dump())
        browsers.require_playwright()
        return await BrowserCapture(ctx, candidate, opts).run()


class Robots:
    """robots.txt for navigation (ADR-0006, point 4); the files are saved to WARC."""

    def __init__(self, capture: BrowserCapture) -> None:
        self.capture = capture
        network = capture.ctx.network or {}
        self.policy: str = network.get("robots_policy") or "pages"
        self._rules: dict[str, RobotsRules | None] = {}
        self.refused: dict[str, int] = {}
        """Origins that refuse their robots.txt itself, with the status (FR-JOB-15)."""
        self._lock = asyncio.Lock()

    @staticmethod
    def origin(url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}"

    async def load(self, url: str) -> None:
        if self.policy == "ignore":
            return
        origin = self.origin(url)
        async with self._lock:
            if origin in self._rules:
                return
            status, body = await self.capture.fetch_aux(origin + "/robots.txt")
            rules = self._rules[origin] = read_robots(status, body)
            if rules is CLOSED:
                self.refused[origin] = status
            if rules is not None and rules.crawl_delay:
                host = urlsplit(url).netloc.lower()
                self.capture.limiter.delays[host] = min(rules.crawl_delay, MAX_CRAWL_DELAY)

    def refusal(self, url: str) -> MaruvanError | None:
        """The error when the site refuses its robots.txt itself (FR-JOB-15)."""
        status = self.refused.get(self.origin(url))
        return robots_refusal(self.capture.ctx.http, self.origin(url), status) if status else None

    def allowed(self, url: str) -> bool:
        if self.policy == "ignore":
            return True
        rules = self._rules.get(self.origin(url))
        return rules is None or rules.allows(url)


@dataclass
class PageResult:
    n: int
    url: str
    final_url: str | None = None
    status: int | None = None
    mime: str | None = None
    title: str | None = None
    text: str = ""
    lang: str | None = None
    error: str | None = None
    blocked: bool = False
    notes: list[str] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    """Artifacts of the page by kind: screenshot, thumbnail, pdf, dom (paths under data/)."""
    record: dict[str, str] | None = None
    """The record of the document. Pages such as ``/#/a`` and ``/#/b`` have the same address
    there, so each keeps its own."""


@dataclass
class Stats:
    responses: int = 0
    revisits: int = 0
    bytes: int = 0
    errors: int = 0
    statuses: Counter[int] = field(default_factory=Counter)


class BrowserCapture:
    def __init__(
        self, ctx: JobContext, candidate: ResourceCandidate, opts: WebPageBrowserOptions
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        network = ctx.network or {}
        self.limiter = HostLimiter(
            float(network.get("per_host_rps") or 2.0), 1, pacer=self.ctx.pacer
        )
        # an anchor is a place on a page, a route such as #/about a page of its own (ADR-0056)
        pages = [
            at_route(url.strip(), route_of(url)) for url in (candidate.canonical_url, *opts.urls)
        ]
        self.pages: list[str] = list(dict.fromkeys(pages))
        self.robots = Robots(self)
        self.entries: list[tuple[str, str, dict[str, str]]] = []
        self.digests: dict[str, tuple[str, str]] = {}
        self.recorded: dict[str, dict[str, str]] = {}
        """Latest GET response record of each URL: record ids plus ``status``."""
        self.fetch_later: dict[str, str] = {}
        """URLs to fetch over HTTP after the page, with the reason."""
        self.silent_hosts: set[str] = set()
        """Hosts that gave no answer to what the browser had waited for in vain."""
        self.crawl_log: list[tuple[Any, ...]] = []
        self.skipped_log: list[tuple[Any, ...]] = []
        self.stats = Stats()
        self.current: str | None = None
        self.session = Session(
            ctx,
            choice=opts.browser,
            viewport=opts.viewport,
            headful=opts.headful,
            profile=opts.profile,
        )
        self.traffic = Traffic(self, self.session)

    # --- recording ------------------------------------------------------------------------

    def skip(self, url: str, reason: str) -> None:
        current = mask_url(self.current) if self.current else None
        self.skipped_log.append((utc_now(), mask_url(url), current, reason))

    def _write(
        self,
        *,
        method: str,
        url: str,
        request_headers: list[tuple[str, str]],
        request_body: bytes | None,
        status: int,
        reason: str,
        response_headers: list[tuple[str, str]],
        payload: IO[bytes],
        size: int,
        sha1: str,
        ip: str | None,
        kind: str,
        truncated: str | None = None,
    ) -> dict[str, str]:
        recorder = self.ctx.recorder
        assert recorder is not None
        digest = "sha1:" + base64.b32encode(bytes.fromhex(sha1)).decode()
        reason = reason or phrase(status)
        previous = self.digests.get(digest)
        repeat = method == "GET" and status == 200 and size > 0 and not truncated
        if repeat and previous is not None:
            ids = recorder.write_revisit(
                method=method,
                url=url,
                request_headers=request_headers,
                status=status,
                reason=reason,
                http_version="HTTP/1.1",
                response_headers=response_headers,
                payload_digest=digest,
                refers_to_url=previous[0],
                refers_to_date=previous[1],
                ip_address=ip,
                request_body=request_body,
            )
            record_type = "revisit"
            self.stats.revisits += 1
        else:
            ids = recorder.write_exchange(
                method=method,
                url=url,
                request_headers=request_headers,
                status=status,
                reason=reason,
                http_version="HTTP/1.1",
                response_headers=response_headers,
                payload=payload,
                payload_length=size,
                truncated=truncated,
                ip_address=ip,
                request_body=request_body,
            )
            record_type = "response"
            if repeat:
                self.digests[digest] = (url, ids["date"])
        mime = mime_of(response_headers)
        shown = mask_url(url)  # WARC masks secret URL parameters: so do the index and logs
        self.entries.append(
            index_entry(
                url=shown,
                warc_date=ids["date"],
                mime=mime,
                status=status,
                digest=digest,
                length=ids["length"],
                offset=ids["offset"],
                filename=ids["file"],
                record_type=record_type,
                method=method,
                request_type=header(request_headers, "content-type"),
                request_body=request_body,
            )
        )
        self.stats.responses += 1
        self.stats.bytes += size
        self.stats.statuses[status] += 1
        note = truncated or (method if method != "GET" else None)
        when = ids["date"][:19] + "Z"
        via = mask_url(self.current) if self.current else None
        row = (when, status, size, mime, ip, shown, via, 0, kind, record_type, note)
        self.crawl_log.append(row)
        if method == "GET":
            self.recorded[url] = {**ids, "status": str(status)}
        self.ctx.events.emit(
            "log",
            level="debug",
            message=f"{status} {kind} {shown} ({size} bytes"
            + (", revisit)" if record_type == "revisit" else ")"),
        )
        return ids

    def keep(self, answer: Answer) -> None:
        """Write what the browser got, or note to fetch it over HTTP after the page."""
        if answer.missing is not None:
            if answer.method == "GET":
                self.fetch_later.setdefault(answer.url, answer.missing)
            else:
                self.skip(answer.url, f"{answer.missing}:{answer.method}")
            return
        self._write(
            method=answer.method,
            url=answer.url,
            request_headers=answer.request_headers,
            request_body=answer.request_body,
            status=answer.status,
            reason=answer.reason,
            response_headers=answer.headers,
            payload=io.BytesIO(answer.body),
            size=len(answer.body),
            sha1=hashlib.sha1(answer.body).hexdigest(),
            ip=answer.ip,
            kind="page" if answer.main else "requisite",
        )

    def broken(self, url: str, error: Exception) -> None:
        self.stats.errors += 1
        self.skip(url, "record_error")
        self.ctx.events.warning(f"{mask_url(url)}: not recorded: {describe_error(error)}")

    async def drain(self, timeout: float) -> None:
        """Wait for responses being recorded; those still loading are given up."""
        if left := await self.traffic.drain(timeout):
            self.ctx.events.emit(
                "log",
                level="debug",
                message=f"{left} responses still loading were not recorded",
            )

    # --- HTTP fetches outside the browser -------------------------------------------------

    async def _capture(self, url: str, max_bytes: int, retries: int = 1) -> Captured:
        host = urlsplit(url).netloc.lower()
        async with self.limiter.semaphore(host):
            await self.limiter.wait_turn(host)
            return await self.ctx.http.capture(
                url, max_bytes=max_bytes, retries=retries, stream_limit=STREAM_LIMIT
            )

    def _write_captured(self, captured: Captured, kind: str) -> dict[str, str]:
        with captured.body_path.open("rb") as payload:
            return self._write(
                method="GET",
                url=captured.url,
                request_headers=captured.request_headers,
                request_body=None,
                status=captured.status,
                reason=captured.reason,
                response_headers=captured.response_headers,
                payload=payload,
                size=captured.size,
                sha1=captured.sha1,
                ip=captured.ip,
                kind=kind,
                truncated=captured.truncated,
            )

    async def fetch_aux(self, url: str) -> tuple[int, bytes]:
        """robots.txt: recorded in a capture, only read in ``--dry-run``."""
        try:
            if self.ctx.recorder is None:
                fetched = await self.ctx.http.fetch(url, max_bytes=500_000)
                return fetched.status, fetched.body
            captured = await self._capture(url, 500_000)
        except Exception as exc:
            log.debug("%s: %s", url, describe_error(exc))
            return 0, b""
        try:
            self._write_captured(captured, "requisite")
            return captured.status, decoded_body(captured)
        finally:
            captured.body_path.unlink(missing_ok=True)

    async def fetch_media(self) -> None:
        """Fetch whole the files the browser loaded in parts or could not return."""
        todo, self.fetch_later = self.fetch_later, {}
        for url, reason in todo.items():
            done = self.recorded.get(url)
            if done is not None and done["status"] == "200":
                continue
            await self._fetch_chain(url, reason)

    async def _fetch_chain(self, url: str, reason: str) -> None:
        current = url
        slow = reason == "unfinished"  # the browser waited for it already: it gets one more try
        for _ in range(MAX_REDIRECTS + 1):
            host = urlsplit(current).netloc.lower()
            if slow and host in self.silent_hosts:
                self.skip(current, reason)
                return
            if self.robots.policy == "all":
                await self.robots.load(current)
                if not self.robots.allowed(current):
                    self.skip(current, "robots.txt")
                    return
            try:
                captured = await self._capture(
                    current, int(self.opts.max_file_bytes), retries=0 if slow else 1
                )
            except Exception as exc:
                if slow and not isinstance(exc, BrokenOff):
                    self.silent_hosts.add(host)  # such as a tracker that the network closes
                self.stats.errors += 1
                self.skip(current, f"failed:{describe_error(exc)}")
                self.ctx.events.warning(f"{mask_url(current)}: {describe_error(exc)}")
                return
            try:
                self._write_captured(captured, "requisite")
            finally:
                captured.body_path.unlink(missing_ok=True)
            self.ctx.events.emit(
                "log", level="debug", message=f"fetched over HTTP ({reason}): {mask_url(current)}"
            )
            location = captured.location if captured.status in REDIRECT_STATUSES else None
            if not location or location == current:
                return
            current = location
        self.skip(current, "max_redirects")

    # --- browser --------------------------------------------------------------------------

    async def _robots_route(self, route: Route) -> None:
        url = route.request.url
        if url.startswith(("http://", "https://")):
            await self.robots.load(url)
            if not self.robots.allowed(url):
                self.skip(url, "robots.txt")
                await route.abort("blockedbyclient")
                return
        await route.continue_()

    async def _window(
        self, playwright: Playwright, browser: Browser, stack: AsyncExitStack
    ) -> BrowserContext:
        context = await self.session.window(playwright, browser, stack)
        self.traffic.listen(context)
        if self.robots.policy == "all":
            await context.route("**/*", self._robots_route)
        return context

    async def run(self) -> RunOutput:
        from playwright.async_api import async_playwright

        package = self.ctx.require_package()
        session = self.session
        session.warn()
        if self.opts.pdf and self.opts.headful:
            self.ctx.events.warning("pdf needs a headless browser: no PDF with headful: true")
        async with session.gate, async_playwright() as playwright:
            browser = await session.launch(playwright)
            try:
                self.ctx.warc_info.update(session.warc_info(self.robots.policy))
                self.ctx.start_warc("web/archive", prefix="maruvan")
                self.ctx.events.emit(
                    "log",
                    level="info",
                    message=(
                        f"browser {session.name}"
                        f"{'' if self.opts.headful else ' (headless)'}: "
                        f"{len(self.pages)} page(s), robots {self.robots.policy}"
                    ),
                )
                await self._check_robots()
                async with AsyncExitStack() as stack:
                    context = await self._window(playwright, browser, stack)
                    tools = await browser.new_context()  # thumbnails; nothing here is recorded
                    stack.push_async_callback(tools.close)
                    tools_page = await tools.new_page()
                    results = []
                    for n, url in enumerate(self.pages, 1):
                        result = await self._capture_page(context, tools_page, package, n, url)
                        results.append(result)
                        self.ctx.events.progress(
                            "browser",
                            done=n,
                            total=len(self.pages),
                            bytes_=self.stats.bytes,
                            current=url,
                        )
            finally:
                await browser.close()
        return self._finish(package, results)

    async def _check_robots(self) -> None:
        refused = []
        for url in self.pages:
            await self.robots.load(url)
            if not self.robots.allowed(url):
                refused.append(url)
        if refused and not self.opts.save_disallowed_seeds:
            if (error := self.robots.refusal(refused[0])) is not None:
                raise error
            raise UsageError(
                f"robots.txt disallows {', '.join(map(mask_url, refused))}; "
                "set the strategy option "
                "save_disallowed_seeds: true to save it anyway, "
                "or network.robots_policy: ignore (ADR-0006)"
            )

    async def _capture_page(
        self, context: BrowserContext, tools: Page, package: PackageWriter, n: int, url: str
    ) -> PageResult:
        from playwright.async_api import Error

        result = PageResult(n=n, url=url)
        self.current = url
        self.traffic.inflight.clear()  # requests of closed pages may never report their end
        host = urlsplit(url).netloc.lower()
        async with self.limiter.semaphore(host):
            await self.limiter.wait_turn(host)  # per_host_rps and Crawl-delay between pages
        page = await context.new_page()
        timeout_ms = self.opts.wait_timeout * 1000
        page.set_default_timeout(timeout_ms)
        try:
            try:
                response = await page.goto(url, wait_until="commit", timeout=timeout_ms)
            except Error as exc:
                result.error = self.session.explain(url, _navigation_error(exc))
                self.stats.errors += 1
                self.skip(url, f"failed:{result.error}")
                self.ctx.events.warning(f"{mask_url(url)}: {result.error}")
                return result
            if response is None:
                result.error = "no response"
                return result
            deadline = time.monotonic() + self.opts.wait_timeout
            try:
                await page.wait_for_load_state("load", timeout=timeout_ms)
            except Error:
                result.notes.append("wait_timeout")  # go on with what has loaded
            if not await self.traffic.quiet(max(0.0, deadline - time.monotonic())):
                result.notes.append("wait_timeout")
            result.final_url = at_route(response.url, route_of(url))
            result.status = response.status
            result.mime = mime_of(clean(await response.headers_array()))
            if refusal := blocked(response.status, await response.all_headers()):
                result.blocked = True
                result.error = refusal
                self.ctx.events.warning(f"{mask_url(url)}: {refusal}")
                await self.drain(DRAIN_TIMEOUT)
                return result
            # a page whose scripts hang must not hang the capture: evaluate has no timeout
            limit = self.opts.scroll_timeout + self.opts.wait_timeout + 60
            media = await asyncio.wait_for(
                behave(
                    page,
                    self.opts,
                    self.traffic,
                    result.notes,
                    shown=mask_url(url),
                    events=self.ctx.events,
                ),
                limit,
            )
            for media_url in media:
                self.fetch_later.setdefault(media_url, "media")
            info = await asyncio.wait_for(page.evaluate(browsers.PAGE_INFO_JS), timeout_ms / 1000)
            result.title = info.get("title")
            result.text = str(info.get("text") or "")
            result.lang = info.get("lang")
            await self._artifacts(page, tools, package, result, int(info.get("height") or 0))
            await self.traffic.quiet(SETTLE_TIMEOUT)
            await self.drain(DRAIN_TIMEOUT)
        except (Error, TimeoutError) as exc:
            result.error = result.error or _navigation_error(exc)
            self.stats.errors += 1
            self.ctx.events.warning(f"{mask_url(url)}: {result.error}")
        finally:
            await page.close()
            await self.drain(1.0)
            self.traffic.give_up()
        await self.fetch_media()
        if result.final_url is not None:
            result.record = self.recorded.get(urldefrag(result.final_url)[0])
            if result.record is None and result.error is None:
                result.error = "the page did not come whole, so it is not recorded"
                self.ctx.events.warning(f"{mask_url(url)}: {result.error}")
        self._write_page_resources(result)
        self.ctx.events.emit(
            "log",
            level="info",
            message=f"page {n}/{len(self.pages)}: {result.status} "
            + mask_url(result.final_url or url)
            + (f" — {result.title}" if result.title else ""),
        )
        return result

    async def _artifacts(
        self, page: Page, tools: Page, package: PackageWriter, result: PageResult, height: int
    ) -> None:
        from playwright.async_api import Error

        n = result.n
        if self.opts.screenshot:
            await page.evaluate("window.scrollTo(0, 0)")
            clip: FloatRect | None = None
            if height > MAX_SCREENSHOT_HEIGHT:
                width = page.viewport_size["width"] if page.viewport_size else 1366
                clip = {"x": 0, "y": 0, "width": width, "height": MAX_SCREENSHOT_HEIGHT}
                result.notes.append("screenshot_cut")
            try:
                png = await page.screenshot(full_page=True, type="png", clip=clip)
            except Error as exc:
                self.ctx.events.warning(
                    f"{mask_url(result.url)}: no full-page screenshot: {first_line(exc)}"
                )
                png = await page.screenshot(type="png")
                result.notes.append("screenshot_viewport_only")
            relpath = f"screenshots/{n}.png"
            package.path(relpath).write_bytes(png)
            package.register(relpath, "screenshot", "image/png")
            result.files["screenshot"] = relpath
            try:
                thumb = await browsers.thumbnail(tools, await page.screenshot(type="png"))
            except Error as exc:
                thumb = None
                log.debug("no thumbnail: %s", exc)
            if thumb:
                relpath = f"screenshots/{n}.thumb.webp"
                package.path(relpath).write_bytes(thumb)
                package.register(relpath, "screenshot", "image/webp")
                result.files["thumbnail"] = relpath
        if self.opts.pdf and not self.opts.headful:
            try:
                pdf = await page.pdf(print_background=True)
            except Error as exc:
                self.ctx.events.warning(f"{mask_url(result.url)}: no PDF: {first_line(exc)}")
            else:
                relpath = f"files/{n}.pdf"
                package.path(relpath).write_bytes(pdf)
                package.register(relpath, "pdf", "application/pdf")
                result.files["pdf"] = relpath
        if self.opts.dom_snapshot:
            # the base of the document is its URL without secret parameters (FR-REC-02)
            source = mask_url(result.final_url or result.url)
            html = await page.evaluate(
                browsers.DOM_SNAPSHOT_JS, {"source": source, "saved": utc_now(), "base": source}
            )
            relpath = f"files/{n}.html"
            package.path(relpath).write_text(str(html), encoding="utf-8")
            package.register(relpath, "view", "text/html")
            result.files["dom"] = relpath

    def _write_page_resources(self, result: PageResult) -> None:
        """Screenshot and DOM snapshot as WARC resource records (catalog 1.2, step 6)."""
        recorder = self.ctx.recorder
        assert recorder is not None
        package = self.ctx.require_package()
        for kind, prefix, mime in (
            ("screenshot", "urn:maruvan:screenshot:", "image/png"),
            ("dom", "urn:maruvan:dom:", "text/html"),
        ):
            relpath = result.files.get(kind)
            if relpath is None:
                continue
            uri = prefix + (result.final_url or result.url)
            ids = recorder.write_resource(
                uri,
                mime,
                package.path(relpath).read_bytes(),
                concurrent_to=(result.record or {}).get("response") or None,
            )
            self.entries.append(
                index_entry(
                    url=mask_url(uri),
                    warc_date=ids["date"],
                    mime=mime,
                    status=0,
                    digest=ids["payload_digest"],
                    length=ids["length"],
                    offset=ids["offset"],
                    filename=ids["file"],
                    record_type="resource",
                )
            )

    # --- results --------------------------------------------------------------------------

    def _finish(self, package: PackageWriter, results: list[PageResult]) -> RunOutput:
        saved = [r for r in results if r.error is None and r.final_url is not None]
        if not saved:
            reasons = "; ".join(f"{mask_url(r.url)}: {r.error}" for r in results)
            if results and all(r.blocked for r in results):
                hint = proxy_hint(self.ctx.http.proxied(results[0].url))
                if (profile := self.session.profile) is not None:
                    hint = f"check that the login of {profile.ref} has not ended, or {hint}"
                raise Blocked(f"the site blocks the browser: {reasons}; {hint}")
            raise MaruvanError(f"no page could be loaded: {reasons}")
        index = WebIndex(package.data / "web")
        index.entries = self.entries
        for result in saved:
            assert result.final_url is not None and result.record is not None
            index.add_page(
                url=mask_url(result.final_url),
                warc_date=result.record["date"],
                title=result.title,
                status=result.status or 0,
            )
        rows = [_page_row(result) for result in results]
        with package.path(PAGES).open("w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        package.register(PAGES, "raw", "application/jsonl")
        entities = [
            page_entity(self.ctx, new_id("ent"), row, self.session.name)
            for row in rows
            if row["record"]
        ]
        logs = self._write_logs(package.data / "web" / "logs")
        recorder = self.ctx.recorder
        if recorder is not None:
            recorder.close()
        written = index.write(
            title=self.ctx.warc_info.get("description", "Web page"),
            main_page=mask_url(saved[0].final_url or saved[0].url),
        )
        roles = {"pages.jsonl": "pages", "index.cdxj": "cdxj"}
        for path in written:
            package.register(path.relative_to(package.data).as_posix(), roles.get(path.name, "raw"))
        for path in logs:
            package.register(path.relative_to(package.data).as_posix(), "log")

        failed = [r for r in results if r.error is not None or r.final_url is None]
        limited = [r for r in saved if "scroll_timeout" in r.notes]
        skipped = Counter(row[3].split(":", 1)[0] for row in self.skipped_log)
        coverage: dict[str, Any] = {
            "complete": not failed and not limited,
            "pages": [_page_coverage(r) for r in results],
            "skipped": [{"reason": k, "count": v} for k, v in sorted(skipped.items())],
        }
        output = RunOutput(
            entities=entities,
            stats={
                "entities": {"page": len(entities)},
                "pages": len(saved),
                "requisites": max(0, self.stats.responses - len(saved)),
                "revisits": self.stats.revisits,
                "bytes": self.stats.bytes,
                "errors": self.stats.errors,
                "statuses": {str(k): v for k, v in sorted(self.stats.statuses.items())},
            },
            coverage=coverage,
            status="complete" if coverage["complete"] else "partial",
            robots_policy=self.robots.policy,
            software=self.session.software(),
            environment=self.session.environment(),
        )
        problems = []
        if failed:
            problems.append(f"{len(failed)} of {len(results)} pages failed")
        if limited:
            problems.append(
                f"scroll_timeout reached on {len(limited)} page(s); raise it to save more"
            )
        if problems:
            output.message = "; ".join(problems)
        return output

    def _write_logs(self, directory: Path) -> list[Path]:
        """``logs/crawl.log.tsv`` and ``logs/skipped.tsv`` as in ``web.site.http``."""
        directory.mkdir(parents=True, exist_ok=True)
        written = []
        for name, titles, rows in (
            ("crawl.log.tsv", CRAWL_LOG_HEADER, self.crawl_log),
            ("skipped.tsv", SKIPPED_LOG_HEADER, self.skipped_log),
        ):
            path = directory / name
            with path.open("w", encoding="utf-8", newline="") as fh:
                for row in (titles, *rows):
                    cells = ("" if v is None else str(v) for v in row)
                    fh.write("\t".join(c.replace("\t", " ").replace("\n", " ") for c in cells))
                    fh.write("\n")
            written.append(path)
        return written


PAGES = "raw/browser/pages.jsonl"
FILE_FIELDS = {
    "screenshot": "screenshot",
    "thumbnail": "thumbnail",
    "pdf": "pdf",
    "dom": "dom_snapshot",
}
"""Fields of ``extra`` with the files of a page, by their kind."""


def _page_row(result: PageResult) -> dict[str, Any]:
    """A line of ``raw/browser/pages.jsonl``. The text of a page as it was on the screen is
    nowhere else in the package: WARC has what the scripts made it from."""
    record = result.record if result.error is None else None
    return {
        "n": result.n,
        "url": mask_url(result.url),
        "final_url": mask_url(result.final_url) if result.final_url else None,
        "status": result.status,
        "mime": result.mime,
        "error": result.error,
        "notes": sorted(set(result.notes)),
        "title": result.title,
        "lang": result.lang,
        "text": result.text,
        "files": {kind: f"data/{path}" for kind, path in result.files.items()},
        "record": {"file": record["file"], "offset": int(record["offset"])} if record else None,
    }


def row_of(entity: dict[str, Any]) -> dict[str, Any]:
    """The line of a page that has an entity."""
    extra, place = entity["extra"], entity["raw_ref"]
    return {
        "url": extra.get("requested_url") or entity["url"],
        "final_url": entity["url"],
        "status": extra["status"],
        "mime": extra["mime"],
        "error": None,
        "notes": extra.get("notes") or [],
        "title": entity["title"],
        "lang": entity["lang"],
        "text": entity["text"] or "",
        "files": {kind: extra[name] for kind, name in FILE_FIELDS.items() if name in extra},
        "record": {
            "file": place["artifact"].removeprefix("data/web/archive/"),
            "offset": int(place["locator"].removeprefix("offset:")),
        },
    }


def page_entity(owner: Owner, entity_id: str, row: dict[str, Any], browser: str) -> dict[str, Any]:
    """The entity of a page from its line; ``browser`` has the name and version of it."""
    extra: dict[str, Any] = {
        "status": row["status"],
        "mime": row["mime"],
        "browser": browser,
        **{FILE_FIELDS[kind]: path for kind, path in row["files"].items()},
    }
    if row["final_url"] != row["url"]:
        extra["requested_url"] = row["url"]
    if row["notes"]:
        extra["notes"] = row["notes"]
    text = row["text"].strip()
    content = f"{row['title'] or ''}\n{text}".encode()
    return {
        "id": entity_id,
        "project_id": owner.project_id,
        "kind": "page",
        "platform": None,
        "native_id": row["final_url"],
        "url": row["final_url"],
        "title": row["title"],
        "text": text or None,
        "lang": row["lang"],
        "extra": extra,
        "raw_ref": {
            "capture_id": owner.capture_id,
            "artifact": f"data/web/archive/{row['record']['file']}",
            "locator": f"offset:{row['record']['offset']}",
        },
        "first_seen_capture_id": owner.capture_id,
        "last_seen_capture_id": owner.capture_id,
        "deleted_detected_at": None,
        "content_hash": "sha256:" + hashlib.sha256(content).hexdigest(),
    }


def _navigation_error(exc: BaseException) -> str:
    text = first_line(exc)
    if "Download is starting" in text:
        return "the URL is a file download; use the file.http strategy"
    for code in (
        "ERR_NAME_NOT_RESOLVED",
        "ERR_CONNECTION_REFUSED",
        "ERR_CONNECTION_RESET",
        "ERR_CERT_",
        "ERR_TIMED_OUT",
        "ERR_ABORTED",
    ):
        if code in text:
            return text[text.find("net::") :] if "net::" in text else text
    return text


def _page_coverage(result: PageResult) -> dict[str, Any]:
    entry: dict[str, Any] = {"url": mask_url(result.url), "status": result.status}
    if result.final_url and result.final_url != result.url:
        entry["final_url"] = mask_url(result.final_url)
    if result.error:
        entry["error"] = result.error
    if result.notes:
        entry["notes"] = sorted(set(result.notes))
    return entry


__all__ = ["PAGES", "WebPageBrowser", "WebPageBrowserOptions", "page_entity", "row_of"]
