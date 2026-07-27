#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Batch-download all episodes from a 樱花动漫 / yhdm.one play page."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from yhdm_downloader import download_series


def main() -> int:
    parser = argparse.ArgumentParser(description="Download all yhdm.one anime episodes")
    parser.add_argument("url", help="Any episode play URL, e.g. .../ep112.html")
    parser.add_argument("-o", "--output", default="", help="Output folder")
    parser.add_argument("--from-ep", type=int, default=0)
    parser.add_argument("--to-ep", type=int, default=0)
    parser.add_argument("--wait-ms", type=int, default=6000)
    parser.add_argument("--proxy", default="")
    parser.add_argument("--visible", action="store_true")
    parser.add_argument("--no-chrome", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    out = Path(args.output) if args.output else ROOT / "downloads" / "yhdm_series"
    try:
        download_series(
            args.url.strip(),
            output_dir=out,
            from_ep=args.from_ep,
            to_ep=args.to_ep,
            wait_ms=args.wait_ms,
            use_chrome=not args.no_chrome,
            headless=not args.visible,
            proxy=args.proxy,
            skip_existing=not args.force,
            log=print,
        )
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
