#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""樱花动漫 / yhdm.one — batch episode download (shared by CLI and Web API)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Callable

from playwright.sync_api import sync_playwright

from media_downloader import DOWNLOADS_ROOT, _download_m3u8, _headers_for, _safe_name
from scraper_core import BROWSER_ARGS, _goto_page
from video_platforms.yhdm import (
    _collect_episode_urls,
    _episode_sort_key,
    _iframe_stream,
    match_url,
)

LogFn = Callable[[str], None]
_EP_RE = re.compile(r"/ep(\d+)\.html", re.I)


def _ep_num(url: str) -> int:
    m = _EP_RE.search(url)
    return int(m.group(1)) if m else 0


from media_downloader import ffmpeg_available


def default_output_dir(start_url: str, title: str = "") -> Path:
    name = _safe_name(title) if title else "yhdm_series"
    return DOWNLOADS_ROOT / name


def download_series(
    start_url: str,
    *,
    output_dir: Path | None = None,
    from_ep: int = 0,
    to_ep: int = 0,
    wait_ms: int = 6000,
    use_chrome: bool = True,
    headless: bool = True,
    proxy: str = "",
    dns_over_https: bool = False,
    use_saved_profile: bool = True,
    skip_existing: bool = True,
    log: LogFn | None = None,
) -> dict:
    """Download all episodes from a yhdm play page. Returns manifest dict."""
    _log = log or (lambda _m: None)

    if not match_url(start_url):
        raise ValueError(f"Not a yhdm URL: {start_url}")
    if not ffmpeg_available():
        raise RuntimeError(
            "ffmpeg is required to download m3u8 streams. "
            "Install from https://ffmpeg.org/download.html and add to PATH."
        )

    out = output_dir or (DOWNLOADS_ROOT / "yhdm_series")
    out.mkdir(parents=True, exist_ok=True)
    vid_dir = out / "videos"
    vid_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out / "manifest.json"
    manifest: dict = {
        "source": start_url,
        "output_dir": str(out),
        "episodes": [],
        "failed": [],
    }

    from doh import apply_chromium_doh
    from scraper_core import _parse_proxy, PROFILE_DIR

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
    if use_chrome:
        launch_kwargs["channel"] = "chrome"

    with sync_playwright() as pw:
        ctx = None
        try:
            if use_saved_profile:
                PROFILE_DIR.mkdir(parents=True, exist_ok=True)
                _log("[yhdm] Using saved Chrome profile.")
                ctx = pw.chromium.launch_persistent_context(str(PROFILE_DIR), **launch_kwargs)
            else:
                browser = pw.chromium.launch(
                    headless=headless, args=args, channel="chrome" if use_chrome else None
                )
                ctx = browser.new_context(locale="zh-CN")
        except Exception as exc:
            _log(f"[yhdm] Profile launch failed ({exc}) — temporary browser.")
            browser = pw.chromium.launch(
                headless=headless, args=args, channel="chrome" if use_chrome else None
            )
            ctx = browser.new_context(locale="zh-CN")

        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.set_default_timeout(60_000)

        _log(f"[yhdm] 正在加载剧集列表: {start_url}")
        _goto_page(page, start_url, _log)
        page.wait_for_timeout(wait_ms)
        try:
            page.wait_for_selector("iframe[src*='_player_x_']", timeout=20_000)
        except Exception:
            pass

        title = (page.title() or "").split(" - ")[0].strip()
        episodes = _collect_episode_urls(page, start_url)
        if not episodes:
            episodes = [start_url.split("?", 1)[0]]
        episodes = sorted(episodes, key=_episode_sort_key)

        if from_ep > 0:
            episodes = [u for u in episodes if _ep_num(u) >= from_ep]
        if to_ep > 0:
            episodes = [u for u in episodes if _ep_num(u) <= to_ep]

        manifest["title"] = title
        manifest["episode_count"] = len(episodes)
        _log(f"[yhdm] 共 {len(episodes)} 集 → {out}")

        referer = start_url
        for i, ep_url in enumerate(episodes, 1):
            ep = _ep_num(ep_url)
            out_file = vid_dir / f"ep{ep:03d}.mp4"
            if skip_existing and out_file.is_file() and out_file.stat().st_size > 1024:
                _log(f"[yhdm] [{i}/{len(episodes)}] 第{ep}集 — 已存在，跳过")
                manifest["episodes"].append(
                    {
                        "episode": ep,
                        "url": ep_url,
                        "file": str(out_file),
                        "web_path": f"/downloads/{out_file.relative_to(DOWNLOADS_ROOT).as_posix()}",
                        "skipped": True,
                    }
                )
                continue

            _log(f"[yhdm] [{i}/{len(episodes)}] 第{ep}集 — 解析播放地址 …")
            try:
                _goto_page(page, ep_url, _log)
                page.wait_for_timeout(wait_ms)
                try:
                    page.wait_for_selector("iframe[src*='_player_x_']", timeout=15_000)
                except Exception:
                    pass
                stream = _iframe_stream(page, _log)
                if not stream:
                    raise RuntimeError("未找到 m3u8 播放地址")
                _log(f"[yhdm] [{i}/{len(episodes)}] 第{ep}集 — 下载中 …")
                saved = _download_m3u8(
                    stream,
                    out_file,
                    _headers_for(stream, referer),
                    _log,
                    timeout=1200,
                )
                if not saved:
                    raise RuntimeError("ffmpeg 下载失败")
                rel = saved.relative_to(DOWNLOADS_ROOT).as_posix()
                manifest["episodes"].append(
                    {
                        "episode": ep,
                        "url": ep_url,
                        "stream": stream,
                        "file": str(saved),
                        "web_path": f"/downloads/{rel}",
                        "bytes": saved.stat().st_size,
                    }
                )
                _log(f"[yhdm] [{i}/{len(episodes)}] 第{ep}集 — 完成 ({saved.stat().st_size:,} bytes)")
            except Exception as exc:
                _log(f"[yhdm] [{i}/{len(episodes)}] 第{ep}集 — 失败: {exc}")
                manifest["failed"].append({"episode": ep, "url": ep_url, "error": str(exc)})
            time.sleep(1.0)

        ctx.close()

    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    ok = len(manifest["episodes"])
    fail = len(manifest["failed"])
    _log(f"[yhdm] 全部完成 — 成功 {ok} 集，失败 {fail} 集")
    return manifest
