"""Tiny public SofaScore live-events client (no API key)."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from datetime import datetime, timezone
from typing import Any
from urllib.request import urlopen

logger = logging.getLogger(__name__)

BASE_URL = "https://api.sofascore.com/api/v1"
_TIMEOUT = 5
_SUPPORTED = {"tennis"}
_LIVE_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _clear_live_cache() -> None:
    _LIVE_CACHE.clear()


def _name(team: dict[str, Any]) -> str:
    translations = team.get("fieldTranslations") or {}
    translated = (translations.get("nameTranslation") or {}).get("ru")
    return str(translated or team.get("name") or "")


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _score_state(event: dict[str, Any]) -> dict[str, Any]:
    raw_home = event.get("homeScore")
    raw_away = event.get("awayScore")
    home = raw_home if isinstance(raw_home, dict) else {}
    away = raw_away if isinstance(raw_away, dict) else {}
    keys = set(home) | set(away)
    periods = {
        int(match.group(1)): (
            _as_int(home.get(f"period{match.group(1)}")),
            _as_int(away.get(f"period{match.group(1)}")),
        )
        for key in keys
        if (match := re.fullmatch(r"period(\d+)", str(key)))
    }
    status_raw = event.get("status")
    status_obj = status_raw if isinstance(status_raw, dict) else {}
    status = str(status_obj.get("description") or "")
    sets_home, sets_away = _as_int(home.get("current")), _as_int(away.get("current"))
    set_match = re.search(r"(\d+)\s*(?:st|nd|rd|th)?\s*(?:set|сет)", status, re.IGNORECASE)
    if set_match:
        current_set = int(set_match.group(1))
    else:
        extra = (
            0 if any(word in status.casefold() for word in ("finished", "заверш", "final")) else 1
        )
        current_set = max(1, sets_home + sets_away + extra)
    games_home, games_away = periods.get(current_set, (0, 0))
    completed = [
        {"set": index, "score": f"{h}:{a}", "winner": "home" if h > a else "away"}
        for index, (h, a) in sorted(periods.items())
        if index < current_set and h != a
    ]
    total_games = sum(h + a for h, a in periods.values())
    return {
        "score": {
            "sets": {"home": sets_home, "away": sets_away},
            "games": {"home": games_home, "away": games_away},
            "points": {
                "home": str(home.get("point") or "0"),
                "away": str(away.get("point") or "0"),
            },
            "current_set": current_set,
            "completed_sets": completed,
        },
        "market_states": [
            {
                "market": "match_winner",
                "label": "Победа в матче",
                "state": f"{sets_home}:{sets_away} по сетам",
                "leader": "home"
                if sets_home > sets_away
                else "away"
                if sets_away > sets_home
                else None,
            },
            {
                "market": "set_winner",
                "label": f"Победа в {current_set}-м сете",
                "state": f"{games_home}:{games_away}",
                "leader": "home"
                if games_home > games_away
                else "away"
                if games_away > games_home
                else None,
            },
            {
                "market": "total_games",
                "label": "Тотал игр",
                "state": f"сыграно {total_games}",
                "leader": None,
            },
            {
                "market": "game_handicap",
                "label": "Фора по играм",
                "state": f"{games_home - games_away:+d}" if games_home != games_away else "0",
                "leader": None,
            },
        ],
    }


def _row(event: dict[str, Any]) -> dict[str, Any]:
    event_id = event.get("id")
    start = event.get("startTimestamp")
    start_at = ""
    if isinstance(start, (int, float)):
        start_at = datetime.fromtimestamp(int(start), timezone.utc).isoformat()
    elif isinstance(start, str) and start.strip().isdigit():
        start_at = datetime.fromtimestamp(int(start.strip()), timezone.utc).isoformat()
    score_state = _score_state(event)
    return {
        "event_id": event_id,
        "start_at": start_at,
        "home": _name(event.get("homeTeam") or {}),
        "away": _name(event.get("awayTeam") or {}),
        "score": score_state["score"],
        "market_states": score_state["market_states"],
        "status": str((event.get("status") or {}).get("description") or ""),
        "tournament": str((event.get("tournament") or {}).get("name") or ""),
        "url": f"https://www.sofascore.com/event/{event_id}",
        "source": "sofascore",
    }


def _load_live_events(sport: str, opener: Any) -> list[dict[str, Any]]:
    if str(sport).casefold() not in _SUPPORTED:
        return []
    url = f"{BASE_URL}/sport/{sport}/events/live"
    with opener(url, timeout=_TIMEOUT) as response:
        payload = json.loads(response.read().decode("utf-8"))
    events = payload.get("events") or []
    return [_row(event) for event in events if isinstance(event, dict)]


_NETWORK_ERRORS = (
    OSError,
    subprocess.TimeoutExpired,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
)


class _CurlResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self._payload


def _curl_opener(url: str, timeout: float = _TIMEOUT) -> _CurlResponse:
    seconds = str(max(1, int(timeout)))
    result = subprocess.run(
        ["curl", "--fail", "--silent", "--show-error", "--max-time", seconds, str(url)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=float(timeout) + 1,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or b"").decode("utf-8", "replace").strip()
        raise OSError(detail or "curl failed")
    return _CurlResponse(result.stdout)


def _load_with_fallback(sport: str, opener: Any) -> list[dict[str, Any]]:
    if opener is not None:
        return _load_live_events(sport, opener)
    try:
        return _load_live_events(sport, urlopen)
    except _NETWORK_ERRORS:
        return _load_live_events(sport, _curl_opener)


def fetch_live_events(sport: str, opener: Any = None) -> list[dict[str, Any]]:
    """Fetch live events, returning an empty list on any network/parse error."""
    try:
        return _load_with_fallback(sport, opener)
    except _NETWORK_ERRORS:
        logger.debug("sofascore: live fetch failed for sport=%s", sport, exc_info=True)
        return []


def _now_value(now: Any) -> float:
    if now is None:
        return time.monotonic()
    if callable(now):
        try:
            value: Any = now()
        except Exception:
            logger.debug("sofascore: now() callable failed", exc_info=True)
            return time.monotonic()
        if isinstance(value, (int, float, str)):
            try:
                return float(value)
            except (TypeError, ValueError):
                return time.monotonic()
        return time.monotonic()
    if isinstance(now, (int, float, str)):
        try:
            return float(now)
        except (TypeError, ValueError):
            return time.monotonic()
    return time.monotonic()


def _cached_rows(rows: list[dict[str, Any]], stale: bool) -> list[dict[str, Any]]:
    return [dict(row, _stale=stale) for row in rows]


def fetch_live_events_cached(
    sport: str,
    opener: Any = None,
    ttl_seconds: float = 30,
    max_fallback_age_seconds: float = 300,
    now: Any = None,
) -> list[dict[str, Any]]:
    """Fetch live events with a short TTL and a bounded last-good fallback."""
    key = str(sport).casefold()
    current = _now_value(now)
    ttl = max(0.0, float(ttl_seconds))
    max_fallback_age = max(0.0, float(max_fallback_age_seconds))
    cached = _LIVE_CACHE.get(key)
    if cached is not None and current - cached[0] < ttl:
        return _cached_rows(cached[1], False)
    try:
        rows = _load_with_fallback(sport, opener)
    except _NETWORK_ERRORS:
        logger.debug("sofascore: cached live fetch failed for sport=%s", sport, exc_info=True)
        if cached is not None and current - cached[0] <= ttl + max_fallback_age:
            return _cached_rows(cached[1], True)
        return []
    stored = _cached_rows(rows, False)
    _LIVE_CACHE[key] = (current, stored)
    return _cached_rows(stored, False)


class SofaScoreLiveProvider:
    """LiveProvider wrapper around SofaScore public live endpoint.

    Provenance/risk note: this uses SofaScore public endpoints; verify ToS and
    access policy before production reliance. It is not a bookmaker odds source.
    """

    name = "sofascore"

    def fetch_live(self, sport: str) -> list[dict[str, Any]]:
        return fetch_live_events_cached(sport)
