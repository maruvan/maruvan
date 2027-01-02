"""Strategy ``web.site.browser``: a website crawled in a browser (ADR-0005, ADR-0056).

The crawl is that of ``web.site.http``: the scope, the queue, robots.txt, the limits and the
resume are the same code. Only a page is opened in another way: a tab of an installed Chrome or
Edge loads it, scrolls it and tells what it got. Files, sitemaps and everything that is not a
page come over HTTP as before.

One opened page is a :class:`Visit`. Its answers wait in temporary files until the page has
come to rest, and then all of them get into the capture in one transaction, so a crawl that is
killed never has a half of a page (AC-04).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import socket
import tempfile
import time
from collections.abc import Callable, Iterable
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field, fields
from http.cookiejar import Cookie
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Self
from urllib.parse import urldefrag, urlsplit

from pydantic import BaseModel, Field

from maruvan_core.addresses import is_internal
from maruvan_core.context import JobContext
from maruvan_core.cookies import StoredCookie
from maruvan_core.credentials import BROWSER_PROFILE, NAME_PATTERN
from maruvan_core.errors import (
    ConnectionLost,
    InternalAddress,
    MaruvanError,
    Unreachable,
)
from maruvan_core.hosts import ascii_host
from maruvan_core.http import Captured, certificate_hint, describe_error
from maruvan_core.ids import new_id
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    NEEDS_INSTALL,
    NEEDS_NOTHING,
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
from maruvan_core.writing import Writes

from . import browser as browsers
from .browser_page import (
    PROFILE_RISK,
    SETTLE_TIMEOUT,
    Answer,
    Session,
    Traffic,
    behave,
    first_line,
    phrase,
)
from .filetypes import PAGE, url_class
from .formats import BROWSER_FORMATS, extra_schema
from .htmlparse import MAX_TEXT, ParsedPage, parse_html
from .web_page_browser import PAGES, page_entity, row_of
from .web_site_http import (
    HTML_TYPES,
    INTERNAL,
    OUTSIDE,
    PLATFORM_NOTE,
    Crawl,
    Frontier,
    Item,
    WebSiteHttp,
    WebSiteHttpOptions,
    _found,
    needs_browser,
)

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Page, Playwright, Request, Response, Route

log = logging.getLogger(__name__)

VISIT_TRIES = 2
"""How often a page is opened whose tab or browser crashed."""
MAX_CRASHES = 5
"""Crashes in a row after which the crawl stops: the browser does not work here."""
MAX_MOVES = 5
"""How often a script may send the window elsewhere before the page is taken as it is."""
DRAIN_TIMEOUT = 15.0
FRAME_TIMEOUT = 5.0
CLOSE_TIMEOUT = 10.0
SPARE_TIME = 120.0
"""Seconds that a page may take beyond the time its options give it."""
SECONDS_PER_PAGE = 4.0
"""What a page takes with the default options, for the warning about a long crawl."""
LONG_CRAWL_PAGES = 10_000
NO_CONTENT = frozenset({204, 205})
METHODS = frozenset({"GET", "POST", "PUT"})
"""Of the answers that are kept. An index has no place for the answer to a HEAD."""
TEMPLATE = re.compile(r"\{\{|\$\{|<%|\{%|%7B%7B|\$%7B|%3C%25|%7B%25", re.IGNORECASE)
"""Marks of a template in the HTML of a site: its scripts make an address of it."""
RESOURCES = {
    "stylesheet": "stylesheet",
    "script": "script",
    "image": "image",
    "font": "font",
    "media": "video",
    "document": "frame",
}
"""The URL class of what a page loads, by what asked for it."""

SNAPSHOT_JS = """
() => {
  const shadow = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll("*")) {
      if (!el.shadowRoot) continue;
      const shown = [...el.shadowRoot.children]
        .filter((child) => !/^(style|script|link|template)$/i.test(child.tagName))
        .map((child) => child.innerText || "");
      shadow.push({html: el.shadowRoot.innerHTML, text: shown.join("\\n")});
      walk(el.shadowRoot);
    }
  };
  walk(document);
  return {
    html: document.documentElement ? document.documentElement.outerHTML : "",
    url: location.href,
    base: document.baseURI,
    encoding: document.characterSet,
    shadow,
  };
}
"""


class PageCrashed(MaruvanError):
    """The tab or the browser stopped working: no fault of the site."""


class BrowserLost(ConnectionLost):
    """The browser cannot be started again. The partial capture stays, as when the network
    goes away: the same command goes on from it."""


class WebSiteBrowserOptions(WebSiteHttpOptions):
    # options of the crawl over HTTP that mean nothing here, or are not made yet
    continue_partial: ClassVar[bool] = False  # type: ignore[misc]
    escaped_fragment: ClassVar[bool] = False  # type: ignore[misc]
    remote_encoding: ClassVar[str] = "auto"  # type: ignore[misc]

    concurrency: int = Field(default=2, ge=1, le=4, description="Pages open at the same time.")
    wait_timeout: int = Field(
        default=30, ge=1, le=600, description="Seconds to wait for load and a quiet network."
    )
    autoscroll: bool = Field(
        default=True, description="Scroll each page until it stops growing (lazy loading)."
    )
    scroll_timeout: int = Field(
        default=20, ge=1, le=3600, description="Seconds of scrolling on each page."
    )
    expand_selectors: list[str] = Field(
        default_factory=list,
        description="CSS selectors of 'show more' buttons, clicked until nothing new appears.",
    )
    play_media: bool = Field(
        default=True, description="Start video and audio and save their files whole."
    )
    hash_routes: bool = Field(
        default=True,
        description=(
            "Take addresses such as /#/about and /#!/news as pages of their own: some sites "
            "built with JavaScript keep the address of a page after the #."
        ),
    )
    viewport: str = Field(
        default="desktop",
        pattern=r"^(desktop|mobile|[1-9][0-9]{2,4}x[1-9][0-9]{2,4})$",
        description="desktop (1366x768), mobile, or WIDTHxHEIGHT such as 1920x1080.",
    )
    headful: bool = Field(default=False, description="Show the browser window.")
    browser: Literal["auto", "chrome", "msedge", "chromium"] = Field(
        default="auto",
        description="auto: installed Chrome, then Edge, then Chromium for Playwright.",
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


class WebSiteBrowser(WebSiteHttp):
    id: ClassVar[str] = "web.site.browser"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Веб-копия сайта (обход в браузере)",
        "en": "Website copy (browser crawl)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Обход сайта в браузере: каждая страница открывается, выполняет свои скрипты и "
            "прокручивается; WARC в раскладке WACZ"
        ),
        "en": (
            "Crawl a website in a browser: each page is opened, runs its scripts and is "
            "scrolled; WARC with a WACZ layout"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Сохраняет сайты, содержимое которых строит JavaScript",
            "Находит ссылки, которые появляются после загрузки и прокрутки",
        ),
        "en": (
            "Saves sites whose content is built by JavaScript",
            "Finds links that appear after loading and scrolling",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Медленнее HTTP-обхода на порядок: страница занимает несколько секунд",),
        "en": ("About ten times slower than an HTTP crawl: a page takes several seconds",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"website"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {"warc_output", "resumable", "needs_browser"}
    )
    requires: ClassVar[tuple[str, ...]] = ("browser",)
    permissions: ClassVar[frozenset[str]] = frozenset(
        {
            "network",
            "browser",
            "credentials:browser_profile",
            "credentials:client_cert",
        }
    )
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"page", "file"}),
        platform=None,
        extra_schema=extra_schema("web.site.browser"),
        formats=BROWSER_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = WebSiteBrowserOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        cons: list[Text] = []
        warnings: list[Text] = []
        access = NEEDS_NOTHING
        if candidate.resource_type != "website":  # a platform: its API saves the sources
            rating = {"completeness": 0.5, "speed": 0.05, "reliability": 0.6}
            cons.append(PLATFORM_NOTE)
        elif needs_browser(candidate):
            rating = {"completeness": 0.9, "speed": 0.1, "reliability": 0.7}
        else:
            rating = {"completeness": 0.8, "speed": 0.1, "reliability": 0.7}
            cons.append(
                {
                    "ru": "Сайт без JavaScript HTTP-обход сохранит не хуже и быстрее",
                    "en": "A site without JavaScript is saved equally well over HTTP, and faster",
                }
            )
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
            rating=Rating(access=access, **rating),
            cons=cons,
            warnings=warnings,
            requires=["browser"],
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        plan = await super().estimate(ctx, candidate, options)
        opts = WebSiteBrowserOptions.model_validate(options.model_dump(exclude_unset=True))
        warnings: list[str] = plan["warnings"]
        if opts.profile is not None:
            warnings.append(PROFILE_RISK)
            warnings.append(
                f"{opts.profile}: the capture is made with a login and contains personal data; "
                "cookies are masked in WARC"
            )
        pages = plan["estimate"]["pages"]
        if pages is not None and pages > LONG_CRAWL_PAGES:
            hours = min(pages, opts.max_pages) * SECONDS_PER_PAGE / opts.concurrency / 3600
            warnings.append(
                f"the site names {pages} pages: a browser needs about {hours:.0f} hours for "
                f"{min(pages, opts.max_pages)} of them; web.site.http is about ten times faster "
                "if the site shows its content without JavaScript"
            )
        plan["browser"] = None
        try:
            browsers.require_playwright()
            from playwright.async_api import async_playwright

            async with async_playwright() as playwright:
                session = _session(ctx, opts)
                browser, channel = await browsers.launch(
                    playwright, session.choice, headless=True, proxy=None
                )
                plan["browser"] = f"{channel} {browser.version}"
                await browser.close()
        except browsers.BrowserMissing as exc:
            warnings.append(str(exc))
        return plan

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        browsers.require_playwright()
        return await super().run(ctx, candidate, options)

    def crawl(
        self,
        ctx: JobContext,
        candidate: ResourceCandidate,
        options: BaseModel,
        *,
        dry_run: bool = False,
    ) -> BrowserCrawl:
        opts = WebSiteBrowserOptions.model_validate(options.model_dump(exclude_unset=True))
        return BrowserCrawl(ctx, candidate, opts, dry_run=dry_run)


def _session(ctx: JobContext, opts: WebSiteBrowserOptions) -> Session:
    return Session(
        ctx,
        choice=opts.browser,
        viewport=opts.viewport,
        headful=opts.headful,
        profile=opts.profile,
    )


# --- one opened page ------------------------------------------------------------------------


@dataclass(frozen=True)
class Snapshot:
    """The HTML of a document as its scripts have made it."""

    html: str
    url: str
    encoding: str


@dataclass
class View:
    """What a page showed when it had come to rest."""

    address: str
    """The one in the address bar: a script may have changed it."""
    title: str | None
    text: str
    lang: str | None
    page: Snapshot
    more: list[Snapshot] = field(default_factory=list)
    """The page before it was scrolled, what is in its shadow trees, and its frames."""


@dataclass
class Loaded(Captured):
    """The answer for an address of the queue, with what the browser made of it."""

    address: str = ""
    """As the queue has it: ``url`` is without the ``#``."""
    view: View | None = None
    notes: list[str] = field(default_factory=list)

    @classmethod
    def of(cls, answer: Captured, address: str) -> Self:
        values = {f.name: getattr(answer, f.name) for f in fields(Captured)}
        return cls(**values, address=address)


