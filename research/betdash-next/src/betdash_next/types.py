"""Strict canonical match contracts for leakage-safe experiments."""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Iterable

REQUIRED = {
    "match_id", "match_start_at", "tour", "surface", "best_of",
    "player_1_id", "player_2_id", "winner_id",
}
ODDS = {"odds_p1", "odds_p2", "odds_observed_at"}


class DataContractError(ValueError):
    """Input data cannot support a reliable evaluation."""


def parse_time(value: str, field: str, row: int, precision: str = "exact") -> datetime:
    raw = str(value).strip()
    if precision == "date":
        try:
            if len(raw) != 10:
                raise ValueError("date precision requires YYYY-MM-DD")
            parsed_date = date.fromisoformat(raw)
        except ValueError as exc:
            raise DataContractError(
                f"row {row}: {field} must be YYYY-MM-DD for date precision"
            ) from exc
        return datetime.combine(parsed_date, datetime.min.time(), tzinfo=UTC)
    if precision != "exact":
        raise DataContractError(f"row {row}: time_precision must be exact or date")
    try:
        result = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DataContractError(f"row {row}: {field} must be ISO-8601 with timezone") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise DataContractError(f"row {row}: {field} must include a UTC offset")
    return result.astimezone(UTC)


def normalise_tour(value: str) -> str:
    value = " ".join(str(value).upper().replace("_", " ").replace("-", " ").split())
    if "CHALLENGER" in value or value == "CH":
        return "CHALLENGER"
    if value in {"ATP", "MEN"} or value.startswith("ATP "):
        return "ATP"
    if value in {"WTA", "WOMEN"} or value.startswith("WTA "):
        return "WTA"
    if "ITF" in value:
        return "ITF"
    return "OTHER"


def normalise_surface(value: str) -> str:
    value = str(value).strip().lower()
    aliases = {
        "hard court": "hard", "indoor hard": "hard", "outdoor hard": "hard",
        "red clay": "clay", "green clay": "clay", "lawn": "grass",
    }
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
    time_precision: str = "exact"

    @property
    def day(self) -> date:
        return self.start.astimezone(UTC).date()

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
    ordered = sorted(matches, key=lambda match: (match.start.astimezone(UTC), match.match_id))
    seen: set[str] = set()
    for match in ordered:
        if match.match_id in seen:
            raise DataContractError(f"duplicate match_id: {match.match_id}")
        seen.add(match.match_id)
        if (
            not match.match_id.strip()
            or not match.p1.strip()
            or not match.p2.strip()
            or match.p1 != match.p1.strip()
            or match.p2 != match.p2.strip()
            or match.match_id != match.match_id.strip()
            or match.p1 == match.p2
        ):
            raise DataContractError(f"{match.match_id}: invalid match or participant IDs")
        if match.winner not in {match.p1, match.p2}:
            raise DataContractError(f"{match.match_id}: winner is not a participant")
        if match.start.tzinfo is None or match.start.utcoffset() is None:
            raise DataContractError(f"{match.match_id}: match start must be timezone-aware")
        if match.time_precision not in {"exact", "date"}:
            raise DataContractError(f"{match.match_id}: invalid time_precision")
        if match.time_precision == "date" and match.start.astimezone(UTC).time() != datetime.min.time():
            raise DataContractError(f"{match.match_id}: date-only timestamp must be UTC midnight")
        if match.best_of not in {3, 5}:
            raise DataContractError(f"{match.match_id}: best_of must be 3 or 5")
        if match.tour not in {"ATP", "WTA", "CHALLENGER", "ITF", "OTHER"}:
            raise DataContractError(f"{match.match_id}: invalid tour")
        if match.surface not in {"hard", "clay", "grass", "carpet", "unknown"}:
            raise DataContractError(f"{match.match_id}: invalid surface")
        have_odds = (
            match.odds_p1 is not None or match.odds_p2 is not None or match.odds_at is not None
        )
        if match.time_precision == "date" and have_odds:
            raise DataContractError(
                f"{match.match_id}: date-only matches cannot carry market odds without exact timing"
            )
        if have_odds and None in (match.odds_p1, match.odds_p2, match.odds_at):
            raise DataContractError(
                f"{match.match_id}: odds and odds timestamp must be supplied together"
            )
        if have_odds:
            if not all(
                math.isfinite(float(odds)) and float(odds) > 1
                for odds in (match.odds_p1, match.odds_p2)
            ):
                raise DataContractError(
                    f"{match.match_id}: odds must be finite decimal odds above 1"
                )
            if match.odds_at.tzinfo is None or match.odds_at.utcoffset() is None:
                raise DataContractError(
                    f"{match.match_id}: odds timestamp must be timezone-aware"
                )
            if match.odds_at.astimezone(UTC) >= match.start.astimezone(UTC):
                raise DataContractError(
                    f"{match.match_id}: odds timestamp must precede match start"
                )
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
            raise DataContractError(
                "odds_p1, odds_p2 and odds_observed_at must appear together"
            )
        result = []
        for number, row in enumerate(reader, 2):
            try:
                precision = str(row.get("time_precision") or "exact").strip().lower()
                odds_values = [
                    str(row.get(key) or "").strip()
                    for key in ("odds_p1", "odds_p2", "odds_observed_at")
                ]
                if odds_cols and any(odds_values) and not all(odds_values):
                    raise DataContractError(f"row {number}: partial odds record")
                odds = (
                    (
                        float(odds_values[0]),
                        float(odds_values[1]),
                        parse_time(odds_values[2], "odds_observed_at", number),
                    )
                    if odds_cols and all(odds_values)
                    else (None, None, None)
                )
                result.append(
                    Match(
                        match_id=str(row.get("match_id") or "").strip(),
                        start=parse_time(
                            row.get("match_start_at", ""), "match_start_at", number, precision
                        ),
                        tour=normalise_tour(row.get("tour", "")),
                        surface=normalise_surface(row.get("surface", "")),
                        best_of=int(row.get("best_of", "")),
                        p1=str(row.get("player_1_id") or "").strip(),
                        p2=str(row.get("player_2_id") or "").strip(),
                        winner=str(row.get("winner_id") or "").strip(),
                        tournament_id=str(row.get("tournament_id") or "").strip() or None,
                        odds_p1=odds[0],
                        odds_p2=odds[1],
                        odds_at=odds[2],
                        time_precision=precision,
                    )
                )
            except (TypeError, ValueError) as exc:
                if isinstance(exc, DataContractError):
                    raise
                raise DataContractError(f"row {number}: invalid field value: {exc}") from exc
    return validate(result)
