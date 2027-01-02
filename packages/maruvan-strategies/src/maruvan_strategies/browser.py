"""Browser for capture strategies: Playwright with an installed Chrome or Edge (FR-TOOL-08).

Playwright is an optional dependency (the ``browser`` extra). Without it, or without a
browser, browser strategies stay listed and explain what to install (FR-TOOL-07).
Behaviors are written for Maruvan, without code from Browsertrix (ADR-0005).
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import tempfile
import time
import urllib.request
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

from maruvan_core.credentials import BrowserProfile
from maruvan_core.errors import ConflictError, MaruvanError, UsageError
from maruvan_core.events import utc_now
from maruvan_core.exitcodes import ExitCode

if TYPE_CHECKING:
    from playwright.async_api import (
        Browser,
        BrowserContext,
        Frame,
        Page,
        Playwright,
        ProxySettings,
    )

CHANNELS: dict[str, tuple[str, ...]] = {
    "auto": ("chrome", "msedge", "chromium"),
    "chrome": ("chrome",),
    "msedge": ("msedge",),
    "chromium": ("chromium",),
}
INSTALL_PLAYWRIGHT = "pip install 'maruvan[browser]' (or uv sync in a checkout)"
INSTALL_CHROMIUM = "python -m playwright install chromium"
DESKTOP = {"width": 1366, "height": 768}
MOBILE_DEVICE = "Pixel 7"
THUMBNAIL_WIDTH = 400


class BrowserMissing(MaruvanError):
    """No Playwright or no browser: the user decides what to install (FR-TOOL-03)."""

    exit_code = ExitCode.NEEDS_ACCESS


def playwright_installed() -> bool:
    return importlib.util.find_spec("playwright") is not None


def playwright_version() -> str | None:
    try:
        return version("playwright")
    except PackageNotFoundError:
        return None


def require_playwright() -> None:
    if not playwright_installed():
        raise BrowserMissing(
            f"browser strategies need Playwright: {INSTALL_PLAYWRIGHT}; "
            "it drives an installed Google Chrome or Microsoft Edge"
        )


async def launch(
    playwright: Playwright,
    choice: str,
    *,
    headless: bool,
    proxy: ProxySettings | None,
    args: list[str] | None = None,
) -> tuple[Browser, str]:
    """Start the first available browser of ``choice``: ``(browser, channel)``.

    ``auto`` prefers an installed Chrome, then Edge, then Chromium for Playwright, which
    Maruvan never downloads by itself: the user installs it (FR-TOOL-03, FR-TOOL-08).
    """
    from playwright.async_api import Error

    problems = []
    for channel in CHANNELS[choice]:
        try:
            browser = await playwright.chromium.launch(
                channel=None if channel == "chromium" else channel,
                headless=headless,
                proxy=proxy,
                args=args or [],
            )
        except Error as exc:
            problems.append(f"{channel}: {str(exc).strip().splitlines()[0]}")
            continue
        return browser, channel
    raise BrowserMissing(
        "no browser to record with ("
        + "; ".join(problems)
        + "). Install Google Chrome or Microsoft Edge, or download Chromium for Playwright "
        f"(about 150 MB): {INSTALL_CHROMIUM}"
    )


def host_resolver_args(overrides: dict[str, str] | None) -> list[str]:
    """``network.host_overrides`` for Chromium: the host name stays in URLs and TLS (FR-NET-12)."""
    if not overrides:
        return []
    rules = [
        f"MAP {host.lower()} {f'[{address}]' if ':' in address else address}"
        for host, address in sorted(overrides.items())
    ]
    return ["--host-resolver-rules=" + ", ".join(rules)]


def profile_channel(profile: BrowserProfile, choice: str) -> str:
    """The browser for a profile: the one it was created in, never another one.

    Chrome, Edge and Chromium for Playwright keep profiles in their own formats, and an
    older browser may refuse the profile of a newer one.
    """
    created_in = profile.info().get("browser")
    if not created_in or created_in not in CHANNELS:
        return choice
    if choice not in ("auto", created_in):
        raise UsageError(
            f"{profile.ref} was created in {created_in}; set the option browser: {created_in} "
            "or auto, or log in again into a new profile"
        )
    return str(created_in)


@dataclass
class OpenProfile:
    context: BrowserContext
    channel: str
    cookies: SessionCookies


@asynccontextmanager
async def open_profile(
    playwright: Playwright,
    profile: BrowserProfile,
    choice: str,
    *,
    headless: bool,
    proxy: ProxySettings | None = None,
    args: list[str] | None = None,
    **options: Any,
) -> AsyncIterator[OpenProfile]:
    """A browser with the user's persistent profile (FR-AUTH-05, ADR-0018).

    The disk cache goes to a temporary folder: every resource then passes through the
    network and is recorded, and the profile keeps only the login (cookies, storage).
    Session cookies, which a browser drops on restart, are restored from the profile and
    saved back when the context closes.
    """
    from playwright.async_api import Error

    choice = profile_channel(profile, choice)
    problems = []
    with profile.lock(), tempfile.TemporaryDirectory(prefix="maruvan-cache-") as cache:
        for channel in CHANNELS[choice]:
            try:
                context = await playwright.chromium.launch_persistent_context(
                    profile.path,
                    channel=None if channel == "chromium" else channel,
                    headless=headless,
                    proxy=proxy,
                    args=[f"--disk-cache-dir={cache}", *(args or [])],
                    **options,
                )
            except Error as exc:
                text = str(exc).strip().splitlines()[0]
                # a browser outside Maruvan holds the profile (the lock covers Maruvan)
                if "ProcessSingleton" in text or "already in use" in text:
                    raise ConflictError(
                        f"{profile.ref} is open in another browser window; close it and retry"
                    ) from None
                if "not found" not in text and "doesn't exist" not in text:
                    raise MaruvanError(f"cannot open {profile.ref} in {channel}: {text}") from None
                problems.append(f"{channel}: {text}")
                continue
            break
        else:
            raise BrowserMissing(
                f"no browser for {profile.ref} (" + "; ".join(problems) + "). Install Google "
                "Chrome or Microsoft Edge, or download Chromium for Playwright "
                f"(about 150 MB): {INSTALL_CHROMIUM}"
            )
        opened = OpenProfile(context, channel, SessionCookies(profile))
        try:
            await opened.cookies.restore(context)
            yield opened
        finally:
            await opened.cookies.snapshot(context)
            # the browser may have quit with its last window: the latest snapshot is kept
            opened.cookies.save()
            with suppress(Error):
                await context.close()


class SessionCookies:
    """Session cookies of a profile, kept across browser restarts (ADR-0018).

    A browser keeps cookies without an expiry date only until it quits, and logins often
    use them. Their latest state is kept in the profile folder (mode 0600 in a 0700
    folder), next to the browser's own cookie store.
    """

    def __init__(self, profile: BrowserProfile) -> None:
        self.profile = profile
        self.latest: list[dict[str, Any]] | None = None

    async def restore(self, context: BrowserContext) -> None:
        saved = self.profile.session_cookies()
        if saved:
            await context.add_cookies(saved)  # type: ignore[arg-type]

    async def snapshot(self, context: BrowserContext) -> None:
        """Remember the session cookies while the browser is still open."""
        from playwright.async_api import Error

        with suppress(Error):
            cookies = await context.cookies()
            self.latest = [dict(c) for c in cookies if c.get("expires", -1) == -1]

    def save(self) -> None:
        if self.latest is not None:
            self.profile.save_session_cookies(self.latest)


@dataclass
class LoginResult:
    channel: str
    closed_by_user: bool
    hosts: list[str]


async def wait_closed(
    context: BrowserContext,
    timeout: float | None,
    *,
    tick: float = 0.5,
    on_tick: Callable[[], Awaitable[None]] | None = None,
) -> bool:
    """Wait until the user closes every window of ``context`` or quits the browser.

    Returns False when ``timeout`` seconds pass first. ``on_tick`` is awaited every
    ``tick`` seconds while the browser is open.
    """
    done = asyncio.Event()

    def check(_: object = None) -> None:
        if not context.pages:
            done.set()

    def watch(page: Page) -> None:
        page.on("close", check)

    context.on("close", lambda _: done.set())
    context.on("page", watch)
    for page in context.pages:
        watch(page)
    check()
    deadline = None if not timeout else time.monotonic() + timeout
    while not done.is_set():
        if on_tick is not None:
            await on_tick()
        remaining = tick if deadline is None else min(tick, deadline - time.monotonic())
        if remaining <= 0:
            return False
        with suppress(TimeoutError):
            await asyncio.wait_for(done.wait(), remaining)
    return True


async def login(
    profile: BrowserProfile,
    url: str | None,
    choice: str = "auto",
    *,
    timeout: float | None = None,
    headless: bool = False,
) -> LoginResult:
    """Open a visible browser with ``profile`` at ``url`` until the user closes it.

    The user logs in by themselves: Maruvan does not see the password (FR-AUTH-05).
    ``headless`` is for tests: such a browser is closed by ``timeout``.
    """
    from playwright.async_api import Error, async_playwright

    require_playwright()
    hosts: list[str] = []
    async with (
        async_playwright() as playwright,
        open_profile(playwright, profile, choice, headless=headless) as opened,
    ):
        context = opened.context

        def visited(page: Page) -> None:
            page.on("framenavigated", lambda frame: _note_host(frame, hosts))

        context.on("page", visited)
        for page in context.pages:
            visited(page)
        page = context.pages[0] if context.pages else await context.new_page()
        if url:
            with suppress(Error):  # a wrong address: the user can type another one
                await page.goto(url)

        async def remember() -> None:
            await opened.cookies.snapshot(context)

        closed = await wait_closed(context, timeout, on_tick=remember)
        channel = opened.channel
    known = profile.info().get("hosts") or []
    profile.update_info(browser=channel, last_login_at=utc_now(), hosts=sorted({*known, *hosts}))
    return LoginResult(channel=channel, closed_by_user=closed, hosts=sorted(hosts))


def _note_host(frame: Frame, hosts: list[str]) -> None:
    """Hosts of pages the user opened while logging in: metadata of the profile."""
    if frame.parent_frame is not None:
        return
    parts = urlsplit(frame.url)
    if parts.scheme in ("http", "https") and parts.hostname and parts.hostname not in hosts:
        hosts.append(parts.hostname)


def proxy_settings(value: str | None) -> ProxySettings | None:
    """``network.proxy`` as Playwright settings; credentials of the URL go to fields."""
    if not value:
        return None
    parts = urlsplit(value)
    server = f"{parts.scheme or 'http'}://{parts.hostname}" + (
        f":{parts.port}" if parts.port else ""
    )
    settings: ProxySettings = {"server": server}
    if parts.username:
        settings["username"] = unquote(parts.username)
        settings["password"] = unquote(parts.password or "")
    return settings


def system_proxy() -> str | None:
    """The proxy that a browser takes from the settings of the system. It reads the variables of
    the environment on Linux only."""
    own = ("getproxies_macosx_sysconf", "getproxies_registry", "getproxies")
    read = next(getattr(urllib.request, name) for name in own if hasattr(urllib.request, name))
    found: dict[str, str] = read()
    if found.get("socks"):
        found["all"] = f"socks5://{found['socks'].rpartition('://')[2]}"
    return found.get("https") or found.get("all")


def viewport_options(playwright: Playwright, viewport: str) -> dict[str, Any]:
    """Context options of ``desktop``, ``mobile`` or ``WIDTHxHEIGHT``."""
    if viewport == "desktop":
        return {"viewport": dict(DESKTOP)}
    if viewport == "mobile":
        device = dict(playwright.devices[MOBILE_DEVICE])
        device.pop("default_browser_type", None)
        return device
    width, height = (int(part) for part in viewport.split("x"))
    return {"viewport": {"width": width, "height": height}}


async def thumbnail(page: Page, png: bytes) -> bytes | None:
    """A WebP thumbnail of a PNG, made by the browser's canvas: no imaging library needed."""
    data_url = await page.evaluate(
        THUMBNAIL_JS, {"data": base64.b64encode(png).decode("ascii"), "width": THUMBNAIL_WIDTH}
    )
    prefix = "data:image/webp;base64,"
    if not isinstance(data_url, str) or not data_url.startswith(prefix):
        return None  # the browser cannot encode WebP
    return base64.b64decode(data_url[len(prefix) :])


