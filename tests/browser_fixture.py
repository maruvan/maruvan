"""Is there a browser for the tests that need a real one? They skip themselves without it."""

from __future__ import annotations

import asyncio
from functools import cache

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
