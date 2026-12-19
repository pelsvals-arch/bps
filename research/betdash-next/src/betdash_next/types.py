"""Strict canonical match contracts for leakage-safe experiments."""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable

REQUIRED = {"match_id", "match_start_at", "tour", "surface", "best_of",
            "player_1_id", "player_2_id", "winner_id"}
ODDS = {"odds_p1", "odds_p2", "odds_observed_at"}


class DataContractError(ValueError):
    """Input data cannot support a reliable evaluation."""


def parse_time(value: str, field: str, row: int) -> datetime:
    try:
        result = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise DataContractError(f"row {row}: {field} must be ISO-8601 with timezone") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise DataContractError(f"row {row}: {field} must include a UTC offset")
    return result.astimezone(timezone.utc)


def normalise_tour(value: str) -> str:
    value = " ".join(str(value).upper().replace("_", " ").replace("-", " ").split())
    if value in {"ATP", "MEN"}:
        return "ATP"
    if value in {"WTA", "WOMEN"}:
        return "WTA"
    if "CHALLENGER" in value:
        return "CHALLENGER"
    if value == "ITF" or value.startswith("ITF ") or value.endswith(" ITF"):
        return "ITF"
    return "OTHER"


def normalise_surface(value: str) -> str:
    value = str(value).strip().lower()
    aliases = {"hard court": "hard", "indoor hard": "hard", "outdoor hard": "hard",
               "red clay": "clay", "green clay": "clay", "lawn": "grass"}
    value = aliases.get(value, value)
    return value if value in {"hard", "clay", "grass", "carpet"} else "unknown"


@dataclass(frozen=True, slots=True)
class Match:
    match_id: str
    start: datetime
    tour: str
    surface: str
    best_of: int
    p1: str
    p2: str
    winner: str
    tournament_id: str | None = None
    odds_p1: float | None = None
    odds_p2: float | None = None
    odds_at: datetime | None = None

    @property
    def day(self) -> date:
        return self.start.astimezone(timezone.utc).date()

    @property
    def actual(self) -> int:
        return int(self.winner == self.p1)

    @property
    def market_p1(self) -> float | None:
        if self.odds_p1 is None or self.odds_p2 is None:
            return None
        q1, q2 = 1 / self.odds_p1, 1 / self.odds_p2
        return q1 / (q1 + q2)


@dataclass(frozen=True, slots=True)
class FeatureRow:
    match: Match
    x: dict[str, float | str]

    @property
    def y(self) -> int:
        return self.match.actual


def validate(matches: Iterable[Match]) -> list[Match]:
    ordered = sorted(matches, key=lambda m: (m.start.astimezone(timezone.utc), m.match_id))
    seen: set[str] = set()
    for m in ordered:
        if m.match_id in seen:
            raise DataContractError(f"duplicate match_id: {m.match_id}")
        seen.add(m.match_id)
        if not m.match_id or not m.p1 or not m.p2 or m.p1 == m.p2:
            raise DataContractError(f"{m.match_id}: invalid match or participant IDs")
        if m.winner not in {m.p1, m.p2}:
            raise DataContractError(f"{m.match_id}: winner is not a participant")
        if m.start.tzinfo is None or m.start.utcoffset() is None:
            raise DataContractError(f"{m.match_id}: match start must be timezone-aware")
        if m.best_of not in {3, 5}:
            raise DataContractError(f"{m.match_id}: best_of must be 3 or 5")
        if m.tour not in {"ATP", "WTA", "CHALLENGER", "ITF", "OTHER"}:
            raise DataContractError(f"{m.match_id}: invalid tour")
        if m.surface not in {"hard", "clay", "grass", "carpet", "unknown"}:
            raise DataContractError(f"{m.match_id}: invalid surface")
        have_odds = m.odds_p1 is not None or m.odds_p2 is not None or m.odds_at is not None
        if have_odds and None in (m.odds_p1, m.odds_p2, m.odds_at):
            raise DataContractError(f"{m.match_id}: odds and odds timestamp must be supplied together")
        if have_odds:
            if not all(math.isfinite(float(o)) and float(o) > 1 for o in (m.odds_p1, m.odds_p2)):
                raise DataContractError(f"{m.match_id}: odds must be finite decimal odds above 1")
            if m.odds_at.tzinfo is None or m.odds_at.utcoffset() is None:
                raise DataContractError(f"{m.match_id}: odds timestamp must be timezone-aware")
            if m.odds_at.astimezone(timezone.utc) >= m.start.astimezone(timezone.utc):
                raise DataContractError(f"{m.match_id}: odds timestamp must precede match start")
    return ordered


def load_csv(path: str | Path) -> list[Match]:
    source = Path(path)
    with source.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = set(reader.fieldnames or [])
        missing = REQUIRED - columns
        if missing:
            raise DataContractError(f"missing columns: {', '.join(sorted(missing))}")
        odds_cols = columns & ODDS
        if odds_cols and odds_cols != ODDS:
            raise DataContractError("odds_p1, odds_p2 and odds_observed_at must appear together")
        result = []
        for n, row in enumerate(reader, 2):
            try:
                odds_values = [str(row.get(k) or "").strip() for k in ("odds_p1", "odds_p2", "odds_observed_at")]
                if odds_cols and any(odds_values) and not all(odds_values):
                    raise DataContractError(f"row {n}: partial odds record")
                odds = (float(odds_values[0]), float(odds_values[1]),
                        parse_time(odds_values[2], "odds_observed_at", n)) if odds_cols and all(odds_values) else (None, None, None)
                result.append(Match(
                    match_id=str(row.get("match_id") or "").strip(),
                    start=parse_time(row.get("match_start_at", ""), "match_start_at", n),
                    tour=normalise_tour(row.get("tour", "")),
                    surface=normalise_surface(row.get("surface", "")),
                    best_of=int(row.get("best_of", "")),
                    p1=str(row.get("player_1_id") or "").strip(),
                    p2=str(row.get("player_2_id") or "").strip(),
                    winner=str(row.get("winner_id") or "").strip(),
                    tournament_id=str(row.get("tournament_id") or "").strip() or None,
                    odds_p1=odds[0], odds_p2=odds[1], odds_at=odds[2],
                ))
            except (TypeError, ValueError) as exc:
                if isinstance(exc, DataContractError):
                    raise
                raise DataContractError(f"row {n}: invalid field value: {exc}") from exc
    return validate(result)
