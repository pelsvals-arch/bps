#!/usr/bin/env python3
"""Manual browser capture for bookmaker API discovery.

Optional dependency. This is NOT used by runtime collection.
It launches a browser, lets you navigate manually, and records relevant
XHR/fetch/WS/SSE metadata to a local JSONL file with basic redaction.

Examples:
  python scripts/browser_capture.py --url https://winline.ru/ --out captures/winline.jsonl
  python scripts/browser_capture.py --engine playwright --url https://pari.ru/ --out captures/pari.jsonl
  ~/.venvs/betdash-scraping/bin/python scripts/browser_capture.py --engine camoucat \
      --url https://winline.ru/ --out captures/winline.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REDACT_HEADERS = {
    "authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
    "x-csrf-token",
    "x-xsrf-token",
}
INTERESTING_HINTS = (
    "event",
    "line",
    "list",
    "odd",
    "coeff",
    "market",
    "bet",
    "sport",
    "tennis",
    "match",
    "live",
    "book",
    "feed",
    "socket",
    "ws",
    "wss",
    "quote",
    "price",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _interesting(url: str, mime: str = "") -> bool:
    hay = f"{url} {mime}".lower()
    return any(h in hay for h in INTERESTING_HINTS)


def _redact_headers(headers: dict[str, str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in (headers or {}).items():
        out[k] = "<redacted>" if k.lower() in REDACT_HEADERS else str(v)
    return out


def _write(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _body_preview(text: str, limit: int = 4000) -> str | None:
    if not text:
        return None
    stripped = text.lstrip()
    if not (stripped.startswith(("{", "[")) or "json" in text[:20].lower()):
        # keep small text responses only when they look useful
        if len(text) > 400:
            return None
    if len(text) > limit:
        return text[:limit] + f"...<truncated {len(text)} chars>"
    return text


def _load_engine(engine: str):
    if engine == "patchright":
        from patchright.sync_api import sync_playwright  # type: ignore

        return sync_playwright, "chromium"
    if engine == "playwright":
        from playwright.sync_api import sync_playwright  # type: ignore

        return sync_playwright, "chromium"
    if engine == "camoufox":
        # Pre-0.5.10 camoufox package provided a sync_playwright compatible API.
        from camoufox.sync_api import sync_playwright  # type: ignore

        return sync_playwright, "firefox"
    raise ValueError(f"unsupported engine: {engine}")


def _capture_page(page: Any, args: argparse.Namespace, out: Path) -> None:
    def on_request(request: Any) -> None:
        url = request.url
        rtype = request.resource_type
        if (
            not args.all
            and rtype not in {"xhr", "fetch", "websocket", "eventsource"}
            and not _interesting(url)
        ):
            return
        _write(
            out,
            {
                "ts": _now(),
                "kind": "request",
                "method": request.method,
                "url": url,
                "resource_type": rtype,
                "headers": _redact_headers(request.headers),
                "post_data": _body_preview(request.post_data or "")
                if rtype in {"xhr", "fetch"}
                else None,
            },
        )

    def on_response(response: Any) -> None:
        req = response.request
        url = req.url
        rtype = req.resource_type
        mime = response.headers.get("content-type", "")
        if (
            not args.all
            and rtype not in {"xhr", "fetch", "websocket", "eventsource"}
            and not _interesting(url, mime)
        ):
            return
        row: dict[str, Any] = {
            "ts": _now(),
            "kind": "response",
            "method": req.method,
            "url": url,
            "status": response.status,
            "resource_type": rtype,
            "mime": mime,
        }
        if rtype in {"xhr", "fetch"} and (
            "json" in mime.lower() or "text" in mime.lower() or _interesting(url, mime)
        ):
            try:
                body = response.text()
            except Exception:
                body = ""
            row["body_preview"] = _body_preview(body)
        _write(out, row)

    def on_websocket(ws: Any) -> None:
        url = ws.url
        _write(out, {"ts": _now(), "kind": "ws_open", "url": url})

        def on_frame_sent(payload: Any) -> None:
            data = payload if isinstance(payload, str) else f"<binary {len(payload)} bytes>"
            _write(
                out,
                {
                    "ts": _now(),
                    "kind": "ws_sent",
                    "url": url,
                    "data_preview": _body_preview(str(data), 1000),
                },
            )

        def on_frame_received(payload: Any) -> None:
            data = payload if isinstance(payload, str) else f"<binary {len(payload)} bytes>"
            _write(
                out,
                {
                    "ts": _now(),
                    "kind": "ws_recv",
                    "url": url,
                    "data_preview": _body_preview(str(data), 1000),
                },
            )

        def on_close(_ws: Any = None) -> None:
            _write(out, {"ts": _now(), "kind": "ws_close", "url": url})

        ws.on("framesent", on_frame_sent)
        ws.on("framereceived", on_frame_received)
        ws.on("close", on_close)

    page.on("request", on_request)
    page.on("response", on_response)
    page.on("websocket", on_websocket)

    page.goto(args.url, wait_until="domcontentloaded", timeout=60000)
    try:
        input()
    except KeyboardInterrupt:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Start URL to open")
    parser.add_argument("--out", required=True, help="Output JSONL path")
    parser.add_argument(
        "--engine",
        default="patchright",
        choices=["patchright", "playwright", "camoufox", "camoucat"],
    )
    parser.add_argument(
        "--headless", action="store_true", help="Run headless (manual flow usually needs headed)"
    )
    parser.add_argument(
        "--all", action="store_true", help="Capture all requests, not only interesting ones"
    )
    args = parser.parse_args()

    out = Path(args.out)
    print(f"Recording to {out}")
    print(
        "Navigate manually. Reproduce the target request/WS updates, then press Enter here to stop."
    )

    if args.engine == "camoucat":
        try:
            from camoucat.sync_api import Camoucat  # type: ignore
        except Exception as exc:
            print(f"Engine '{args.engine}' is not available: {exc}", file=sys.stderr)
            print(
                "Install with: uv pip install --python ~/.venvs/betdash-scraping/bin/python camoucat[geoip]",
                file=sys.stderr,
            )
            return 2
        with Camoucat(headless=args.headless) as browser:
            page = browser.new_page()
            try:
                _capture_page(page, args, out)
            finally:
                page.close()
        print(f"Saved capture: {out}")
        return 0

    try:
        sync_playwright, browser_kind = _load_engine(args.engine)
    except Exception as exc:
        print(f"Engine '{args.engine}' is not available: {exc}", file=sys.stderr)
        print(
            "Install with: pip install -e '.[discovery]' (patchright) or install the chosen engine manually.",
            file=sys.stderr,
        )
        return 2

    with sync_playwright() as p:
        browser_type = getattr(p, browser_kind)
        launch_kwargs: dict[str, Any] = {"headless": args.headless}
        browser = browser_type.launch(**launch_kwargs)
        context = browser.new_context()
        page = context.new_page()
        try:
            _capture_page(page, args, out)
        finally:
            context.close()
            browser.close()
    print(f"Saved capture: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
