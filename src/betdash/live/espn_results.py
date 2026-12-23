"""Recent tennis results from ESPN's public scoreboard feed.

The feed is used to train/evaluate on current matches instead of relying only
on the historical Sackmann archive. No API key is required.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.request import urlopen

from betdash.normalize.registry import normalize_name

logger = logging.getLogger(__name__)

BASE_URL = "https://site.api.espn.com/apis/site/v2/sports/tennis"
_TIMEOUT = 20


@dataclass(frozen=True, slots=True)
class RecentResult:
    event_uid: str
    start_at: datetime
    league: str
    participant_a: str  # winner
    participant_b: str  # loser
    score: str
    source: str = "espn"


def _as_dt(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _athlete_name(competitor: dict[str, Any]) -> str:
    athlete = competitor.get("athlete") or {}
    if not isinstance(athlete, dict):
        return ""
    return str(athlete.get("displayName") or athlete.get("fullName") or "").strip()


def _format_set_score(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0"
    return str(int(number)) if number.is_integer() else str(number)


def _score_from_linescores(winner: dict[str, Any], loser: dict[str, Any]) -> str:
    wsets = winner.get("linescores") or []
    lsets = loser.get("linescores") or []
    if not isinstance(wsets, list) or not isinstance(lsets, list) or not wsets:
        return ""
    parts = []
    for index, wset in enumerate(wsets):
        lset = lsets[index] if index < len(lsets) else {}
        wv = wset.get("value") if isinstance(wset, dict) else None
        lv = lset.get("value") if isinstance(lset, dict) else None
        if wv is None or lv is None:
            continue
        parts.append(f"{_format_set_score(wv)}-{_format_set_score(lv)}")
    return " ".join(parts)


def _score_from_notes(notes: Any) -> str:
    if not isinstance(notes, list):
        return ""
    for note in notes:
        text = str((note or {}).get("text") or "")
        match = re.search(r"\b\d+-\d+(?:\s+\d+-\d+)+(?:\s*\([^)]*\))?", text)
        if match:
            return match.group(0)
    return ""


def parse_scoreboard(payload: dict[str, Any], tour: str = "wta") -> list[RecentResult]:
    """Parse completed singles matches from an ESPN scoreboard response."""
    out: list[RecentResult] = []
    for tournament in payload.get("events") or []:
        if not isinstance(tournament, dict):
            continue
        tournament_name = str(tournament.get("name") or tournament.get("shortName") or "tennis")
        for grouping in tournament.get("groupings") or []:
            if not isinstance(grouping, dict):
                continue
            group = grouping.get("grouping") or {}
            slug = str(group.get("slug") or "").lower()
            if "double" in slug or "mixed" in slug or "team" in slug:
                continue
            league = f"{tournament_name} · {str(group.get('displayName') or tour)}"
            for competition in grouping.get("competitions") or []:
                if not isinstance(competition, dict):
                    continue
                status = (competition.get("status") or {}).get("type") or {}
                if not status.get("completed"):
                    continue
                competitors = [
                    c for c in (competition.get("competitors") or []) if isinstance(c, dict)
                ]
                winners = [c for c in competitors if c.get("winner") is True]
                losers = [c for c in competitors if c.get("winner") is not True]
                if len(winners) != 1 or len(losers) != 1:
                    continue
                winner_name = _athlete_name(winners[0])
                loser_name = _athlete_name(losers[0])
                if not winner_name or not loser_name:
                    continue
                if "tbd" in {winner_name.lower(), loser_name.lower()}:
                    continue
                comp_id = str(competition.get("id") or "").strip()
                if not comp_id:
                    continue
                start_at = _as_dt(competition.get("date") or competition.get("startDate"))
                if start_at is None:
                    continue
                score = _score_from_linescores(winners[0], losers[0]) or _score_from_notes(
                    competition.get("notes")
                )
                if not score:
                    continue
                out.append(
                    RecentResult(
                        event_uid=f"espn:{comp_id}",
                        start_at=start_at,
                        league=league,
                        participant_a=winner_name,
                        participant_b=loser_name,
                        score=score,
                    )
                )
    return out


def fetch_recent_results(
    days: int = 21, tours: tuple[str, ...] = ("atp", "wta"), *, today: datetime | None = None
) -> list[RecentResult]:
    """Fetch completed results from the last ``days`` days, de-duplicated."""
    end = (today or datetime.now(timezone.utc)).astimezone(timezone.utc)
    by_uid: dict[str, RecentResult] = {}
    for tour in tours:
        for offset in range(max(1, int(days))):
            day = (end - timedelta(days=offset)).strftime("%Y%m%d")
            url = f"{BASE_URL}/{tour}/scoreboard?dates={day}"
            try:
                with urlopen(url, timeout=_TIMEOUT) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                rows = parse_scoreboard(payload, tour=tour)
            except Exception as exc:
                logger.debug("espn: scoreboard fetch failed %s: %s", url, exc)
                continue
            for row in rows:
                by_uid[row.event_uid] = row
    return sorted(by_uid.values(), key=lambda r: (r.start_at, r.event_uid))


def store_results(repo: Any, rows: list[RecentResult]) -> dict[str, Any]:
    """Store recent results as canonical events + training results."""
    from betdash.normalize.models import CanonicalEvent
    from betdash.results.ingest import ResultRow

    report: dict[str, Any] = {"fetched": len(rows), "stored": 0, "duplicates": 0}
    for row in rows:
        p1 = f"name:{normalize_name(row.participant_a)}"
        p2 = f"name:{normalize_name(row.participant_b)}"
        event = CanonicalEvent(
            event_uid=row.event_uid,
            sport="tennis",
            league=row.league,
            participant_ids=tuple(sorted((p1, p2))),
            start_at=row.start_at,
            mapping_confidence=0.9,
        )
        repo.upsert_canonical_event(event)
        result = ResultRow(
            participant_a=row.participant_a,
            participant_b=row.participant_b,
            date=row.start_at.date().isoformat(),
            score=row.score,
            league=row.league,
            source=row.source,
        )
        if repo.save_result(event_uid=row.event_uid, result=result):
            report["stored"] += 1
        else:
            report["duplicates"] += 1
    return report


def ingest_recent_results(
    repo: Any,
    days: int = 21,
    tours: tuple[str, ...] = ("atp", "wta"),
    *,
    today: datetime | None = None,
) -> dict[str, Any]:
    """Store current ESPN results as canonical events + training results."""
    rows = fetch_recent_results(days=days, tours=tours, today=today)
    return store_results(repo, rows)
