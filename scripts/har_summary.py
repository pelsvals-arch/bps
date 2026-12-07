#!/usr/bin/env python3
"""Summarize a browser HAR capture for bookmaker endpoint discovery.

Stdlib-only. Designed for local R&D: it prints likely relevant requests and
redacts common secret headers. It does not modify runtime collector code.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
INTERESTING_MIME = ("json", "javascript", "text/plain", "html", "x-www-form-urlencoded")


def _headers(items: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        value = item.get("value", "")
        key = name.lower()
        out[name] = "<redacted>" if key in REDACT_HEADERS else str(value)
    return out


def _redact_obj(value: Any, *, depth: int = 0) -> Any:
    if depth > 4:
        return "..."
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if key.lower() in {"token", "access_token", "refresh_token", "cookie", "authorization"}:
                out[key] = "<redacted>"
            else:
                out[key] = _redact_obj(v, depth=depth + 1)
        return out
    if isinstance(value, list):
        if len(value) > 3:
            return [_redact_obj(v, depth=depth + 1) for v in value[:3]] + [
                f"...({len(value)} items)"
            ]
        return [_redact_obj(v, depth=depth + 1) for v in value]
    if isinstance(value, str) and len(value) > 160:
        return value[:157] + "..."
    return value


def _json_shape(text: str) -> Any:
    try:
        data = json.loads(text)
    except Exception:
        return None
    return _redact_obj(data)


def _looks_interesting(url: str, mime: str) -> bool:
    hay = f"{url} {mime}".lower()
    return any(hint in hay for hint in INTERESTING_HINTS)


def _entry_rows(har: dict[str, Any]) -> list[dict[str, Any]]:
    entries = ((har.get("log") or {}).get("entries")) or []
    rows: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        req = entry.get("request") or {}
        res = entry.get("response") or {}
        content = res.get("content") or {}
        url = str(req.get("url") or "")
        mime = str(content.get("mimeType") or res.get("contentType") or "")
        method = str(req.get("method") or "")
        status = res.get("status")
        body_text = content.get("text")
        body = str(body_text) if isinstance(body_text, str) else ""
        row = {
            "method": method,
            "status": status,
            "url": url,
            "host": urlsplit(url).netloc,
            "path": urlsplit(url).path,
            "mime": mime,
            "size": content.get("size") or len(body.encode("utf-8", errors="ignore")),
            "time_ms": entry.get("time"),
            "request_headers": _headers(req.get("headers")),
            "query": {
                str(i.get("name")): str(i.get("value"))
                for i in (req.get("queryString") or [])
                if isinstance(i, dict) and i.get("name")
            },
            "interesting": _looks_interesting(url, mime)
            or any(m in mime.lower() for m in INTERESTING_MIME),
            "json_shape": _json_shape(body)
            if "json" in mime.lower() or body.lstrip().startswith(("{", "["))
            else None,
        }
        # keep only likely-useful header names
        keep = (
            "accept",
            "content-type",
            "origin",
            "referer",
            "user-agent",
            "x-pan-source",
            "x-pan-target",
            "x-pan-version",
        )
        row["request_headers"] = {
            k: v
            for k, v in row["request_headers"].items()
            if k.lower() in keep or k.lower() in REDACT_HEADERS
        }
        rows.append(row)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("har", help="Path to HAR file")
    parser.add_argument("--filter", default="", help="Only URLs containing this substring")
    parser.add_argument(
        "--all", action="store_true", help="Show all entries, not only interesting ones"
    )
    parser.add_argument("--limit", type=int, default=40, help="Max rows to print")
    parser.add_argument("--json", action="store_true", help="Emit JSON lines")
    args = parser.parse_args()

    har = json.loads(Path(args.har).read_text(encoding="utf-8", errors="replace"))
    rows = _entry_rows(har)
    needle = args.filter.lower()
    selected = []
    for row in rows:
        if needle and needle not in row["url"].lower():
            continue
        if not args.all and not row["interesting"]:
            continue
        selected.append(row)
    selected = selected[: max(args.limit, 0)]

    if args.json:
        for row in selected:
            print(json.dumps(row, ensure_ascii=False))
        return 0

    print(f"entries={len(rows)} selected={len(selected)} file={args.har}")
    for row in selected:
        print(f"\n{row['method']} {row['status']} {row['url']}")
        print(f"  mime={row['mime']} size={row['size']} time_ms={row['time_ms']}")
        if row["query"]:
            print(f"  query={json.dumps(row['query'], ensure_ascii=False)}")
        if row["request_headers"]:
            print(f"  headers={json.dumps(row['request_headers'], ensure_ascii=False)}")
        shape = row["json_shape"]
        if shape is not None:
            preview = json.dumps(shape, ensure_ascii=False)
            if len(preview) > 800:
                preview = preview[:797] + "..."
            print(f"  json={preview}")
    if not selected:
        print("No matching entries. Try --all or --filter <word>.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