@dataclass
class Got:
    """An answer that the browser got, with its body on the disk."""

    number: int
    captured: Captured
    key: str
    """The same for two answers that tell the same."""
    main: bool
    frame: bool
    resource: str
    missing: str | None


@dataclass
class Document:
    """A document of the window and what was loaded while it was there."""

    got: Got
    resources: list[Got] = field(default_factory=list)


class Visit:
    """One opened page: the documents of its window, one after another, and their answers.

    A redirect gives a document too. The crawl takes them one by one, each under the rules of
    the project, as if it had asked for them itself.
    """

    def __init__(
        self,
        url: str,
        folder: Path,
        known: Callable[[str], bool],
        events: Any,
        limit: int,
        writes: Writes,
    ) -> None:
        self.url = url
        self.address = url
        """The address in the queue whose document is taken now."""
        self.folder = folder
        self.known = known
        """Whether the capture has an answer with this key."""
        self.events = events
        self.limit = limit
        self.writes = writes
        self.got: list[Got] = []
        self.later: dict[str, str] = {}
        """What the browser could not give whole, to be fetched over HTTP."""
        self.failed: dict[str, str] = {}
        self.notes: list[str] = []
        self.view: View | None = None
        self.requests = 0
        """Documents that the window asked for: it grows when a script sends it elsewhere."""
        self.documents: list[Document] = []
        self.at = 0

    # --- what the browser gets (:class:`~.browser_page.Keeper`)

    def keep(self, answer: Answer) -> None:
        if answer.method not in METHODS:
            return
        document = answer.main or answer.frame
        missing = answer.missing
        if missing is None and len(answer.body) > self.limit:
            missing = "large"
        if missing is not None and not answer.main:
            if answer.method == "GET":
                self.later.setdefault(answer.url, missing)
            else:
                self.failed.setdefault(answer.url, f"{missing}:{answer.method}")
            return
        sha1 = hashlib.sha1(answer.body).hexdigest()
        location = next((v for k, v in answer.headers if k.lower() == "location"), "")
        told = (answer.method, answer.url, str(answer.status), location, sha1)
        asked = hashlib.sha1(answer.request_body or b"").hexdigest()
        key = hashlib.sha256("\n".join((*told, asked)).encode()).hexdigest()[:32]
        if not document and self.known(key):
            return
        captured = Captured(
            url=answer.url,
            status=answer.status,
            reason=answer.reason or phrase(answer.status),
            http_version="HTTP/1.1",
            request_headers=answer.request_headers,
            response_headers=answer.headers,
            body_path=self._spool(answer.body),
            size=len(answer.body),
            sha256=hashlib.sha256(answer.body).hexdigest(),
            sha1=sha1,
            ip=answer.ip,
            method=answer.method,
            request_body=answer.request_body,
            date=answer.date,
        )
        self.got.append(
            Got(
                answer.number,
                captured,
                key,
                answer.main,
                answer.frame,
                answer.resource,
                missing,
            )
        )

    def _spool(self, body: bytes) -> Path:
        with self.writes.to(self.folder):
            fd, name = tempfile.mkstemp(prefix="maruvan-", suffix=".body", dir=self.folder)
            with os.fdopen(fd, "wb") as fh:
                fh.write(body)
        return Path(name)

    def skip(self, url: str, reason: str) -> None:
        self.failed.setdefault(url, reason)

    def broken(self, url: str, error: Exception) -> None:
        self.events.warning(f"{mask_url(url)}: not recorded: {describe_error(error)}")

    def on_request(self, request: Request) -> None:
        with suppress(Exception):  # requests of workers have no frame
            if request.is_navigation_request() and request.frame.parent_frame is None:
                self.requests += 1

    # --- the documents of the window

    @property
    def answered(self) -> bool:
        return any(got.main for got in self.got)

    def settle(self) -> None:
        """Divide the answers among the documents, in the order in which they came."""
        documents: list[Document] = []
        for got in sorted(self.got, key=lambda got: got.number):
            if got.main:
                documents.append(Document(got))
            elif documents:
                documents[-1].resources.append(got)
        asked = urldefrag(self.url)[0]
        # a page that came back to its own address, with a cookie or after a reload: the last
        # answer is the page
        places = [n for n, d in enumerate(documents) if d.got.captured.url == asked]
        self.at = places[-1] if places else 0
        sent = next(
            (n for n, d in enumerate(documents) if n > self.at and d.got.captured.method != "GET"),
            None,
        )
        if sent is not None:
            # a form that a script sent: no address of the queue has its answer
            documents = documents[:sent]
            self.view = None
        self.documents = documents
        if documents:
            # the browser may write the address in another way
            documents[self.at].got.captured.url = asked

    @property
    def current(self) -> Document:
        return self.documents[self.at]

    @property
    def last(self) -> bool:
        return self.at + 1 >= len(self.documents)

    @property
    def following(self) -> str | None:
        """Where the window went from the document that is taken now."""
        if self.last:
            return None
        url = self.documents[self.at + 1].got.captured.url
        shown = self.view.address if self.view is not None else ""
        end = self.at + 2 >= len(self.documents)
        return shown if end and urldefrag(shown)[0] == url else url

    def go_to(self, address: str) -> bool:
        """Take the document of this address, if the window had it later on."""
        url = urldefrag(address)[0]
        places = [
            n for n, d in enumerate(self.documents) if n > self.at and d.got.captured.url == url
        ]
        if not places:
            return False
        self.at = places[-1]
        return True

    def close(self) -> None:
        for got in self.got:
            got.captured.body_path.unlink(missing_ok=True)