AUTOSCROLL_JS = """
async ({timeout}) => {
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const height = () => Math.max(
    document.body ? document.body.scrollHeight : 0, document.documentElement.scrollHeight);
  for (const el of document.querySelectorAll('img[loading="lazy"], iframe[loading="lazy"]')) {
    el.loading = "eager";
  }
  const deadline = Date.now() + timeout;
  let last = -1;
  let stable = 0;
  let steps = 0;
  while (Date.now() < deadline) {
    const total = height();
    if (window.scrollY + window.innerHeight >= total - 2) {
      stable = total === last ? stable + 1 : 0;
      last = total;
      if (stable >= 3) break;
      await sleep(500);
    } else {
      window.scrollBy(0, Math.max(100, Math.floor(window.innerHeight * 0.8)));
      steps += 1;
      await sleep(250);
    }
  }
  const timedOut = Date.now() >= deadline;
  window.scrollTo(0, 0);
  return {height: height(), steps, timedOut};
}
"""

OPEN_DETAILS_JS = """
() => {
  let count = 0;
  for (const el of document.querySelectorAll("details:not([open])")) {
    el.open = true;
    count += 1;
  }
  return count;
}
"""

EXPAND_JS = """
async ({selector, rounds}) => {
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const visible = () => [...document.querySelectorAll(selector)].filter(
    (el) => el.getClientRects().length > 0);
  let clicks = 0;
  for (let round = 0; round < rounds; round++) {
    const found = visible();
    if (!found.length) break;
    const before = document.documentElement.scrollHeight;
    for (const el of found) {
      el.click();
      clicks += 1;
      await sleep(300);
    }
    await sleep(1000);
    if (document.documentElement.scrollHeight === before && visible().length === found.length) {
      break;
    }
  }
  return clicks;
}
"""

