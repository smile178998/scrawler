#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bridge alternate fetch engines (Dynamic / Stealthy / HTTP) into scraper_core."""

from __future__ import annotations

import random
from typing import Any, Callable

from bs4 import BeautifulSoup

from media_capture import filter_media_urls, setup_media_capture
from scraper_core import (
    BROWSER_PROFILES,
    _extract_page_data,
    _human_scroll,
    _simulate_human,
)
from video_platforms.registry import detect_video_platform

LogFn = Callable[[str], None]


def _parse_domains(raw: str) -> list[str]:
    domains: list[str] = []
    for line in (raw or "").replace(",", "\n").splitlines():
        d = line.strip().lower()
        if d and d not in domains:
            domains.append(d)
    return domains


def _parse_proxy_list(raw: str) -> list[str]:
    proxies: list[str] = []
    for line in (raw or "").replace(",", "\n").splitlines():
        p = line.strip()
        if p and p not in proxies:
            proxies.append(p)
    return proxies


def _headless_bool(mode: str) -> bool:
    return mode != "visible"


def _fetch_http(url: str, log: LogFn, **kwargs: Any) -> dict:
    from fetcher import Fetcher
    from doh import resolve_dns_over_https

    proxy = str(kwargs.get("proxy", "")).strip()
    log("[Engine:HTTP] curl_cffi stealth HTTP fetch (no JavaScript rendering)")
    resp = Fetcher.get(
        url,
        proxy=proxy or None,
        dns_over_https=resolve_dns_over_https(kwargs.get("dns_over_https")),
        impersonate=str(kwargs.get("http_impersonate", "chrome") or "chrome"),
    )
    soup = BeautifulSoup(resp.text, "lxml")
    inner = soup.get_text(separator="\n", strip=True)
    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    videos: list[str] = []
    for tag in soup.find_all(["video", "source"]):
        src = tag.get("src") or ""
        if src and not src.startswith("blob:"):
            videos.append(src)
    return {
        "html": resp.text,
        "inner_text": inner,
        "title": title,
        "url": resp.url or url,
        "video_urls_from_dom": videos,
        "captured_media_urls": [],
        "engine": "http",
    }


def fetch_with_engine(url: str, engine: str, log: LogFn, **kwargs: Any) -> dict:
    """Fetch using DynamicFetcher, StealthyFetcher, or HTTP Fetcher."""
    engine = (engine or "default").strip().lower()
    if engine == "http":
        return _fetch_http(url, log, **kwargs)

    headless_mode = str(kwargs.get("headless", "auto"))
    headless = _headless_bool(headless_mode) if headless_mode in ("hidden", "visible") else True
    if headless_mode == "visible":
        headless = False

    wait_ms = int(kwargs.get("wait_ms", 3500))
    scroll = bool(kwargs.get("scroll", True))
    cookie = str(kwargs.get("cookie", ""))
    proxy = str(kwargs.get("proxy", "")).strip()
    proxy_list = _parse_proxy_list(str(kwargs.get("proxy_list", "")))
    use_chrome = bool(kwargs.get("use_chrome", True))
    dns_over_https = bool(kwargs.get("dns_over_https", False))
    block_ads = bool(kwargs.get("block_ads", False))
    block_resources = bool(kwargs.get("block_resources", False))
    blocked_domains = _parse_domains(str(kwargs.get("blocked_domains", "")))
    solve_cloudflare = bool(kwargs.get("solve_cloudflare", True))
    network_idle = bool(kwargs.get("network_idle", False))
    simulate_human = bool(kwargs.get("simulate_human", True))
    max_comment_pages = int(kwargs.get("max_comment_pages", 100) or 100)

    holder: dict[str, Any] = {"data": None, "captured": []}

    def page_setup(page) -> None:
        holder["captured"] = setup_media_capture(page)
        if block_ads or blocked_domains or block_resources:
            from request_blocking import apply_request_blocking

            apply_request_blocking(
                page,
                disable_resources=block_resources,
                blocked_domains=blocked_domains or None,
                block_ads=block_ads,
            )

    def page_action(page) -> None:
        profile = random.choice(BROWSER_PROFILES)
        if scroll:
            _human_scroll(page)
        if simulate_human:
            _simulate_human(page, profile["viewport"])
        if detect_video_platform(url) == "yhdm":
            try:
                page.wait_for_selector(
                    "iframe[src*='_player_x_'], iframe[src*='.m3u8']",
                    timeout=20_000,
                )
            except Exception:
                pass
        page.wait_for_timeout(wait_ms)
        holder["data"] = _extract_page_data(
            page, url, log, max_comment_pages=max_comment_pages
        )

    fetch_kwargs: dict[str, Any] = {
        "headless": headless,
        "real_chrome": use_chrome,
        "wait": 0,
        "page_setup": page_setup,
        "page_action": page_action,
        "cookies": cookie,
        "block_ads": block_ads,
        "blocked_domains": blocked_domains or None,
        "disable_resources": block_resources,
        "network_idle": network_idle,
        "dns_over_https": dns_over_https,
        "timeout": 60_000,
    }

    if proxy_list:
        from proxy_rotator import ProxyRotator

        fetch_kwargs["proxy_rotator"] = ProxyRotator(proxy_list)
        log(f"[Engine] Proxy rotator: {len(proxy_list)} proxy(ies)")
    elif proxy:
        fetch_kwargs["proxy"] = proxy

    if engine == "stealthy":
        from stealthy_fetcher import StealthyFetcher

        fetch_kwargs["solve_cloudflare"] = solve_cloudflare
        log(
            f"[Engine:Stealthy] patchright/playwright + CF solver={solve_cloudflare}"
        )
        StealthyFetcher.fetch(url, **fetch_kwargs)
    else:
        from dynamic_fetcher import DynamicFetcher

        log("[Engine:Dynamic] Playwright dynamic loader + ad blocking")
        DynamicFetcher.fetch(url, **fetch_kwargs)

    data = holder["data"]
    if not data:
        log("[Engine] Page action missed — building minimal result from HTML")
        data = {
            "html": "",
            "inner_text": "",
            "title": "",
            "url": url,
            "video_urls_from_dom": [],
        }

    data["captured_media_urls"] = filter_media_urls(holder["captured"])
    if data["captured_media_urls"]:
        log(f"[Engine] Network capture: {len(data['captured_media_urls'])} media URL(s)")
    data["engine"] = engine
    return data
