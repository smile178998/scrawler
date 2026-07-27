#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Batch episode / multi-part download for all video platforms."""

from __future__ import annotations

import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from playwright.sync_api import BrowserContext, Page, sync_playwright

from media_capture import filter_media_urls, setup_media_capture
from media_downloader import (
    DOWNLOADS_ROOT,
    _download_m3u8,
    _download_platform_video,
    _entry,
    _headers_for,
)
from scraper_core import BROWSER_ARGS, PROFILE_DIR, _goto_page, _parse_proxy
from video_platforms.bilibili import extract as bilibili_extract
from video_platforms.yhdm import (
    _collect_episode_urls,
    _episode_sort_key,
    _iframe_stream,
)

LogFn = Callable[[str], None]
_YHDM_EP_RE = re.compile(r"/ep(\d+)\.html", re.I)


from media_downloader import ffmpeg_available


def _yhdm_ep_num(url: str) -> int:
    m = _YHDM_EP_RE.search(url)
    return int(m.group(1)) if m else 0


def needs_batch_download(result: dict) -> bool:
    platform = result.get("platform") or ""
    pdata = result.get("platform_data") or {}
    if platform == "yhdm":
        return len(pdata.get("episode_urls") or []) > 1
    if platform == "bilibili":
        return len(pdata.get("pages") or []) > 1
    return False


def batch_task_count(result: dict) -> int:
    platform = result.get("platform") or ""
    pdata = result.get("platform_data") or {}
    if platform == "yhdm":
        return len(pdata.get("episode_urls") or [])
    if platform == "bilibili":
        return len(pdata.get("pages") or [])
    return 0


@contextmanager
def _browser_session(
    *,
    url: str,
    proxy: str = "",
    use_chrome: bool = True,
    headless: bool = True,
    use_saved_profile: bool = True,
    dns_over_https: bool = False,
    cookie: str = "",
    log: LogFn,
) -> Iterator[tuple[BrowserContext, Page]]:
    from doh import apply_chromium_doh
    from scraper_core import _parse_cookies

    args = apply_chromium_doh(list(BROWSER_ARGS), dns_over_https)
    launch_kwargs: dict = {
        "headless": headless,
        "args": args,
        "locale": "zh-CN",
        "ignore_https_errors": True,
    }
    parsed_proxy = _parse_proxy(proxy.strip())
    if parsed_proxy:
        launch_kwargs["proxy"] = parsed_proxy
        log(f"[Batch] Using proxy: {parsed_proxy['server']}")
    if use_chrome:
        launch_kwargs["channel"] = "chrome"

    ctx: BrowserContext | None = None
    with sync_playwright() as pw:
        try:
            if use_saved_profile:
                PROFILE_DIR.mkdir(parents=True, exist_ok=True)
                ctx = pw.chromium.launch_persistent_context(
                    str(PROFILE_DIR), **launch_kwargs
                )
                log("[Batch] Using saved Chrome profile.")
            else:
                browser = pw.chromium.launch(
                    headless=headless,
                    args=args,
                    channel="chrome" if use_chrome else None,
                )
                ctx = browser.new_context(locale="zh-CN")
        except Exception as exc:
            log(f"[Batch] Profile launch failed ({exc}) — temporary browser.")
            browser = pw.chromium.launch(
                headless=headless,
                args=args,
                channel="chrome" if use_chrome else None,
            )
            ctx = browser.new_context(locale="zh-CN")

        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.set_default_timeout(60_000)
        if cookie.strip():
            cookies = _parse_cookies(cookie, url)
            if cookies:
                ctx.add_cookies(cookies)
        try:
            yield ctx, page
        finally:
            ctx.close()


