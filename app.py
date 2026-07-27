#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Web Scraper — FastAPI web application."""

import asyncio
import json
import os
import queue
import threading
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from scraper_core import run_pipeline
from media_downloader import DOWNLOADS_ROOT, MIME_BY_EXT
from yhdm_downloader import download_series
from media_downloader import ffmpeg_available
from video_platforms.yhdm import match_url as is_yhdm_url

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

BASE_DIR = Path(__file__).resolve().parent

DOWNLOADS_ROOT.mkdir(parents=True, exist_ok=True)
app = FastAPI(title="Modern Web Scraper", version="1.3.0")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


@app.get("/downloads/{file_path:path}")
async def serve_download(file_path: str):
    """Serve downloaded media with correct video MIME types for in-browser playback."""
    root = DOWNLOADS_ROOT.resolve()
    full = (root / file_path).resolve()
    if not str(full).startswith(str(root)) or not full.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    media_type = MIME_BY_EXT.get(full.suffix.lower())
    if not media_type:
        media_type = "image/jpeg" if full.suffix.lower() in (".jpg", ".jpeg") else "application/octet-stream"
    return FileResponse(full, media_type=media_type, filename=full.name)


class ScrapeRequest(BaseModel):
    url: str = Field(min_length=1)
    text_selector: str = ""
    comment_selector: str = ""
    cookie: str = ""
    wait_ms: int = Field(default=3500, ge=500, le=30000)
    scroll: bool = True
    proxy: str = ""
    use_chrome: bool = True
    headless: Literal["auto", "hidden", "visible"] = "auto"
    max_retries: int = Field(default=2, ge=0, le=4)
    simulate_human: bool = True
    block_resources: bool = False
    auto_selector: bool = True
    auto_selector_ai: bool = True
    ai_api_key: str = ""
    ai_base_url: str = ""
    ai_model: str = ""
    download_media: bool = True
    download_all_episodes: bool = True
    from_ep: int = Field(default=0, ge=0)
    to_ep: int = Field(default=0, ge=0)
    skip_existing: bool = True
    use_saved_profile: bool = True
    dns_over_https: bool = False
    engine: Literal["default", "dynamic", "stealthy", "http"] = "default"
    block_ads: bool = False
    blocked_domains: str = ""
    proxy_list: str = ""
    solve_cloudflare: bool = True
    network_idle: bool = False
    max_comment_pages: int = Field(default=100, ge=1, le=500)
    http_impersonate: str = "chrome"

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("URL is required")
        parsed = urlparse(value if "://" in value else f"https://{value}")
        if not parsed.netloc:
            raise ValueError("Invalid URL format")
        return value


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request, exc: RequestValidationError
):
    messages = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", []) if part != "body")
        messages.append(f"{loc}: {err.get('msg', 'invalid value')}" if loc else err.get("msg", "invalid value"))
    return JSONResponse(
        status_code=422,
        content={"error": "Invalid request", "details": messages},
    )


@app.get("/", response_class=HTMLResponse)
async def index():
    return HTMLResponse(
        (BASE_DIR / "templates" / "index.html").read_text(encoding="utf-8")
    )


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "version": "1.3.0",
        "ffmpeg": ffmpeg_available(),
        "platforms": {
            "bilibili": True,
            "youtube": True,
            "yhdm": True,
            "generic": True,
        },
        "features": {
            "video_platforms": True,
            "yhdm_batch_download": True,
            "universal_video_download": True,
            "engines": ["default", "dynamic", "stealthy", "http"],
            "block_ads": True,
            "proxy_rotator": True,
            "dns_over_https": True,
            "solve_cloudflare": True,
            "async_fetchers": True,
        },
    }


class YhdmDownloadRequest(BaseModel):
    url: str = Field(min_length=1)
    output_name: str = ""
    from_ep: int = Field(default=0, ge=0)
    to_ep: int = Field(default=0, ge=0)
    wait_ms: int = Field(default=6000, ge=2000, le=30000)
    proxy: str = ""
    use_chrome: bool = True
    headless: Literal["auto", "hidden", "visible"] = "auto"
    dns_over_https: bool = False
    skip_existing: bool = True
    use_saved_profile: bool = True

    @field_validator("url")
    @classmethod
    def validate_yhdm_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("URL is required")
        if not is_yhdm_url(value):
            raise ValueError("Not a yhdm.one / 樱花动漫 URL")
        return value


def _normalize_url(url: str) -> str:
    url = url.strip()
    if not urlparse(url).scheme:
        url = "https://" + url
    return url


