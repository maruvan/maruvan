"""A page in a browser: what it asks for and gets, and what is done on it.

``web.page.browser`` and ``web.site.browser`` record pages in the same way. :class:`Session` is
the browser of a capture, :class:`Traffic` reads the answers that a page or a window gets, and
:func:`behave` scrolls the page, opens what is collapsed and starts its media (ADR-0005,
ADR-0017). What becomes of the answers, each strategy decides itself.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit

from maruvan_core import __version__
from maruvan_core.context import JobContext
from maruvan_core.credentials import BrowserProfile
from maruvan_core.errors import UsageError
from maruvan_core.events import Emitter, utc_now
from maruvan_core.gate import Gate
from maruvan_core.warc import COOKIE_HEADERS, mask_url

from . import browser as browsers

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, Page, Playwright, Request, Response

log = logging.getLogger(__name__)

MAX_BROWSER_BODY = 50_000_000
"""Larger bodies are not taken from the browser's memory but fetched over HTTP to disk."""
MAX_EXPAND_ROUNDS = 20
SOCKS_ERROR = re.compile(r"ERR_SOCKS_CONNECTION_[A-Z_]+")
SETTLE_TIMEOUT = 5.0
QUIET_PERIOD = 0.5
"""A quiet network: no request in flight for this long, as Playwright's networkidle."""
MEDIA_PLAY_SECONDS = 1.0
NO_BODY = frozenset({204, 301, 302, 303, 304, 307, 308})
FILES = frozenset({"script", "stylesheet", "image", "font"})
"""What a page cannot be shown without. Other requests, such as a feed, may have no end."""
WARC_NOTE = (
    "browser recording: responses as the browser received them, HTTP/2 stored as HTTP/1.1; "
    "payloads are decoded by the browser, so Content-Encoding is removed and Content-Length "
    "is the stored size; bodies the browser cannot return whole are fetched again over HTTP/1.1 "
    "with Accept-Encoding: identity"
)
PROFILE_RISK = (
    "a capture with a browser profile acts as the logged-in account of the user: a "
    "site may limit or close an account that automation uses, so log in with a separate "
    "account made for archiving (FR-AUTH-08). The terms of use of the site apply (FR-STR-12)"
)


@dataclass
class Answer:
    """A response that the browser got."""

    number: int
    """Its place among the answers of the page, by the time it came."""
    date: str
    method: str
    url: str
    request_headers: list[tuple[str, str]]
    request_body: bytes | None
    status: int
    reason: str
    headers: list[tuple[str, str]]
    """Of the response, for the body as it is stored."""
    body: bytes
    ip: str | None
    main: bool = False
    """A document of the window itself."""
    frame: bool = False
    """A document of a frame."""
    resource: str = "other"
    """What asked for it, in the words of the browser: ``script``, ``image``, ``fetch``."""
    missing: str | None = None
    """Why the browser cannot give the whole body: ``partial``, ``large``, ``cut_off``,
    ``unfinished`` or ``body_unavailable``."""


class Keeper(Protocol):
    """Takes what the browser got for a page."""

    def keep(self, answer: Answer) -> None: ...
    def skip(self, url: str, reason: str) -> None: ...
    def broken(self, url: str, error: Exception) -> None:
        """An answer that could not be kept: the others are kept."""


