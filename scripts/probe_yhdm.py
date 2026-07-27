#!/usr/bin/env python3
"""Probe yhdm.one page structure (dev helper)."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "https://yhdm.one/vod-play/2023299161/ep112.html"

with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chrome", headless=True)
    ctx = browser.new_context()
    page = ctx.new_page()
    media_urls: list[str] = []

    def on_response(resp):
        u = resp.url
        if any(x in u.lower() for x in (".m3u8", ".mp4", ".m4s", ".ts", "video")):
            media_urls.append(u)

    page.on("response", on_response)
    page.goto(URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(8000)
    html = page.content()
    print("title:", page.title())
    print("final url:", page.url)
    eps = sorted(set(re.findall(r"/vod-play/\d+/ep\d+\.html", html)))
    print("episodes:", len(eps), eps[:3], "...", eps[-3:] if eps else [])
    iframes = page.eval_on_selector_all("iframe", "els => els.map(e => e.src)")
    print("iframes:", iframes)
    videos = page.eval_on_selector_all("video", "els => els.map(e => e.src || e.currentSrc)")
    print("videos:", videos)
    print("network media:", media_urls[:10], "count", len(media_urls))
    # player config in scripts
    for pat in [r"url\s*[:=]\s*['\"]([^'\"]+)['\"]", r"player_aaaa\s*=\s*(\{[^;]+\})"]:
        m = re.search(pat, html)
        if m:
            print("match", pat[:20], m.group(1)[:200])
    browser.close()