@app.post("/api/scrape")
async def scrape(req: ScrapeRequest):
    url = _normalize_url(req.url)
    log_q: queue.Queue = queue.Queue()

    def worker():
        cookie = req.cookie.strip() or os.getenv("BILI_COOKIE", "").strip()
        run_pipeline(
            url,
            req.text_selector.strip(),
            req.comment_selector.strip(),
            cookie,
            req.wait_ms,
            req.scroll,
            log_q,
            proxy=req.proxy.strip(),
            use_chrome=req.use_chrome,
            headless=req.headless,
            max_retries=req.max_retries,
            simulate_human=req.simulate_human,
            block_resources=req.block_resources,
            auto_selector=req.auto_selector,
            auto_selector_ai=req.auto_selector_ai,
            ai_api_key=req.ai_api_key.strip(),
            ai_base_url=req.ai_base_url.strip(),
            ai_model=req.ai_model.strip(),
            download_media=req.download_media,
            download_all_episodes=req.download_all_episodes,
            from_ep=req.from_ep,
            to_ep=req.to_ep,
            use_saved_profile=req.use_saved_profile,
            dns_over_https=req.dns_over_https,
            engine=req.engine,
            block_ads=req.block_ads,
            blocked_domains=req.blocked_domains.strip(),
            proxy_list=req.proxy_list.strip(),
            solve_cloudflare=req.solve_cloudflare,
            network_idle=req.network_idle,
            max_comment_pages=req.max_comment_pages,
            http_impersonate=req.http_impersonate.strip() or "chrome",
            skip_existing=req.skip_existing,
        )

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    async def event_stream():
        import time

        start = time.monotonic()
        while thread.is_alive() or not log_q.empty():
            emitted = False
            try:
                while True:
                    kind, payload = log_q.get_nowait()
                    emitted = True
                    data = json.dumps({"type": kind, "data": payload}, ensure_ascii=False)
                    yield f"data: {data}\n\n"
                    if kind in ("done", "error"):
                        return
            except queue.Empty:
                pass

            if thread.is_alive() and not emitted:
                elapsed = int(time.monotonic() - start)
                ping = json.dumps(
                    {"type": "ping", "data": {"elapsed": elapsed}},
                    ensure_ascii=False,
                )
                yield f"data: {ping}\n\n"
                await asyncio.sleep(1.0)
                continue

            if not thread.is_alive():
                break
            await asyncio.sleep(0.05)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _headless_bool(mode: str) -> bool:
    return mode != "visible"


@app.post("/api/yhdm/download")
async def yhdm_download(req: YhdmDownloadRequest):
    if not ffmpeg_available():
        raise HTTPException(
            status_code=400,
            detail=(
                "ffmpeg is required for m3u8 downloads. "
                "Install from https://ffmpeg.org/download.html and add to PATH."
            ),
        )

    url = _normalize_url(req.url)
    log_q: queue.Queue = queue.Queue()

    def worker():
        from media_downloader import _safe_name

        out_dir = DOWNLOADS_ROOT / (
            _safe_name(req.output_name.strip()) if req.output_name.strip() else "yhdm_series"
        )
        try:
            manifest = download_series(
                url,
                output_dir=out_dir,
                from_ep=req.from_ep,
                to_ep=req.to_ep,
                wait_ms=req.wait_ms,
                use_chrome=req.use_chrome,
                headless=_headless_bool(req.headless),
                proxy=req.proxy.strip(),
                dns_over_https=req.dns_over_https,
                skip_existing=req.skip_existing,
                use_saved_profile=req.use_saved_profile,
                log=lambda msg: log_q.put(("log", msg)),
            )
            log_q.put(("done", manifest))
        except Exception as exc:
            log_q.put(("error", str(exc)))

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    async def event_stream():
        import time

        start = time.monotonic()
        while thread.is_alive() or not log_q.empty():
            emitted = False
            try:
                while True:
                    kind, payload = log_q.get_nowait()
                    emitted = True
                    data = json.dumps({"type": kind, "data": payload}, ensure_ascii=False)
                    yield f"data: {data}\n\n"
                    if kind in ("done", "error"):
                        return
            except queue.Empty:
                pass

            if thread.is_alive() and not emitted:
                elapsed = int(time.monotonic() - start)
                ping = json.dumps(
                    {"type": "ping", "data": {"elapsed": elapsed}},
                    ensure_ascii=False,
                )
                yield f"data: {ping}\n\n"
                await asyncio.sleep(1.0)
                continue

            if not thread.is_alive():
                break
            await asyncio.sleep(0.05)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


if __name__ == "__main__":
    import socket

    import uvicorn

    def _pick_port(preferred: int = 8000, span: int = 10) -> int:
        for port in range(preferred, preferred + span + 1):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    sock.bind(("0.0.0.0", port))
                    return port
                except OSError:
                    continue
        raise SystemExit(
            f"No free port between {preferred} and {preferred + span}. "
            "Close other python/uvicorn windows or run: "
            'Get-NetTCPConnection -LocalPort 8000 | % { Stop-Process -Id $_.OwningProcess -Force }'
        )

    env_port = os.getenv("PORT", "").strip()
    port = int(env_port) if env_port.isdigit() else _pick_port()
    if port != 8000:
        print(f"[Info] Port 8000 is busy — using http://127.0.0.1:{port}")
        print("[Warn] Close other python app.py windows, or run: .\\scripts\\start.ps1")
    else:
        print(f"[Info] Server ready at http://127.0.0.1:{port}")
    print(f"[Info] Open this URL in your browser ↑  (v1.3.0)")

    uvicorn.run("app:app", host="0.0.0.0", port=port, reload=False)