class Traffic:
    """The requests of a page, or of all pages of a window, and their answers."""

    def __init__(self, keeper: Keeper, session: Session) -> None:
        self.keeper = keeper
        self.session = session
        self.pending: dict[asyncio.Task[None], Response] = {}
        """Answers being read."""
        self.inflight: set[Request] = set()
        self.unanswered: set[Request] = set()
        """Requests in flight for which the browser has shown no answer."""
        self._count = 0

    def listen(self, target: BrowserContext | Page) -> None:
        events: dict[Any, Any] = {
            "request": self._on_request,
            "requestfinished": self._on_finished,
            "requestfailed": self._on_failed,
            "response": self._on_response,
        }
        for name, handler in events.items():
            target.on(name, handler)

    def _on_request(self, request: Request) -> None:
        self.inflight.add(request)
        self.unanswered.add(request)

    def _on_finished(self, request: Request) -> None:
        self.inflight.discard(request)
        self.unanswered.discard(request)

    def _on_failed(self, request: Request) -> None:
        self.inflight.discard(request)
        if request not in self.unanswered:
            return  # its answer is being read, and its keeper hears what became of it
        self.unanswered.discard(request)
        if request.url.startswith(("http://", "https://")):
            reason = self.session.explain(request.url, request.failure or "unknown")
            self.keeper.skip(request.url, f"failed:{reason}")

    def _on_response(self, response: Response) -> None:
        self.unanswered.discard(response.request)
        if not response.url.startswith(("http://", "https://")):
            return  # data:, blob: and the like are not network exchanges
        self._count += 1
        date = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        task = asyncio.ensure_future(self._read(response, self._count, date))
        self.pending[task] = response
        task.add_done_callback(lambda done: self.pending.pop(done, None))

    async def _read(self, response: Response, number: int, date: str) -> None:
        from playwright.async_api import Error

        url = response.url
        try:
            self.keeper.keep(await self._answer(response, number, date))
        except Error as exc:  # the page or the browser went away
            self._lose(response)
            log.debug("response of %s lost: %s", url, exc)
        except Exception as exc:  # one response must not break the capture
            self.keeper.broken(url, exc)

    async def _answer(self, response: Response, number: int, date: str) -> Answer:
        from playwright.async_api import Error

        url, request, status = response.url, response.request, response.status
        method = request.method
        main, frame = _document_of(response)
        headers = clean(await response.headers_array())
        length = header(headers, "content-length")
        body, missing = b"", None
        if method == "GET" and status == 206:
            missing = "partial"  # a range of a video: the whole file is fetched after the page
        elif method == "GET" and (
            is_stream(headers)
            or (length is not None and length.isdigit() and int(length) > MAX_BROWSER_BODY)
        ):
            missing = "large"  # it does not fit in memory
        elif status not in NO_BODY and method != "HEAD":
            try:
                body = await response.body()
            except Error as exc:
                missing = "body_unavailable"
                log.debug("no body for %s: %s", url, exc)
            else:
                if is_cut_off(request, headers, len(body)):
                    body, missing = b"", "cut_off"
        if missing is not None and not (main or frame):
            return missed(request, missing)  # nothing of it is kept, so nothing more is asked
        request_headers = clean(await request.headers_array())
        if header(request_headers, "host") is None:
            request_headers.insert(0, ("Host", urlsplit(url).netloc))
        return Answer(
            number,
            date,
            method,
            url,
            request_headers,
            request.post_data_buffer,
            status,
            response.status_text or phrase(status),
            stored_headers(headers, len(body)),
            body,
            await self.session.address_of(response),
            main,
            frame,
            request.resource_type,
            missing,
        )

    async def quiet(self, timeout: float) -> bool:
        """Wait for a quiet network, at most ``timeout`` seconds: feeds and trackers may
        never stop. Playwright's ``networkidle`` fires once per page, so requests in flight
        are counted here, also after scrolling and clicks."""
        deadline = time.monotonic() + timeout
        idle_since: float | None = None
        while time.monotonic() < deadline:
            now = time.monotonic()
            if self.inflight:
                idle_since = None
            elif idle_since is None:
                idle_since = now
            elif now - idle_since >= QUIET_PERIOD:
                return True
            await asyncio.sleep(0.1)
        return False

    async def drain(self, timeout: float) -> int:
        """Wait for answers being read; those still loading are given up. How many."""
        deadline = time.monotonic() + timeout
        while self.pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.wait(set(self.pending), timeout=remaining)
        left = dict(self.pending)
        for task, response in left.items():
            task.cancel()
            self._lose(response)
        if left:
            await asyncio.gather(*left, return_exceptions=True)
        return len(left)

    def _lose(self, response: Response) -> None:
        """An answer that did not come to its end. Without a file of its own the page is not
        whole, so the keeper gets to know it as any other that the browser cannot give."""
        if _is_file(response.request):
            self.keeper.keep(missed(response.request, "unfinished"))
        else:
            self.keeper.skip(response.url, "unfinished")

    def give_up(self) -> None:
        """The page is closed. The browser says nothing of the files that it still waited for,
        nor that a script has begun to come."""
        for request in self.unanswered:
            if _is_file(request):
                self.keeper.keep(missed(request, "unfinished"))
        self.unanswered.clear()


