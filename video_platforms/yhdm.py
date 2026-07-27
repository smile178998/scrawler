#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""樱花动漫 / yhdm.one — iframe player + m3u8 HLS streams."""

from __future__ import annotations

import re
from typing import Callable
from urllib.parse import urljoin, urlparse

from playwright.sync_api import Page

LogFn = Callable[[str], None]

# yhdm.one and common mirror domains
_YHDM_HOSTS = (
    "yhdm.one",
    "yhdm.tv",
    "yhdm.io",
    "yhdm.cc",
    "yhdm.fun",
    "yhdm.link",
    "yhdm789.com",
    "imomoe.ai",
    "imomoe.in",
    "imomoe.link",
)

_EPISODE_RE = re.compile(r"/vod-play/(\d+)/ep(\d+)\.html", re.I)
_PLAYER_PROXY_RE = re.compile(r"/_player_x_/(https?://.+)$", re.I)
_EP_LINK_RE = re.compile(r'href=["\']([^"\']*?/vod-play/\d+/ep\d+\.html)["\']', re.I)


def match_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    if not host:
        return False
    return any(h in host or host.endswith(h) for h in _YHDM_HOSTS) or "樱花" in url


def _unwrap_player_url(iframe_src: str) -> str:
    """Turn ``/_player_x_/https://cdn.../index.m3u8`` into the real stream URL."""
    src = (iframe_src or "").strip()
    if not src:
        return ""
    m = _PLAYER_PROXY_RE.search(src)
    if m:
        return m.group(1)
    if src.startswith("http") and (".m3u8" in src.lower() or ".mp4" in src.lower()):
        return src
    return ""


def _episode_sort_key(ep_url: str) -> int:
    m = _EPISODE_RE.search(ep_url)
    return int(m.group(2)) if m else 0


def _collect_episode_urls(page: Page, url: str) -> list[str]:
    """All episode play URLs on the series page."""
    base = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
    links: set[str] = set()
    try:
        hrefs = page.eval_on_selector_all(
            "a[href*='/vod-play/']",
            "els => els.map(e => e.getAttribute('href') || '')",
        )
        for href in hrefs or []:
            if not href or "/ep" not in href:
                continue
            full = urljoin(base, href)
            if _EPISODE_RE.search(full):
                links.add(full.split("?", 1)[0])
    except Exception:
        pass
    if not links:
        html = page.content()
        for href in _EP_LINK_RE.findall(html):
            full = urljoin(base, href)
            if _EPISODE_RE.search(full):
                links.add(full.split("?", 1)[0])
    return sorted(links, key=_episode_sort_key)


def _iframe_stream(page: Page, log: LogFn) -> str:
    """Read m3u8/mp4 from the player iframe ``src``."""
    try:
        src = page.eval_on_selector(
            "#playiframe iframe, iframe[src*='_player_x_'], iframe[src*='.m3u8'], iframe[src*='player']",
            "el => el ? el.src : ''",
        )
    except Exception:
        src = ""
    if not src:
        try:
            frames = page.eval_on_selector_all("iframe", "els => els.map(e => e.src || '')")
            for s in frames or []:
                if s and ("_player_x_" in s or ".m3u8" in s.lower()):
                    src = s
                    break
        except Exception:
            src = ""
    stream = _unwrap_player_url(src)
    if stream:
        log(f"[Video:yhdm] Stream from iframe: {stream[:80]}...")
    return stream


def _network_streams(page: Page) -> list[str]:
    """Fallback: URLs captured during navigation (stored on page by scraper)."""
    try:
        urls = page.evaluate("() => window.__yhdm_media_urls || []")
        return [u for u in urls if isinstance(u, str) and ".m3u8" in u.lower()]
    except Exception:
        return []


def extract(page: Page, url: str, log: LogFn) -> dict | None:
    m = _EPISODE_RE.search(url)
    series_id = m.group(1) if m else ""
    ep_num = int(m.group(2)) if m else 0

    title = page.title() or ""
    # Strip site suffix " - 樱花动漫"
    for suffix in (" - 樱花动漫", " - 櫻花動漫", " - YHDM"):
        if title.endswith(suffix):
            title = title[: -len(suffix)].strip()

    episodes = _collect_episode_urls(page, url)
    log(f"[Video:yhdm] Found {len(episodes)} episode link(s) on page.")

    stream = _iframe_stream(page, log)
    if not stream:
        nets = _network_streams(page)
        if nets:
            stream = nets[-1]
            log(f"[Video:yhdm] Stream from network capture: {stream[:80]}...")

    if not stream and not episodes:
        log("[Video:yhdm] No iframe stream or episode list — player may still be loading.")
        return None

    payload: dict = {
        "platform": "yhdm",
        "title": title or f"Episode {ep_num}",
        "description": "",
        "author": {"name": "", "face": ""},
        "cover": "",
        "video_id": series_id,
        "video_streams": [],
        "audio_streams": [],
        "comments": [],
        "stat": {},
        "tags": [],
        "embed_url": "",
        "episode": ep_num,
        "episode_urls": episodes,
        "series_id": series_id,
    }

    if stream:
        mime = "application/vnd.apple.mpegurl" if ".m3u8" in stream.lower() else "video/mp4"
        payload["video_streams"].append(
            {
                "url": stream,
                "bandwidth": 0,
                "quality": "hls" if ".m3u8" in stream.lower() else "source",
                "mime": mime,
            }
        )

    if not payload["video_streams"] and episodes:
        # Episode list only — caller can batch-fetch other episodes.
        log("[Video:yhdm] Episode list extracted; current page has no stream yet.")

    return payload


def build_episode_url(base_url: str, episode: int) -> str:
    """Build play URL for episode *episode* from any episode URL of the same series."""
    m = _EPISODE_RE.search(base_url)
    if not m:
        raise ValueError(f"Not a yhdm play URL: {base_url}")
    parsed = urlparse(base_url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    return f"{root}/vod-play/{m.group(1)}/ep{episode}.html"
