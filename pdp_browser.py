"""Read TikTok Shop product pages with headless Chromium when a plain request is not enough.

Since 21 Dec 2026 a plain request from GitHub's IP gets a ~700 byte security page ("unisec"
script) instead of the product page; a real browser runs that script and gets the full page within
a second or two. The pool keeps one browser open for the whole run and also copies its cookies, so
plain requests that carry them may get through again and the browser is only used when needed.
"""
from __future__ import annotations

import asyncio
import logging

from fetch_product import ProductUnavailable, parse_product_page
from fetch_video import HEADERS

log = logging.getLogger("tiktok-watch")

SKIP_TYPES = {"image", "media", "font", "stylesheet"}


class BrowserPool:
    def __init__(self, concurrency: int = 6):
        self.gate = asyncio.Semaphore(concurrency)
        self._pw = None
        self._browser = None
        self._ctx = None
        self.cookies: dict[str, str] = {}
        self.ok = False

    async def start(self) -> bool:
        try:
            from playwright.async_api import async_playwright
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(headless=True)
            self._ctx = await self._browser.new_context(user_agent=HEADERS.get("User-Agent"), locale="en-US")

            async def route(r):
                if r.request.resource_type in SKIP_TYPES:
                    await r.abort()
                else:
                    await r.continue_()

            await self._ctx.route("**/*", route)
            self.ok = True
        except Exception as e:  # no browser: the run goes on with plain requests only
            log.warning("Browser could not start: %s", e)
            await self.close()
        return self.ok

    async def fetch(self, url: str, product_id: str, timeout_s: int = 30) -> dict:
        async with self.gate:
            page = await self._ctx.new_page()
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
                if resp is not None and resp.status in (404, 410):
                    raise ProductUnavailable(f"HTTP {resp.status}")
                html = await page.content()
                for _ in range(10):  # the security script reloads the page with the real content
                    if "sold_count" in html or "min_sku_price" in html:
                        break
                    await page.wait_for_timeout(1000)
                    html = await page.content()
                info = parse_product_page(html, product_id)
            finally:
                await page.close()
            try:
                self.cookies = {c["name"]: c["value"] for c in await self._ctx.cookies("https://shop.tiktok.com")}
            except Exception:
                pass
            return info

    async def close(self) -> None:
        for obj, meth in ((self._ctx, "close"), (self._browser, "close"), (self._pw, "stop")):
            if obj is not None:
                try:
                    await getattr(obj, meth)()
                except Exception:
                    pass
        self._ctx = self._browser = self._pw = None
