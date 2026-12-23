"""Honest model edge against a de-vigged market probability."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from betdash.db.repository import Repository


@dataclass(frozen=True, slots=True)
class EdgeResult:
    status: str
    model_prob: float | None
    market_prob: float | None
    model_edge: float | None
    max_odds: float | None
    coverage: int
    freshness_sec: float | None


def model_edge(
    model_prob: float | None,
    implied_prob: float | None,
    market_prob: float | None,
    coverage: int,
    observed_at: datetime | None = None,
    *,
    now: datetime | None = None,
    max_age_sec: float = 21600.0,
    min_coverage: int = 1,
) -> EdgeResult:
    """Return model probability minus de-vigged market probability when trustworthy."""
    max_odds: float | None = None
    if implied_prob is not None:
        try:
            value = float(implied_prob)
        except (TypeError, ValueError):
            value = 0.0
        if math.isfinite(value) and value > 0:
            max_odds = 1.0 / value

    freshness_sec: float | None = None
    if observed_at is not None:
        reference = now or datetime.now(tz=observed_at.tzinfo)
        if reference.tzinfo is not None and observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=reference.tzinfo)
        elif reference.tzinfo is None and observed_at.tzinfo is not None:
            reference = reference.replace(tzinfo=observed_at.tzinfo)
        freshness_sec = (reference - observed_at).total_seconds()

    if model_prob is None or not math.isfinite(float(model_prob)):
        status = "no_model"
    elif market_prob is None or not math.isfinite(float(market_prob)):
        status = "no_market"
    elif coverage < min_coverage:
        status = "low_coverage"
    elif freshness_sec is None:
        status = "ok"
    elif freshness_sec >= max_age_sec:
        status = "stale"
    else:
        status = "ok"

    edge = None
    if status == "ok":
        model_value = float(model_prob) if model_prob is not None else 0.0
        market_value = float(market_prob) if market_prob is not None else 0.0
        edge = model_value - market_value
    return EdgeResult(
        status=status,
        model_prob=float(model_prob) if model_prob is not None else None,
        market_prob=float(market_prob) if market_prob is not None else None,
        model_edge=edge,
        max_odds=max_odds,
        coverage=coverage,
        freshness_sec=freshness_sec,
    )


def _parse_dt(value: object) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed


def prediction_edge_lookup(
    repo: Repository,
    *,
    event_uids: list[str] | tuple[str, ...] | None = None,
) -> dict[tuple[str, str, float | None, str], EdgeResult]:
    """Build the newest trustworthy edge per prediction market key.

    When ``event_uids`` is provided, only those events are scanned.
    """
    with repo.connection() as conn:
        if event_uids is None:
            rows = conn.execute(
                """
                SELECT event_uid, market, line, outcome, raw_model_prob, market_prob,
                       market_coverage, market_observed_at, odds_decimal
                FROM predictions
                WHERE raw_model_prob IS NOT NULL
                ORDER BY observed_at DESC, created_at DESC
                """
            ).fetchall()
        else:
            requested: list[str] = []
            seen: set[str] = set()
            for uid in event_uids:
                value = str(uid)
                if value in seen:
                    continue
                seen.add(value)
                requested.append(value)
            if not requested:
                return {}
            rows = []
            batch_size = 500
            for offset in range(0, len(requested), batch_size):
                chunk = requested[offset : offset + batch_size]
                placeholders = ", ".join("?" for _ in chunk)
                rows.extend(
                    conn.execute(
                        f"""
                        SELECT event_uid, market, line, outcome, raw_model_prob, market_prob,
                               market_coverage, market_observed_at, odds_decimal
                        FROM predictions
                        WHERE raw_model_prob IS NOT NULL AND event_uid IN ({placeholders})
                        ORDER BY observed_at DESC, created_at DESC
                        """,
                        chunk,
                    ).fetchall()
                )
    now = datetime.now(timezone.utc)
    out: dict[tuple[str, str, float | None, str], EdgeResult] = {}
    for r in rows:
        key = (r["event_uid"], r["market"], r["line"], r["outcome"])
        if key in out:
            continue
        odds = r["odds_decimal"]
        implied: float | None = None
        if odds is not None:
            try:
                value = float(odds)
            except (TypeError, ValueError):
                value = 0.0
            if math.isfinite(value) and value > 0:
                implied = 1.0 / value
        out[key] = model_edge(
            r["raw_model_prob"],
            implied,
            r["market_prob"],
            int(r["market_coverage"] or 0),
            _parse_dt(r["market_observed_at"]),
            now=now,
        )
    return out