def _bilibili_part_url(base_url: str, part: int) -> str:
    parsed = urlparse(base_url)
    qs = parse_qs(parsed.query)
    qs["p"] = [str(part)]
    new_query = urlencode(qs, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


def _download_yhdm_batch(
    result: dict,
    vid_dir: Path,
    root: Path,
    log: LogFn,
    *,
    proxy: str = "",
    use_chrome: bool = True,
    headless: bool = True,
    use_saved_profile: bool = True,
    dns_over_https: bool = False,
    cookie: str = "",
    wait_ms: int = 6000,
    skip_existing: bool = True,
    from_ep: int = 0,
    to_ep: int = 0,
) -> list[dict]:
    if not ffmpeg_available():
        log("[Batch:yhdm] ffmpeg required for m3u8 — install ffmpeg and retry.")
        return []

    url = result.get("url") or ""
    pdata = result.get("platform_data") or {}
    title = result.get("title") or "yhdm"
    referer = url
    episodes = list(pdata.get("episode_urls") or [])
    if not episodes:
        return []

    episodes = sorted(episodes, key=_episode_sort_key)
    if from_ep > 0:
        episodes = [u for u in episodes if _yhdm_ep_num(u) >= from_ep]
    if to_ep > 0:
        episodes = [u for u in episodes if _yhdm_ep_num(u) <= to_ep]

    log(f"[Batch:yhdm] Auto-downloading {len(episodes)} episode(s) …")
    saved: list[dict] = []
    failed = 0

    with _browser_session(
        url=url,
        proxy=proxy,
        use_chrome=use_chrome,
        headless=headless,
        use_saved_profile=use_saved_profile,
        dns_over_https=dns_over_https,
        cookie=cookie,
        log=log,
    ) as (_ctx, page):
        cap = setup_media_capture(page)
        for i, ep_url in enumerate(episodes, 1):
            ep = _yhdm_ep_num(ep_url)
            out_file = vid_dir / f"ep{ep:03d}.mp4"
            if skip_existing and out_file.is_file() and out_file.stat().st_size > 1024:
                log(f"[Batch:yhdm] [{i}/{len(episodes)}] EP{ep} — skipped (exists)")
                saved.append(
                    _entry(root, out_file, ep_url, episode=ep, platform="yhdm", skipped=True)
                )
                continue

            log(f"[Batch:yhdm] [{i}/{len(episodes)}] EP{ep} — resolving stream …")
            try:
                cap.clear()
                _goto_page(page, ep_url, log)
                page.wait_for_timeout(wait_ms)
                try:
                    page.wait_for_selector(
                        "iframe[src*='_player_x_'], iframe[src*='.m3u8']",
                        timeout=15_000,
                    )
                except Exception:
                    pass
                stream = _iframe_stream(page, log)
                if not stream:
                    nets = filter_media_urls(cap)
                    if nets:
                        stream = nets[0]
                        log(f"[Batch:yhdm] Stream from network: {stream[:80]}...")
                if not stream:
                    raise RuntimeError("m3u8 stream not found")
                log(f"[Batch:yhdm] [{i}/{len(episodes)}] EP{ep} — downloading …")
                dest = _download_m3u8(
                    stream,
                    out_file,
                    _headers_for(stream, ep_url),
                    log,
                    timeout=1200,
                )
                if not dest:
                    raise RuntimeError("ffmpeg download failed")
                saved.append(
                    _entry(root, dest, stream, episode=ep, platform="yhdm", type="hls_mp4")
                )
                log(f"[Batch:yhdm] [{i}/{len(episodes)}] EP{ep} — done")
            except Exception as exc:
                failed += 1
                log(f"[Batch:yhdm] [{i}/{len(episodes)}] EP{ep} — failed: {exc}")
            time.sleep(0.8)

    ok = len(saved)
    log(f"[Batch:yhdm] Finished — {ok} saved, {failed} failed → {vid_dir}")
    return saved


def _download_bilibili_batch(
    result: dict,
    vid_dir: Path,
    root: Path,
    log: LogFn,
    *,
    proxy: str = "",
    use_chrome: bool = True,
    headless: bool = True,
    use_saved_profile: bool = True,
    dns_over_https: bool = False,
    cookie: str = "",
    wait_ms: int = 8000,
    skip_existing: bool = True,
) -> list[dict]:
    url = result.get("url") or ""
    pdata = result.get("platform_data") or {}
    pages = pdata.get("pages") or []
    title = result.get("title") or "bilibili"
    if len(pages) <= 1:
        return []

    log(f"[Batch:bilibili] Auto-downloading {len(pages)} part(s) …")
    saved: list[dict] = []
    failed = 0

    with _browser_session(
        url=url,
        proxy=proxy,
        use_chrome=use_chrome,
        headless=headless,
        use_saved_profile=use_saved_profile,
        dns_over_https=dns_over_https,
        cookie=cookie,
        log=log,
    ) as (_ctx, page):
        for i, pg in enumerate(pages, 1):
            part = int(pg.get("page") or i)
            part_title = pg.get("part") or f"P{part}"
            safe_part = re.sub(r'[<>:"/\\|?*]', "_", str(part_title))[:40]
            out_file = vid_dir / f"part{part:02d}_{safe_part}.mp4"
            if skip_existing and out_file.is_file() and out_file.stat().st_size > 1024:
                log(f"[Batch:bilibili] [{i}/{len(pages)}] P{part} — skipped (exists)")
                saved.append(
                    _entry(root, out_file, url, part=part, platform="bilibili", skipped=True)
                )
                continue

            part_url = _bilibili_part_url(url, part)
            log(f"[Batch:bilibili] [{i}/{len(pages)}] P{part} — {part_title}")
            try:
                _goto_page(page, part_url, log)
                page.wait_for_timeout(wait_ms)
                payload = bilibili_extract(page, part_url, log)
                if not payload or not payload.get("video_streams"):
                    raise RuntimeError("no playable streams")
                payload["platform"] = "bilibili"
                entries = _download_platform_video(
                    payload,
                    vid_dir,
                    root,
                    f"{title}_{safe_part}",
                    url,
                    log,
                )
                if not entries:
                    raise RuntimeError("download failed")
                for entry in entries:
                    entry["part"] = part
                    entry["platform"] = "bilibili"
                saved.extend(entries)
                log(f"[Batch:bilibili] [{i}/{len(pages)}] P{part} — done")
            except Exception as exc:
                failed += 1
                log(f"[Batch:bilibili] [{i}/{len(pages)}] P{part} — failed: {exc}")
            time.sleep(0.5)

    log(f"[Batch:bilibili] Finished — {len(saved)} file(s), {failed} failed")
    return saved


def download_all_episodes(
    result: dict,
    log: LogFn,
    *,
    proxy: str = "",
    use_chrome: bool = True,
    headless: str = "auto",
    use_saved_profile: bool = True,
    dns_over_https: bool = False,
    cookie: str = "",
    wait_ms: int = 6000,
    skip_existing: bool = True,
    from_ep: int = 0,
    to_ep: int = 0,
) -> list[dict]:
    """Download all episodes/parts after scrape. Returns new video entry dicts."""
    if not needs_batch_download(result):
        return []

    downloads = result.get("downloads") or {}
    out_dir = Path(downloads.get("dir") or DOWNLOADS_ROOT)
    vid_dir = out_dir / "videos"
    vid_dir.mkdir(parents=True, exist_ok=True)
    root = out_dir.parent if out_dir.parent != out_dir else DOWNLOADS_ROOT
    # downloads.dir is absolute path under DOWNLOADS_ROOT
    root = DOWNLOADS_ROOT

    headless_bool = headless != "visible"
    platform = result.get("platform") or ""

    if platform == "yhdm":
        return _download_yhdm_batch(
            result,
            vid_dir,
            root,
            log,
            proxy=proxy,
            use_chrome=use_chrome,
            headless=headless_bool,
            use_saved_profile=use_saved_profile,
            dns_over_https=dns_over_https,
            cookie=cookie,
            wait_ms=max(wait_ms, 6000),
            skip_existing=skip_existing,
            from_ep=from_ep,
            to_ep=to_ep,
        )

    if platform == "bilibili":
        return _download_bilibili_batch(
            result,
            vid_dir,
            root,
            log,
            proxy=proxy,
            use_chrome=use_chrome,
            headless=headless_bool,
            use_saved_profile=use_saved_profile,
            dns_over_https=dns_over_https,
            cookie=cookie,
            wait_ms=max(wait_ms, 8000),
            skip_existing=skip_existing,
        )

    return []
