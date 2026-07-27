#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Universal post-scrape video download for all video platforms."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from media_capture import filter_media_urls, inject_captured_urls, setup_media_capture, streams_from_urls
from media_downloader import (
    DOWNLOADS_ROOT,
    _download_platform_video,
    _entry,
    _filter_display_videos,
)
from scraper_core import _goto_page, is_video_platform_url
from video_platforms import extract_platform_data
from video_platforms.registry import detect_video_platform

LogFn = Callable[[str], None]


def enrich_video_sources(raw: dict, result: dict, url: str) -> dict:
    """Merge network-captured media URLs into platform_data and videos list."""
    captured = filter_media_urls(raw.get("captured_media_urls") or [])
    if not captured:
        return result

    pdata = dict(result.get("platform_data") or {})
    if not pdata.get("platform"):
        pdata["platform"] = detect_video_platform(url) or "video"

    existing = {s.get("url") for s in pdata.get("video_streams") or [] if s.get("url")}
    streams = list(pdata.get("video_streams") or [])
    for item in streams_from_urls(captured):
        if item["url"] not in existing:
            streams.append(item)
            existing.add(item["url"])
    streams.sort(key=lambda s: s.get("bandwidth", 0), reverse=True)
    pdata["video_streams"] = streams
    result["platform_data"] = pdata

    videos = list(result.get("videos") or [])
    seen_v = set(videos)
    for u in captured:
        if u not in seen_v:
            videos.append(u)
            seen_v.add(u)
    result["videos"] = videos
    result["captured_media_urls"] = captured
    return result


def _video_count(result: dict) -> int:
    return len((result.get("downloads") or {}).get("videos") or [])


def ensure_videos_downloaded(
    result: dict,
    log: LogFn,
    *,
    url: str,
    proxy: str = "",
    use_chrome: bool = True,
    headless: str = "auto",
    use_saved_profile: bool = True,
    dns_over_https: bool = False,
    cookie: str = "",
    wait_ms: int = 8000,
) -> dict:
    """If scrape found no saved video on a video site, re-fetch with network capture."""
    if not is_video_platform_url(url):
        return result
    if _video_count(result) > 0:
        return result

    pdata = result.get("platform_data") or {}
    if pdata.get("video_streams"):
        # Streams were known but download failed (often ffmpeg) — don't re-fetch
        return result

    from episode_downloader import needs_batch_download

    if needs_batch_download(result):
        return result

    log("[Download] No video saved — re-fetching page with network capture …")

    from episode_downloader import _browser_session

    platform = detect_video_platform(url) or "video"
    headless_bool = headless != "visible"
    captured: list[str] = []

    with _browser_session(
        url=url,
        proxy=proxy,
        use_chrome=use_chrome,
        headless=headless_bool,
        use_saved_profile=use_saved_profile,
        dns_over_https=dns_over_https,
        cookie=cookie,
        log=log,
    ) as (_ctx, page):
        cap = setup_media_capture(page)
        _goto_page(page, url, log)
        page.wait_for_timeout(max(wait_ms, 8000))
        try:
            page.wait_for_load_state("networkidle", timeout=12_000)
        except Exception:
            pass
        captured = filter_media_urls(cap)
        inject_captured_urls(page, captured)

        payload = extract_platform_data(page, url, log)
        if payload:
            pdata = dict(payload)
        elif captured:
            pdata = {
                "platform": platform,
                "title": result.get("title") or page.title() or "",
                "video_streams": streams_from_urls(captured),
                "audio_streams": [],
            }
        else:
            log("[Download] Network capture found no media URLs.")
            return result

        if captured and not pdata.get("video_streams"):
            pdata["video_streams"] = streams_from_urls(captured)

        result["platform_data"] = pdata
        if pdata.get("title"):
            result["title"] = pdata["title"]
        streams = pdata.get("video_streams") or []
        result["videos"] = list(dict.fromkeys(
            [s.get("url") for s in streams if s.get("url")]
            + list(result.get("videos") or [])
        ))

    downloads = result.get("downloads") or {}
    out_dir = Path(downloads.get("dir") or DOWNLOADS_ROOT)
    vid_dir = out_dir / "videos"
    vid_dir.mkdir(parents=True, exist_ok=True)
    title = result.get("title") or "video"
    referer = url

    entries = _download_platform_video(
        pdata, vid_dir, DOWNLOADS_ROOT, title, referer, log
    )
    if not entries and pdata.get("video_streams"):
        log("[Download] Video streams found but download failed — install ffmpeg for m3u8/HLS.")

    if entries:
        existing = list(downloads.get("videos") or [])
        seen = {v.get("web_path") for v in existing if v.get("web_path")}
        for entry in entries:
            wp = entry.get("web_path")
            if wp and wp not in seen:
                existing.append(entry)
                seen.add(wp)
        downloads["videos"] = existing
        result["downloads"] = downloads
        result["videos"] = _filter_display_videos(result.get("videos") or [], existing)
        log(f"[Download] Captured and saved {len(entries)} video file(s).")

    return result
