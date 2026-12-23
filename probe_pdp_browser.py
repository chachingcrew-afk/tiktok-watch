"""One-off probe (Dec 2026): since Dec 21 almost every product page read fails.
For a few product pages, try (1) a plain request from GitHub's IP and (2) headless Chromium,
and store what came back in tiktok_watch.runs (job = 'probe_pdp_browser'). Never stores credentials.
"""
from __future__ import annotations

import asyncio
import json
import re

import requests

import db
from fetch_product import parse_product_page
from fetch_video import HEADERS


def summarize(html: str, pid: str) -> dict:
    out = {"bytes": len(html),
           "title": ((re.search(r"<title>(.*?)</title>", html, re.S) or [None, ""])[1] or "")[:150],
           "markers": {k: html.count(k) for k in ("sold_count", "min_sku_price", "unisec", "captcha", "verify", "login")},
           "scripts": re.findall(r'<script[^>]+src="([^"?]+)', html)[:6],
           "head": html[:500]}
    try:
        out["parsed"] = parse_product_page(html, pid)
    except Exception as e:
        out["parse_error"] = type(e).__name__ + ": " + str(e)[:200]
    return out


def plain(url: str, pid: str) -> dict:
    try:
        r = requests.get(url, headers=HEADERS, timeout=30, allow_redirects=True)
    except Exception as e:
        return {"error": type(e).__name__ + ": " + str(e)[:200]}
    return {"status": r.status_code, "final_url": r.url[:200], **summarize(r.text, pid)}


async def browser(rows) -> dict:
    from playwright.async_api import async_playwright
    res = {}
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        ctx = await b.new_context(user_agent=HEADERS.get("User-Agent"), locale="en-US")
        for pid, url in rows:
            page = await ctx.new_page()
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                for _ in range(10):
                    await page.wait_for_timeout(1500)
                    html = await page.content()
                    if "sold_count" in html or "min_sku_price" in html:
                        break
                res[pid] = {"status": resp.status if resp else None, "final_url": page.url[:200], "waited_s": (_ + 1) * 1.5,
                            **summarize(await page.content(), pid)}
            except Exception as e:
                res[pid] = {"error": type(e).__name__ + ": " + str(e)[:200]}
            await page.close()
        await b.close()
    return res


def main() -> None:
    conn = db.connect()
    with conn.cursor() as cur:
        cur.execute("(select product_id, url from tiktok_watch.shop_products where product_id = '1732713297600549795')"
                    " union all (select product_id, url from tiktok_watch.shop_products where url is not null and niche is not null"
                    " and product_id <> '1732713297600549795' order by page_checked_at desc nulls last limit 2)")
        rows = cur.fetchall()
    results = {pid: {"url": url, "plain": plain(url, pid)} for pid, url in rows}
    for pid, r in asyncio.run(browser(rows)).items():
        results[pid]["browser"] = r
    run_id = db.start_run(conn, "probe_pdp_browser")
    db.finish_run(conn, run_id, True, results)
    conn.close()
    print(json.dumps({k: {m: {kk: v[m].get(kk) for kk in ("status", "bytes", "parse_error", "parsed", "error")}
                          for m in ("plain", "browser")} for k, v in results.items()}, indent=1, default=str))


if __name__ == "__main__":
    main()