# --- the browser ------------------------------------------------------------------------------


class Window:
    """A running browser with the window whose tabs open the pages."""

    def __init__(self, stack: AsyncExitStack, context: BrowserContext) -> None:
        self.stack = stack
        self.context = context
        self.open = True
        self.greeted = False
        """The cookies of the capture are in it."""
        context.on("close", self._on_close)

    def _on_close(self, _: object) -> None:
        self.open = False

    async def close(self) -> None:
        self.open = False
        with suppress(Exception):  # a browser that crashed is closed already
            await self.stack.aclose()


class BrowserCrawl(Crawl):
    """The crawl of ``web.site.http`` that opens the pages in a browser."""

    fatal: ClassVar[tuple[type[Exception], ...]] = (*Crawl.fatal, BrowserLost)
    opts: WebSiteBrowserOptions

    def __init__(
        self,
        ctx: JobContext,
        candidate: ResourceCandidate,
        opts: WebSiteBrowserOptions,
        *,
        dry_run: bool = False,
    ) -> None:
        super().__init__(ctx, candidate, opts, dry_run=dry_run)
        self.session = _session(ctx, opts)
        if "per_host_connections" not in (ctx.network or {}):
            # a tab holds its place at the host as long as the page is open
            self.limiter.connections = opts.concurrency
        self.playwright: Playwright | None = None
        self.window: Window | None = None
        self._starting = asyncio.Lock()
        self._crashes = 0
        self._visits: dict[str, Visit] = {}
        """The pages being taken into the capture, by the address of the document."""
        self._challenged: set[str] = set()
        self._closing: set[asyncio.Task[None]] = set()

    async def run(self) -> RunOutput:
        from playwright.async_api import async_playwright

        self.session.warn()
        async with self.session.gate, async_playwright() as playwright:
            self.playwright = playwright
            try:
                self.window = await self._start(playwright)
                self.ctx.warc_info.update(self.session.warc_info(self.robots_policy))
                self._note(
                    f"browser {self.session.name}{'' if self.opts.headful else ' (headless)'}: "
                    f"{self.opts.concurrency} page(s) at a time"
                )
                output = await super().run()
            finally:
                for visit in self._visits.values():
                    visit.close()
                if self.window is not None:
                    await self.window.close()
        output.software = [*output.software, *self.session.software()]
        output.environment = {**output.environment, **self.session.environment()}
        return output

    async def _start(self, playwright: Playwright) -> Window:
        stack = AsyncExitStack()
        try:
            browser = await self.session.launch(playwright)
            stack.push_async_callback(browser.close)
            context = await self.session.window(playwright, browser, stack)
            if self.session.profile is not None:
                await browser.close()  # it only said its name: the profile has a browser of its own
            if self.robots_policy == "all":
                await context.route("**/*", self._robots_route)
        except BaseException:
            await stack.aclose()
            raise
        return Window(stack, context)

    async def _ready(self) -> Window:
        """The window, in a new browser when the one before is gone."""
        async with self._starting:
            if self.window is None or not self.window.open:
                assert self.playwright is not None
                if self.window is not None:
                    await self.window.close()
                    self.ctx.events.warning("the browser stopped working: it is started again")
                try:
                    self.window = await self._start(self.playwright)
                except Exception as exc:
                    raise BrowserLost(
                        f"the browser stopped working and cannot be started again: "
                        f"{first_line(exc)}; run the same command again to continue"
                    ) from exc
            window = self.window
            if not window.greeted:
                window.greeted = True
                await self._greet(window)
            return window

    async def _robots_route(self, route: Route) -> None:
        """``robots_policy: all``: what robots.txt closes is not loaded either. The page itself
        was judged when it was queued."""
        request = route.request
        main = False
        with suppress(Exception):
            main = request.is_navigation_request() and request.frame.parent_frame is None
        if not main and request.url.startswith(("http://", "https://")):
            await self.robots_for(request.url)
            if not self.allowed(request.url, "requisite"):
                self.frontier.offsite(self.canonical(request.url) or request.url, None, ROBOTS)
                await route.abort("blockedbyclient")
                return
        await route.continue_()

    # --- cookies ------------------------------------------------------------------------------

    def logged_in(self, url: str) -> bool:
        # the browser sends the login of its profile wherever it belongs, also before the first
        # page of a resumed crawl has shown its cookies
        return self.session.profile is not None or super().logged_in(url)

    async def _greet(self, window: Window) -> None:
        """Give a new window the cookies of the capture: those from before a restart."""
        from playwright.async_api import Error

        if self.session.profile is not None:
            return  # the profile keeps its own
        cookies: list[Any] = [_for_browser(cookie) for cookie in self.ctx.http.cookies.jar]
        if cookies:
            with suppress(Error):
                await window.context.add_cookies(cookies)

    async def _follow_cookies(self, window: Window) -> None:
        """Files of the site are fetched over HTTP: they get the cookies of the browser. Those of
        a profile are a login, which goes to the site only and is never written down."""
        from playwright.async_api import Error

        try:
            found = [_from_browser(cookie) for cookie in await window.context.cookies()]
        except Error:
            return  # the next page tells
        cookies = [cookie for cookie in found if cookie is not None]
        hosts = None
        if self.session.profile is not None:
            hosts = sorted(
                {urlsplit(f"//{netloc}").hostname or "" for netloc in self.scope_netlocs}
            )
            cookies = [cookie for cookie in cookies if any(map(cookie.reaches, hosts))]
        self.ctx.http.follow_browser(hosts, cookies)

    # --- addresses ----------------------------------------------------------------------------

    def canonical(self, url: str, *, sessions: bool = True, profile: bool = True) -> str | None:
        found = super().canonical(url, sessions=sessions, profile=profile)
        if found is None or not self.opts.hash_routes:
            return found
        return at_route(found, route_of(url))

    def _address(self, captured: Captured) -> str:
        return captured.address if isinstance(captured, Loaded) else super()._address(captured)

    def _enqueue(
        self,
        frontier: Frontier,
        raw: str,
        kind: str,
        depth: int,
        via: str | None,
        **more: Any,
    ) -> None:
        if not TEMPLATE.search(raw):
            super()._enqueue(frontier, raw, kind, depth, via, **more)

    # --- opening a page -----------------------------------------------------------------------

    async def _visit(self, url: str, *, brief: bool = False) -> Visit:
        """Open an address in a tab and wait until the page has come to rest. ``brief``: only its
        answer is wanted."""
        if self.ctx.disk_guard is not None:
            await self.ctx.disk_guard.wait()
        for last in (False,) * (VISIT_TRIES - 1) + (True,):
            window = await self._ready()
            visit = Visit(
                url,
                self.ctx.require_package().tmp,
                self.frontier.has_answer,
                self.ctx.events,
                int(self.opts.max_file_bytes),
                self.ctx.http.writes,
            )
            try:
                await self._open(window, visit, brief)
                if self.ctx.write_failure is not None:
                    raise self.ctx.write_failure  # what the page loaded may be missing
            except PageCrashed as exc:
                self._crashes += 1
                if self._crashes >= MAX_CRASHES:
                    visit.close()
                    raise BrowserLost(
                        f"the browser crashed on {MAX_CRASHES} pages in a row: {exc}; run the "
                        "same command again to continue"
                    ) from exc
                if not (last and visit.answered):
                    visit.close()
                    if last:
                        raise
                    continue
                # the page as the server sent it is better than nothing
                visit.view = None
                visit.notes.append("crashed")
            except BaseException:
                visit.close()
                raise
            else:
                self._crashes = 0
                await self._follow_cookies(window)
            visit.settle()
            if not visit.documents:
                visit.close()
                raise ConnectionLost(f"{mask_url(url)}: the browser got no whole answer")
            return visit
        raise AssertionError("unreachable")

    async def _open(self, window: Window, visit: Visit, brief: bool) -> None:
        from playwright.async_api import Error

        traffic = Traffic(visit, self.session)
        crash = asyncio.Event()
        try:
            page = await window.context.new_page()
        except Error as exc:
            raise PageCrashed(first_line(exc)) from exc
        page.on("crash", lambda _: crash.set())
        page.on("popup", self._close_popup)
        page.on("request", visit.on_request)
        traffic.listen(page)
        limit = 2 * self.opts.wait_timeout + self.opts.scroll_timeout + SPARE_TIME
        loading = asyncio.ensure_future(self._load(page, traffic, visit, brief))
        crashed = asyncio.ensure_future(crash.wait())
        try:
            # a tab that crashed answers nothing any more: do not wait for it
            await asyncio.wait(
                {loading, crashed}, timeout=limit, return_when=asyncio.FIRST_COMPLETED
            )
            if loading.done():
                loading.result()
            elif not crash.is_set():
                visit.notes.append("stopped")  # its scripts hang
        except Error as exc:
            if crash.is_set() or not window.open or _is_crash(exc):
                raise PageCrashed(f"{mask_url(visit.url)}: {first_line(exc)}") from exc
            visit.notes.append("stopped")
            log.debug("%s stopped: %s", mask_url(visit.url), exc)
        finally:
            loading.cancel()
            crashed.cancel()
            await asyncio.gather(loading, crashed, return_exceptions=True)
            with suppress(Error, TimeoutError):
                await asyncio.wait_for(page.close(), CLOSE_TIMEOUT)
            await traffic.drain(1.0)
            traffic.give_up()
        if crash.is_set() or not window.open:
            raise PageCrashed(f"{mask_url(visit.url)}: the page crashed")

    def _close_popup(self, page: Page) -> None:
        """A window that a script opened: what it links to is found as a link, or not at all."""

        async def close() -> None:
            with suppress(Exception):
                await page.close()

        task = asyncio.ensure_future(close())
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def _load(self, page: Page, traffic: Traffic, visit: Visit, brief: bool) -> None:
        from playwright.async_api import Error

        timeout = self.opts.wait_timeout * 1000
        page.set_default_timeout(timeout)
        try:
            response = await page.goto(visit.url, wait_until="commit", timeout=timeout)
        except Error as exc:
            if _is_crash(exc):
                raise
            await traffic.drain(SETTLE_TIMEOUT)
            if visit.answered:
                return  # an error without a page, an empty answer, a download
            said = self.session.explain(visit.url, str(exc))
            raise _failure(visit.url, exc, said, self.opts.wait_timeout) from exc
        if brief or response is None or not await self._shows(visit.url, response):
            await traffic.drain(SETTLE_TIMEOUT)
            return
        for _ in range(MAX_MOVES):
            before = visit.requests
            try:
                await self._look(page, traffic, visit)
            except Error as exc:
                if _is_crash(exc) or visit.requests == before:
                    raise
                continue  # a script sent the window elsewhere
            if visit.requests == before:
                return
        visit.notes.append("keeps_moving")

    async def _shows(self, url: str, response: Response) -> bool:
        """Whether the answer is a page to look at, not an error or a file."""
        headers = await response.all_headers()
        host = urlsplit(url).netloc.lower()
        if headers.get("cf-mitigated", "").lower() == "challenge" and host not in self._challenged:
            self._challenged.add(host)
            self.ctx.events.warning(
                f"{host} shows a bot check (HTTP {response.status}); "
                "Maruvan does not bypass protections (FR-AGT-07)"
            )
        mime = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        return response.status == 200 and mime in HTML_TYPES

    async def _look(self, page: Page, traffic: Traffic, visit: Visit) -> None:
        """Wait for the page, do on it what the project wants, and take what it shows."""
        from playwright.async_api import TimeoutError as Slow

        visit.view = None
        deadline = time.monotonic() + self.opts.wait_timeout
        try:
            await page.wait_for_load_state("load", timeout=self.opts.wait_timeout * 1000)
        except Slow:
            visit.notes.append("wait_timeout")  # go on with what has loaded
        if not await traffic.quiet(max(0.0, deadline - time.monotonic())):
            visit.notes.append("wait_timeout")
        # a list that shows only the rows on the screen loses the first ones when it is scrolled
        first, _ = await self._snapshots(page)
        media = await behave(
            page,
            self.opts,
            traffic,
            visit.notes,
            shown=mask_url(visit.url),
            events=self.ctx.events,
        )
        for url in media:
            visit.later.setdefault(url, "media")
        await traffic.quiet(SETTLE_TIMEOUT)
        info = await page.evaluate(browsers.PAGE_INFO_JS)
        shown, hidden = await self._snapshots(page)
        text = "\n".join(part for part in (str(info.get("text") or ""), hidden) if part.strip())
        visit.view = View(
            address=page.url,
            title=info.get("title"),
            text=text[:MAX_TEXT],
            lang=info.get("lang"),
            page=shown[0],
            more=[*shown[1:], *first],
        )
        await traffic.drain(DRAIN_TIMEOUT)

    async def _snapshots(self, page: Page) -> tuple[list[Snapshot], str]:
        """The HTML of the page, of its shadow trees and of its frames of the same site, and the
        text of the shadow trees, which the text of the page does not have."""
        from playwright.async_api import Error

        parts: list[Snapshot] = []
        texts: list[str] = []
        for frame in page.frames:
            main = frame.parent_frame is None
            try:
                if not main:
                    address = self.canonical(frame.url)
                    if address is None or not self.in_area(address):
                        continue
                async with asyncio.timeout(None if main else FRAME_TIMEOUT):
                    found = await frame.evaluate(SNAPSHOT_JS)
            except (Error, TimeoutError):
                if main:
                    raise
                continue  # a frame that is gone, or that does not answer
            url, encoding = str(found["url"]), str(found["encoding"])
            snapshot = Snapshot(str(found["html"]), url, encoding)
            parts.insert(0, snapshot) if main else parts.append(snapshot)
            for tree in found["shadow"]:
                parts.append(Snapshot(str(tree["html"]), str(found["base"]), encoding))
                if main:
                    texts.append(str(tree["text"]))
        return parts, "\n".join(text for text in texts if text.strip())

    # --- asking -------------------------------------------------------------------------------

    @staticmethod
    def _in_browser(url: str) -> bool:
        """Whether an address is opened in a tab: the ending of a file says that it is none."""
        return url_class(url, PAGE) == PAGE

    async def _ask(
        self,
        url: str,
        kind: str,
        *,
        check: Callable[[Captured], str | None] = lambda _: None,
        **options: Any,
    ) -> Captured:
        visit = self._visits.get(url)
        if visit is None:
            if kind != "page" or not self._in_browser(url):
                answer = await self._ask_whole(urldefrag(url)[0], check=check, **options)
                return Loaded.of(answer, url)
            if self._leads_inside(url):
                raise InternalAddress("the address is of this computer or of its network")
            visit = self._visits[url] = await self._visit(url)
        got = visit.current.got
        captured = got.captured
        self._locate(self.frontier, captured)
        if self._is_inside(captured):
            raise InternalAddress("the address is of this computer or of its network")
        opened = 200 <= captured.status < 300 and captured.status not in NO_CONTENT
        if got.missing is not None or (opened and captured.mime not in HTML_TYPES):
            # a file, whose bytes the browser has decoded, or a page that a script left at once
            await self.limiter.wait_turn(urlsplit(url).netloc.lower())
            answer = await self._ask_whole(captured.url, check=check, **options)
            loaded = Loaded.of(answer, url)
            if answer.mime in HTML_TYPES:
                loaded.notes = [*visit.notes, "not_shown"]
            return loaded
        loaded = Loaded.of(captured, url)
        loaded.notes = list(visit.notes) if visit.last else []
        loaded.view = visit.view if visit.last else None
        if loaded.view is None and captured.status == 200:
            loaded.notes.append("not_shown")
        loaded.rejected = check(loaded)
        return loaded

    def _is_inside(self, captured: Captured) -> bool:
        """The network of the user answered for a public site (FR-CRW-02)."""
        if self.site_internal is not False or not self._guarded(captured.url):
            return False
        return bool(captured.ip and is_internal(captured.ip))

    def _host_failed(self, host: str, url: str, error: str, exc: BaseException) -> bool:
        if isinstance(exc, PageCrashed):
            return False  # the host has nothing to do with it
        return super()._host_failed(host, url, error, exc)

    async def _status_now(self, url: str) -> int:
        if not self._in_browser(url):
            return await super()._status_now(url)
        host = urlsplit(url).netloc.lower()
        async with self.limiter.semaphore(host):
            await self.limiter.wait_turn(host)
            try:
                visit = await self._visit(url, brief=True)
            except self.fatal:
                raise
            except Exception:
                return 0
        visit.close()
        return visit.current.got.captured.status

    # --- taking a visit into the capture ------------------------------------------------------

    async def _process(self, frontier: Frontier, item: Item) -> None:
        captured = await self._answer(frontier, item)
        if captured is None:
            return
        visit = self._visits.get(item.url)
        await self._keep(frontier, item, captured)
        if visit is not None and visit.address != item.url:
            # the next document of the window is here already: it is taken at once
            following = frontier.take_out_of_turn(visit.address, time.time())
            if following is not None:
                await self._attempt(frontier, following)

    async def _answer(self, frontier: Frontier, item: Item) -> Captured | None:
        captured = None
        try:
            captured = await super()._answer(frontier, item)
        finally:
            if captured is None:
                self._leave(item.url)
        return captured

    async def _keep(self, frontier: Frontier, item: Item, captured: Captured) -> None:
        try:
            await super()._keep(frontier, item, captured)
            self._pass_on(frontier, item)
        finally:
            self._leave(item.url)

    def _leave(self, url: str) -> None:
        if (visit := self._visits.pop(url, None)) is not None:
            visit.close()

    def _pass_on(self, frontier: Frontier, item: Item) -> None:
        """Keep the visit for the next document of the window, when the rules of the project have
        let its address into the queue."""
        visit = self._visits.get(item.url)
        target = visit.following if visit is not None else None
        known = frontier.find(item.url)
        if visit is None or target is None or known is None or known[1] != "done":
            return
        for sessions in (True, False):
            address = self.canonical(target, sessions=sessions)
            found = frontier.find(address) if address is not None else None
            if found is None or found[1] != "queued" or found[0].kind != "page":
                continue
            if visit.go_to(found[0].url):
                visit.address = found[0].url
                self._visits[visit.address] = self._visits.pop(item.url)
                return

    def _links(
        self, frontier: Frontier, item: Item, captured: Captured, ids: dict[str, str] | None
    ) -> str | None:
        visit = self._visits.get(item.url) if item.kind == "page" and ids is not None else None
        if visit is None or captured.status != 200:
            return super()._links(frontier, item, captured, ids)
        if (target := visit.following) is not None:
            super()._redirect(frontier, item, target)  # by a script: judged as one of the server
        self._save_resources(frontier, item, visit.current.resources)
        note = super()._links(frontier, item, captured, ids)
        if visit.last:
            hops = min(item.hops + 1, self.opts.requisites_depth)
            for url in visit.later:
                self._enqueue(frontier, url, "requisite", item.depth, item.url, hops=hops)
            for url, reason in visit.failed.items():
                address = self.canonical(url)
                gone = reason == "unfinished" or "ERR_ABORTED" in reason  # the page let it go
                if address is not None and not gone and not frontier.knows(address):
                    frontier.offsite(address, item.url, reason)
        return note

    def _redirect(self, frontier: Frontier, item: Item, location: str) -> None:
        """A browser keeps the route through a redirect of the server that has no ``#``."""
        if not urldefrag(location)[1]:
            location = at_route(location, route_of(item.url))
        super()._redirect(frontier, item, location)

    def _save_resources(self, frontier: Frontier, item: Item, resources: Iterable[Got]) -> None:
        """Write what a page loaded, unless the project does not want it or the capture has it."""
        for got in resources:
            captured = got.captured
            url = self.canonical(captured.url)
            if url is None:
                continue
            cls = url_class(url, "requisite", RESOURCES.get(got.resource))
            if (reason := self._unwanted(item, captured, url, cls)) is not None:
                frontier.offsite(url, item.url, reason)
                if reason == OUTSIDE and captured.method == "GET":
                    hops = item.hops + 1
                    frontier.hold(url, "requisite", item.depth, item.url, hops=hops, cls=cls)
                continue
            if not frontier.first_time(got.key):
                continue
            self._record(captured, "requisite")
            self.stats.requisites += 1
            if captured.method != "GET":
                continue
            hops = item.hops + 1
            if got.frame or captured.status != 200 or captured.mime not in HTML_TYPES:
                frontier.loaded(url, cls, item.depth, item.url, hops)
            # else a script fetched a page of the site: it is still to be opened as one
            super()._links(frontier, Item(url, "requisite", item.depth, hops), captured, None)

    def _unwanted(self, item: Item, captured: Captured, url: str, cls: str) -> str | None:
        """Why the project does not want a resource that the browser has loaded: the rules of
        the queue, which the browser does not ask."""
        if _found(self.exclude, url):
            return "exclude"
        if self._external(url) and not self.opts.external_requisites:
            return OUTSIDE
        if self._leads_inside(url) or self._is_inside(captured):
            return INTERNAL
        if (reason := self.types.by_url(url, cls)) is not None:
            return reason
        if (ignored := self.ignore.match(url)) is not None:
            return f"ignore:{ignored}"
        for name, hook in self.hooks:
            if self._hook(name, hook.accept_url, True, url, "requisite", item.url) is False:
                return f"hook:{name}"
        return self._check_response(Item(url, "requisite", item.depth), captured)

    def _read_page(self, captured: Captured) -> tuple[str, ParsedPage]:
        text, sent = super()._read_page(captured)
        view = captured.view if isinstance(captured, Loaded) else None
        if view is None:
            return text, sent
        page = _parse(view.page)
        for other in (*map(_parse, view.more), sent):
            page.links += other.links
            page.handler_links += other.handler_links
            for url, hint in other.hints.items():
                page.hints.setdefault(url, hint)
        # a script may have changed the address: what it shows there is a page of its own
        page.links.append((view.address, "page"))
        page.links = list(dict.fromkeys(page.links))
        page.handler_links = list(dict.fromkeys(page.handler_links))
        page.title, page.text, page.lang = view.title, view.text, view.lang
        return view.page.html, page

    def _page_entity(
        self, captured: Captured, parsed: ParsedPage, ids: dict[str, str]
    ) -> dict[str, Any]:
        address = mask_url(self._address(captured))
        row = {
            "url": address,
            "final_url": address,
            "status": captured.status,
            "mime": captured.mime,
            "notes": sorted(set(captured.notes)) if isinstance(captured, Loaded) else [],
            "title": parsed.title,
            "lang": parsed.lang,
            "text": parsed.text,
            "files": {},
            "record": {"file": ids["file"], "offset": int(ids["offset"])},
        }
        return page_entity(self.ctx, new_id("ent"), row, self.session.name)

    def _write_raw(self, frontier: Frontier, package: PackageWriter) -> None:
        """The text that the pages showed is nowhere else in the package (FR-ENT-07)."""
        rows = frontier.db.execute("SELECT data FROM entities ORDER BY id")
        with package.path(PAGES).open("w", encoding="utf-8") as fh:
            number = 0
            for (data,) in rows:
                entity = json.loads(data)
                if entity["kind"] != "page":
                    continue
                number += 1
                row = {"n": number, **row_of(entity)}
                if entity["extra"]["browser"] != self.session.name:
                    row["browser"] = entity["extra"]["browser"]  # of a run before this one
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        package.register(PAGES, "raw", "application/jsonl")

    def _next_run(self) -> str:
        return "the next run starts from the beginning"


