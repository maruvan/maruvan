"""Is there a browser for the tests that need a real one? They skip themselves without it."""

from __future__ import annotations

import asyncio
from functools import cache
from typing import Any

from maruvan_strategies import browser as browsers


@cache
def browser_available() -> bool:
    from playwright.async_api import async_playwright

    async def probe() -> bool:
        async with async_playwright() as playwright:
            try:
                browser, _ = await browsers.launch(playwright, "auto", headless=True, proxy=None)
            except browsers.BrowserMissing:
                return False
            await browser.close()
            return True

    return asyncio.run(probe())


def open_browser(playwright: Any) -> Any:
    """The Chromium of Playwright, or an installed Chrome or Edge. For the sync API."""
    from playwright.sync_api import Error

    for channel in (None, "chrome", "msedge"):
        try:
            return playwright.chromium.launch(channel=channel)
        except Error:
            continue
    raise AssertionError("no browser: the test needs `needs_browser`")