def missed(request: Request, missing: str) -> Answer:
    """An answer that the browser did not give whole. Nothing of it is kept."""
    return Answer(
        number=0,
        date="",
        method=request.method,
        url=request.url,
        request_headers=[],
        request_body=None,
        status=0,
        reason="",
        headers=[],
        body=b"",
        ip=None,
        resource=request.resource_type,
        missing=missing,
    )


def is_cut_off(request: Request, headers: list[tuple[str, str]], size: int) -> bool:
    """Whether the connection ended before the body did. The browser gives what came until then
    as if it were all, and says only of the request that it failed.

    The length alone tells it of images and fonts: the browser gives other files as text, where
    a byte order mark is gone and the encoding is another one."""
    if request.failure:
        return True
    length = header(headers, "content-length")
    return (
        request.resource_type in ("image", "font")
        and header(headers, "content-encoding") is None
        and length is not None
        and length.isdigit()
        and size < int(length)
    )


def _is_file(request: Request) -> bool:
    return (
        request.method == "GET"
        and request.resource_type in FILES
        and request.url.startswith(("http://", "https://"))
    )


# --- behaviors ----------------------------------------------------------------------------


class Behaviors(Protocol):
    """The options of a strategy that say what is done on a page."""

    autoscroll: bool
    scroll_timeout: int
    expand_selectors: list[str]
    play_media: bool


async def behave(
    page: Page,
    options: Behaviors,
    traffic: Traffic,
    notes: list[str],
    *,
    shown: str,
    events: Emitter,
) -> list[str]:
    """Scroll, open what is collapsed, press "show more" and start media (ADR-0005).

    ``notes`` gets what did not come to its end. Returns the addresses of the media, whose
    files the browser loads in parts.
    """
    from playwright.async_api import Error

    if options.autoscroll:
        scroll = {"timeout": options.scroll_timeout * 1000}
        try:
            outcome = await asyncio.wait_for(
                page.evaluate(browsers.AUTOSCROLL_JS, scroll), options.scroll_timeout + 30
            )
        except TimeoutError:
            outcome = {"timedOut": True}
        if outcome.get("timedOut"):
            notes.append("scroll_timeout")
        await traffic.quiet(SETTLE_TIMEOUT)
    await page.evaluate(browsers.OPEN_DETAILS_JS)
    for selector in options.expand_selectors:
        try:
            clicks = await page.evaluate(
                browsers.EXPAND_JS, {"selector": selector, "rounds": MAX_EXPAND_ROUNDS}
            )
        except Error as exc:
            events.warning(f"{shown}: expanding {selector!r} stopped: {first_line(exc)}")
            continue
        if clicks:
            events.emit("log", level="debug", message=f"{selector}: {clicks} clicks on {shown}")
            await traffic.quiet(SETTLE_TIMEOUT)
    if not options.play_media:
        return []
    media = await page.evaluate(browsers.MEDIA_JS)
    if media:
        await asyncio.sleep(MEDIA_PLAY_SECONDS)
        await page.evaluate(browsers.PAUSE_MEDIA_JS)
    return [str(url) for url in media]


# --- the browser of a capture ---------------------------------------------------------------