ROBOTS = "robots.txt"


def _parse(snapshot: Snapshot) -> ParsedPage:
    return parse_html(snapshot.html, snapshot.url, snapshot.encoding, routes=True)


def _is_crash(exc: BaseException) -> bool:
    text = str(exc)
    return any(mark in text for mark in ("crashed", "has been closed", "Connection closed"))


def _failure(url: str, exc: Exception, said: str, timeout: int) -> MaruvanError:
    """The error of an address that did not answer, of the class that a request over HTTP would
    give: the crawl judges the host by it (FR-CRW-09). ``said`` is what the browser said."""
    from playwright.async_api import TimeoutError as Slow

    shown = mask_url(url)
    found = re.search(r"net::ERR_([A-Z0-9_]+)", said)
    code = found[1] if found else ""
    error: MaruvanError
    if isinstance(exc, Slow) or "TIMED_OUT" in code:
        error = ConnectionLost(f"{shown}: no answer in {timeout} s")
        error.__cause__ = TimeoutError()
    elif code == "NAME_NOT_RESOLVED":
        error = Unreachable(f"{shown}: the name does not resolve")
        error.__cause__ = socket.gaierror()
    elif code == "CONNECTION_REFUSED":
        error = Unreachable(f"{shown}: connection refused")
        error.__cause__ = ConnectionRefusedError()
    elif code.startswith("CERT_"):
        error = Unreachable(f"{shown}{certificate_hint(f'ERR_{code}')}")
    elif code in ("ADDRESS_UNREACHABLE", "INTERNET_DISCONNECTED", "SSL_PROTOCOL_ERROR"):
        error = Unreachable(f"{shown}: net::ERR_{code}")
    else:
        error = ConnectionLost(f"{shown}: {f'net::ERR_{code}' if code else first_line(exc)}")
    return error