MEDIA_JS = """
() => {
  const urls = new Set();
  for (const el of document.querySelectorAll("video, audio")) {
    el.muted = true;
    try {
      const started = el.play();
      if (started) started.catch(() => {});
    } catch (e) {}
    const sources = [el.currentSrc, el.src];
    for (const source of el.querySelectorAll("source")) sources.push(source.src);
    for (const src of sources) {
      if (src && /^https?:/i.test(src)) urls.add(src);
    }
  }
  return [...urls];
}
"""

PAUSE_MEDIA_JS = """
() => { for (const el of document.querySelectorAll("video, audio")) el.pause(); }
"""

PAGE_INFO_JS = """
() => ({
  title: document.title || null,
  text: document.body ? document.body.innerText : "",
  lang: document.documentElement.lang || null,
  height: Math.max(
    document.body ? document.body.scrollHeight : 0, document.documentElement.scrollHeight),
})
"""

DOM_SNAPSHOT_JS = """
({source, saved, base}) => {
  const root = document.documentElement.cloneNode(true);
  for (const el of root.querySelectorAll('script:not([type="application/ld+json"])')) {
    el.remove();
  }
  let head = root.querySelector("head");
  if (!head) {
    head = document.createElement("head");
    root.prepend(head);
  }
  if (!head.querySelector("base")) {
    const element = document.createElement("base");
    element.href = base;
    head.prepend(element);
  }
  for (const [name, content] of [["maruvan:source", source], ["maruvan:saved", saved]]) {
    const meta = document.createElement("meta");
    meta.name = name;
    meta.content = content;
    head.prepend(meta);
  }
  const doctype = document.doctype ? "<!DOCTYPE " + document.doctype.name + ">" : "<!DOCTYPE html>";
  return doctype + "\\n" + root.outerHTML;
}
"""

THUMBNAIL_JS = """
async ({data, width}) => {
  const img = new Image();
  img.src = "data:image/png;base64," + data;
  await img.decode();
  const scale = Math.min(1, width / img.naturalWidth);
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(img.naturalWidth * scale));
  canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
  canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/webp", 0.8);
}
"""