class Session:
    """The browser of a capture, with a new window or with the profile of the user."""

    def __init__(
        self, ctx: JobContext, *, choice: str, viewport: str, headful: bool, profile: str | None
    ) -> None:
        self.ctx = ctx
        self.network: dict[str, Any] = dict(ctx.network or {})
        self.proxy: str | None = self.network.get("proxy") or None
        self.gate = Gate(self.network, open_socks=True)
        """The way to the network under the bandwidth limit (FR-NET-07). It is open while the
        browser runs."""
        self.viewport = viewport
        self.headful = headful
        self.profile: BrowserProfile | None = None
        """The user's browser profile with a login (FR-AUTH-05), only if listed in credentials."""
        self.choice = choice
        if profile is not None:
            self.profile = ctx.credentials.browser_profile(profile)
            self.choice = browsers.profile_channel(self.profile, choice)
        self.channel = ""
        self.name = ""
        """The browser with its version."""
        self.user_agent = ""
        self._options: dict[str, Any] = {}

    async def launch(self, playwright: Playwright) -> Browser:
        """Start the browser and learn what it calls itself."""
        browser, self.channel = await browsers.launch(
            playwright,
            self.choice,
            headless=not self.headful,
            proxy=browsers.proxy_settings(await self._way()),
            args=browsers.host_resolver_args(self.network.get("host_overrides")),
        )
        try:
            viewport = browsers.viewport_options(playwright, self.viewport)
            agent = await _user_agent(browser, viewport)
        except BaseException:
            await browser.close()
            raise
        viewport.pop("user_agent", None)
        self.user_agent = self.network.get("user_agent") or f"{agent} Maruvan/{__version__}"
        self.name = f"{self.channel} {browser.version}"
        self._options = {
            **viewport,
            "user_agent": self.user_agent,
            "extra_http_headers": {
                str(k): str(v) for k, v in (self.network.get("headers") or {}).items()
            },
            "ignore_https_errors": self.network.get("tls_verify", True) is False,
            "service_workers": "block",  # a service worker would answer from its own cache
            "accept_downloads": False,
        }
        return browser

    async def _way(self) -> str | None:
        """The proxy of the browser: that of the project, or the gate that leads there."""
        if not self.gate.limited:
            return self.proxy
        return await self.gate.way(self._behind(), scheme="socks5")

    def _behind(self) -> str | None:
        """The proxy behind the gate. A browser that has none uses that of the system."""
        if self.proxy or self.network.get("host_overrides"):
            return self.proxy
        return browsers.system_proxy()

    async def address_of(self, response: Response) -> str | None:
        """The address of the server that answered; behind a proxy it is not known."""
        if self.gate.limited:
            return self.gate.address_of(response.url) if self._behind() is None else None
        found = await response.server_addr() if self.proxy is None else None
        return found["ipAddress"] if found else None

    def explain(self, url: str, text: str) -> str:
        """An error of the browser with its true reason: behind the gate the browser knows only
        that the gate did not reach the host."""
        reason = self.gate.failure_of(url)
        return SOCKS_ERROR.sub(f"ERR_{reason}", text) if reason else text

    def warc_info(self, robots_policy: str) -> dict[str, str]:
        return {
            "maruvan-http": WARC_NOTE,
            "maruvan-browser": self.name,
            "http-header-user-agent": self.user_agent,
            "maruvan-robots-policy": robots_policy,
        }

    def software(self) -> list[dict[str, str]]:
        return [
            {"name": "playwright", "version": browsers.playwright_version() or "unknown"},
            {"name": self.channel, "version": self.name.split(" ", 1)[1]},
        ]

    def environment(self) -> dict[str, Any]:
        return {
            "user_agent": self.user_agent,
            "browser": self.name,
            "viewport": self.viewport,
            **({"browser_profile": self.profile.ref} if self.profile else {}),
        }

    def warn(self) -> None:
        """Say, before the browser opens, what a login risks (FR-STR-12) and what the browser
        does not do as the project asks."""
        if self.profile is not None:
            self.ctx.events.warning(PROFILE_RISK)
        if self.network.get("ca_bundle"):
            self.ctx.events.warning(
                "network.ca_bundle does not apply to the browser: it uses the system "
                "certificate store"
            )

    async def window(
        self, playwright: Playwright, browser: Browser, stack: AsyncExitStack
    ) -> BrowserContext:
        """The window whose pages are recorded; ``stack`` closes it."""
        if self.profile is not None:
            return await self._with_profile(playwright, self.profile, stack)
        context = await browser.new_context(**self._options)
        stack.push_async_callback(context.close)
        return context

    async def _with_profile(
        self, playwright: Playwright, profile: BrowserProfile, stack: AsyncExitStack
    ) -> BrowserContext:
        """The user's profile in the browser of the capture (FR-AUTH-05, ADR-0018)."""
        if not self.ctx.masked_headers >= COOKIE_HEADERS:
            # the runner masks cookies of a capture with credentials (ADR-0016); a profile
            # holds the user's session, which must never reach WARC (FR-AUTH-04)
            raise UsageError(
                f"{profile.ref} needs Cookie and Set-Cookie masked in WARC; "
                f"list it in the project's credentials"
            )
        opened = await stack.enter_async_context(
            browsers.open_profile(
                playwright,
                profile,
                self.channel,
                headless=not self.headful,
                proxy=browsers.proxy_settings(await self._way()),
                args=browsers.host_resolver_args(self.network.get("host_overrides")),
                **self._options,
            )
        )
        context = opened.context
        # the first blank window stays open: closing the last window of a visible browser
        # may quit it; pages the browser restored from an earlier session are closed
        for page in context.pages[1:]:
            await page.close()
        profile.update_info(last_used_at=utc_now())
        self.ctx.events.emit(
            "log",
            level="info",
            message=f"browser profile {profile.ref}: cookies are masked in WARC",
        )
        return context