def _from_browser(cookie: Any) -> StoredCookie | None:
    """A cookie of the browser for a request over HTTP."""
    domain = str(cookie.get("domain") or "")
    host = ascii_host(domain.removeprefix("."))
    if not host or not cookie.get("name"):
        return None
    expires = cookie.get("expires", -1)
    return StoredCookie(
        domain=host,
        subdomains=domain.startswith("."),
        path=str(cookie.get("path") or "/"),
        secure=bool(cookie.get("secure")),
        expires=int(expires) if expires and expires > 0 else None,
        name=str(cookie["name"]),
        value=str(cookie.get("value") or ""),
        http_only=bool(cookie.get("httpOnly")),
    )


def _for_browser(cookie: Cookie) -> dict[str, Any]:
    """A cookie of the capture for the browser."""
    return {
        "name": cookie.name,
        "value": cookie.value or "",
        # the standard library knows a host without a dot, such as localhost, as NAME.local
        "domain": re.sub(r"^([^.]+)\.local$", r"\1", cookie.domain),
        "path": cookie.path or "/",
        "secure": cookie.secure,
        "expires": cookie.expires if cookie.expires is not None else -1,
        "httpOnly": cookie.has_nonstandard_attr("HttpOnly"),
    }


__all__ = ["WebSiteBrowser", "WebSiteBrowserOptions"]
