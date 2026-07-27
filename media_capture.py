#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Network media URL capture and filtering for universal video download."""

from __future__ import annotations

import re
from typing import Callable
from urllib.parse import urlparse

from playwright.sync_api import Page, Response

# Junk / segment URLs we should not download directly
_SEGMENT_RE = re.compile(
    r"(?:^|/)(?:seg(?:ment)?[-_]?\d+|chunk\d+|index\d+)\.(?:ts|m4s)(?:\?|$)",
    re.I,
)
_INIT_SEGMENT_RE = re.compile(r"init[-_]?\d*\.(?:mp4|m4s)", re.I)

_MEDIA_EXT_HINTS = (
    ".m3u8",
    ".mp4",
    ".webm",
    ".m4v",
    ".mov",
    ".mpd",
    ".m4s",
    ".flv",
    ".ts",
)

_MEDIA_HOST_HINTS = (
    "googlevideo.com",
    "videoplayback",
    "bilivideo",
    "hdslb.com",
    "akamaized.net",
    "cloudfront.net",
    "lzcdn",
    "m3u8",
    "tiktokcdn",
    "douyinvod",
    "twimg.com/amplify_video",
)


def is_media_candidate(url: str, content_type: str = "") -> bool:
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return False
    lower = u.lower()
    if lower.startswith("blob:") or "javascript:" in lower:
        return False
    if any(ext in lower for ext in _MEDIA_EXT_HINTS):
        return True
    if any(h in lower for h in _MEDIA_HOST_HINTS):
        return True
    ct = (content_type or "").lower()
    if ct.startswith("video/") or "mpegurl" in ct or "dash+xml" in ct:
        return True
    if "mime=video" in lower or "type=video" in lower:
        return True
    return False


def is_segment_url(url: str) -> bool:
    u = (url or "").lower()
    if _SEGMENT_RE.search(u):
        return True
    if u.endswith(".ts") and ".m3u8" not in u:
        return True
    if ".m4s" in u and not _INIT_SEGMENT_RE.search(u):
        return True
    return False


def score_media_url(url: str) -> int:
    u = (url or "").lower()
    score = 0
    if ".m3u8" in u:
        score += 90
        if "index.m3u8" in u or "master" in u or "playlist" in u:
            score += 40
    if ".mp4" in u or ".webm" in u or ".m4v" in u:
        score += 85
    if "googlevideo.com" in u and "videoplayback" in u:
        score += 95
    if "bilivideo" in u or "hdslb.com" in u:
        score += 80
    if "mime=video" in u or "type=video" in u:
        score += 50
    if is_segment_url(url):
        score -= 80
    if any(x in u for x in ("/ad/", "doubleclick", "analytics", "tracking", "pixel")):
        score -= 100
    # Prefer longer CDN URLs (usually main stream)
    score += min(len(u) // 40, 15)
    return score


def filter_media_urls(urls: list[str]) -> list[str]:
    """Deduplicate and rank media URLs; drop obvious segments/ads."""
    ranked: dict[str, int] = {}
    for raw in urls:
        u = raw.strip()
        if not is_media_candidate(u):
            continue
        if is_segment_url(u) and ".m3u8" not in u:
            continue
        ranked[u] = max(ranked.get(u, 0), score_media_url(u))

    if not ranked:
        return []

    # If we have master m3u8 / mp4, drop low-score segments
    best = max(ranked.values())
    threshold = max(30, best - 50)
    filtered = [u for u, s in ranked.items() if s >= threshold]
    filtered.sort(key=lambda u: ranked[u], reverse=True)
    return filtered


def setup_media_capture(page: Page) -> list[str]:
    """Attach a response listener; returns a mutable list that fills during navigation."""
    captured: list[str] = []

    def on_response(resp: Response) -> None:
        try:
            url = resp.url
            ct = resp.headers.get("content-type", "")
            if is_media_candidate(url, ct):
                captured.append(url)
        except Exception:
            pass

    page.on("response", on_response)
    return captured


def inject_captured_urls(page: Page, urls: list[str]) -> None:
    filtered = filter_media_urls(urls)
    try:
        page.evaluate(
            "(urls) => { window.__captured_media_urls = urls; }",
            filtered,
        )
    except Exception:
        pass


def streams_from_urls(urls: list[str]) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for u in filter_media_urls(urls):
        if u in seen:
            continue
        seen.add(u)
        mime = ""
        lower = u.lower()
        if ".m3u8" in lower:
            mime = "application/vnd.apple.mpegurl"
        elif ".mpd" in lower:
            mime = "application/dash+xml"
        out.append(
            {
                "url": u,
                "bandwidth": score_media_url(u),
                "quality": "network",
                "mime": mime,
            }
        )
    out.sort(key=lambda s: s.get("bandwidth", 0), reverse=True)
    return out