async def _user_agent(browser: Browser, viewport: dict[str, Any]) -> str:
    if viewport.get("user_agent"):
        return str(viewport["user_agent"])
    probe = await browser.new_context()
    try:
        page = await probe.new_page()
        return str(await page.evaluate("navigator.userAgent"))
    finally:
        await probe.close()


# --- answers --------------------------------------------------------------------------------


def _document_of(response: Response) -> tuple[bool, bool]:
    """Whether the answer is a document of the window, or of a frame in it."""
    request = response.request
    try:
        if not request.is_navigation_request():
            return False, False
        inside = request.frame.parent_frame is not None
    except Exception:  # requests of workers have no frame
        return False, False
    return not inside, inside


def clean(headers: list[Any]) -> list[tuple[str, str]]:
    """Header list of Playwright without HTTP/2 pseudo-headers such as ``:authority``."""
    return [
        (str(item["name"]), str(item["value"]))
        for item in headers
        if not str(item["name"]).startswith(":")
    ]


def header(headers: list[tuple[str, str]], name: str) -> str | None:
    lower = name.lower()
    for key, value in headers:
        if key.lower() == lower:
            return value
    return None


def mime_of(headers: list[tuple[str, str]]) -> str:
    value = header(headers, "content-type") or ""
    return value.split(";", 1)[0].strip().lower()


def stored_headers(headers: list[tuple[str, str]], size: int) -> list[tuple[str, str]]:
    """Headers that describe the stored payload: the browser hands bodies back decoded."""
    result = []
    for name, value in headers:
        lower = name.lower()
        if lower == "content-encoding" and value.strip().lower() not in ("", "identity"):
            continue
        if lower == "content-length":
            value = str(size)
        result.append((name, value))
    return result


def is_stream(headers: list[tuple[str, str]]) -> bool:
    if header(headers, "content-length") is not None:
        return False
    if any(name.lower().startswith("icy-") for name, _ in headers):
        return True
    return mime_of(headers).startswith(("audio/", "video/"))


def blocked(status: int, headers: dict[str, str]) -> str | None:
    """Why the answer is a refusal of this client instead of the page (FR-JOB-15)."""
    if headers.get("cf-mitigated", "").lower() == "challenge":
        return (
            f"the site shows a bot check (HTTP {status}); "
            "Maruvan does not bypass protections (FR-AGT-07)"
        )
    if status == 429:
        return "the site limits requests (HTTP 429)"
    if status == 451:
        return "closed for legal reasons, often only in some countries (HTTP 451)"
    if status == 403:
        return "the site refuses it: it may block this network, or want a login (HTTP 403)"
    return None


def phrase(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return ""


def first_line(exc: BaseException) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else type(exc).__name__


def shown_address(url: str | None) -> str | None:
    return mask_url(url) if url else None


__all__ = [
    "MAX_BROWSER_BODY",
    "PROFILE_RISK",
    "SETTLE_TIMEOUT",
    "WARC_NOTE",
    "Answer",
    "Behaviors",
    "Keeper",
    "Session",
    "Traffic",
    "behave",
    "blocked",
    "clean",
    "first_line",
    "header",
    "mime_of",
    "phrase",
    "shown_address",
]
