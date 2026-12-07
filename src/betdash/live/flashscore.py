"""Client for the local Flashscore sidecar API.

The sidecar wraps the public Flashscore feeds as plain GET/JSON endpoints
(``omkarcloud/flashscore-scraper``, MIT). It is expected to run on
``http://127.0.0.1:8000``; nothing here talks to flashscore.com directly.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from betdash.config import Settings

# The sidecar serves big detail pages (H2H runs into hundreds of KiB); this is
# only a guard against a runaway/misbehaving endpoint.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

_RETRYABLE = (httpx.TimeoutException, httpx.NetworkError)


class FlashscoreError(RuntimeError):
    """A failed sidecar call, normalized across HTTP/network/JSON errors."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _error_detail(body: bytes) -> str:
    try:
        payload = json.loads(body)
    except ValueError:
        payload = None
    if isinstance(payload, dict) and payload.get("error"):
        return str(payload["error"])
    text = body.decode("utf-8", "replace").strip()
    return text[:200] or "empty response"


def _dedupe_sections(payload: dict[str, Any]) -> dict[str, Any]:
    """Collapse the H2H feed's repeated sections (same title *and* content)."""
    sections = payload.get("sections")
    if not isinstance(sections, list):
        return payload
    unique: list[Any] = []
    seen: set[str] = set()
    for section in sections:
        key = json.dumps(section, sort_keys=True, ensure_ascii=False, default=str)
        if key in seen:
            continue
        seen.add(key)
        unique.append(section)
    if len(unique) == len(sections):
        return payload
    return {**payload, "sections": unique, "section_count": len(unique)}


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _name(value: Any) -> str | None:
    if isinstance(value, dict):
        name = value.get("name")
        return str(name) if name else None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def tennis_live_state(update: dict[str, Any]) -> dict[str, Any]:
    """Extract one live-updates entry into a compact tennis state.

    The diff feed only carries what changed, so ``players`` stays empty unless
    the entry itself includes participant names, and ``sets_won``/``sets`` may
    be missing on a bare row.
    """
    periods = [p for p in update.get("periods") or [] if isinstance(p, dict)]
    sets = [
        {"set": p.get("name"), "home": _as_int(p.get("home")), "away": _as_int(p.get("away"))}
        for p in periods
    ]
    current = sets[-1] if sets else {"home": None, "away": None}
    game = update.get("current_game")
    game = game if isinstance(game, dict) else {}
    return {
        "match_id": str(update.get("id") or ""),
        "players": {"home": _name(update.get("home")), "away": _name(update.get("away"))},
        "sets_won": {
            "home": _as_int(update.get("home_score")),
            "away": _as_int(update.get("away_score")),
        },
        "sets": sets,
        "games": {"home": current["home"], "away": current["away"]},
        "points": {
            "home": str(game.get("home_points") or "0"),
            "away": str(game.get("away_points") or "0"),
        },
        "serving": game.get("serving"),
    }


class FlashscoreClient:
    """Typed GET client for the Flashscore sidecar."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        client: httpx.Client | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = (base_url or Settings().flashscore_api_url).rstrip("/")
        self._client = client
        self._timeout = timeout

    # -- transport ---------------------------------------------------------

    def _fetch_once(
        self,
        client: httpx.Client,
        url: str,
        path: str,
        params: dict[str, Any] | None,
    ) -> tuple[int, bytes, str]:
        with client.stream("GET", url, params=params, timeout=self._timeout) as response:
            status = response.status_code
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise FlashscoreError(
                        f"{path} response exceeded {MAX_RESPONSE_BYTES} bytes", status=status
                    )
            return status, bytes(body), response.headers.get("content-type", "")

    def _fetch(
        self, client: httpx.Client, url: str, path: str, params: dict[str, Any] | None
    ) -> tuple[int, bytes, str]:
        last: Exception | None = None
        for _ in range(2):  # one retry on connection errors/timeouts
            try:
                return self._fetch_once(client, url, path, params)
            except _RETRYABLE as exc:
                last = exc
        raise FlashscoreError(f"{path} request failed: {type(last).__name__}: {last}") from last

    def _request(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        client = self._client
        owns_client = client is None
        if client is None:
            client = httpx.Client(timeout=self._timeout)
        try:
            try:
                status, body, content_type = self._fetch(
                    client, f"{self.base_url}{path}", path, params
                )
            except FlashscoreError:
                raise
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise FlashscoreError(
                    f"{path} request failed: {type(exc).__name__}: {exc}"
                ) from exc
        finally:
            if owns_client:
                client.close()
        if status >= 400:
            raise FlashscoreError(
                f"{path} returned HTTP {status}: {_error_detail(body)}", status=status
            )
        try:
            payload = json.loads(body)
        except ValueError as exc:
            raise FlashscoreError(
                f"{path} returned invalid JSON ({content_type or 'unknown content-type'})",
                status=status,
            ) from exc
        if not isinstance(payload, dict):
            raise FlashscoreError(
                f"{path} returned unexpected JSON {type(payload).__name__}", status=status
            )
        return payload

    # -- endpoints ---------------------------------------------------------

    def sports(self) -> dict[str, Any]:
        return self._request("/sports")

    def matches(self, sport: str = "tennis", day_offset: int = 0) -> dict[str, Any]:
        # The sidecar names the day offset parameter `day`.
        return self._request("/matches", {"sport": sport, "day": int(day_offset)})

    def live_matches(self, sport: str = "tennis") -> dict[str, Any]:
        return self._request("/matches/live", {"sport": sport})

    def live_updates(self, sport: str = "tennis") -> dict[str, Any]:
        return self._request("/matches/live-updates", {"sport": sport})

    def match_details(self, match_id: str) -> dict[str, Any]:
        return self._request("/matches/details", {"match": match_id})

    def match_statistics(self, match_id: str) -> dict[str, Any]:
        return self._request("/matches/statistics", {"match": match_id})

    def match_h2h(self, match_id: str) -> dict[str, Any]:
        return _dedupe_sections(self._request("/matches/h2h", {"match": match_id}))

    def match_point_by_point(self, match_id: str) -> dict[str, Any]:
        return self._request("/matches/point-by-point", {"match": match_id})

    def match_odds(self, match_id: str) -> dict[str, Any]:
        return self._request("/matches/odds", {"match": match_id})

    def match_summary(self, match_id: str) -> dict[str, Any]:
        return self._request("/matches/summary", {"match": match_id})

    def player_statistics(self, match_id: str) -> dict[str, Any]:
        return self._request("/matches/player-statistics", {"match": match_id})

    def search(self, query: str) -> dict[str, Any]:
        return self._request("/search", {"query": query})

    def rankings(self, sport: str = "tennis") -> dict[str, Any]:
        return self._request("/rankings", {"sport": sport})
