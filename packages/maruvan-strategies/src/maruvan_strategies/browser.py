"""Browser for capture strategies: Playwright with an installed Chrome or Edge (FR-TOOL-08).

Playwright is an optional dependency (the ``browser`` extra). Without it, or without a
browser, browser strategies stay listed and explain what to install (FR-TOOL-07).
Behaviors are written for Maruvan, without code from Browsertrix (ADR-0005).
"""

from __future__ import annotations

import base64
import importlib.util
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

from maruvan_core.errors import MaruvanError
from maruvan_core.exitcodes import ExitCode

if TYPE_CHECKING:
    from playwright.async_api import Browser, Page, Playwright, ProxySettings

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
