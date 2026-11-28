"""Shared candidate-signal selection for both BetDash CLI entry points."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from betdash.db.repository import Repository


def list_signals(
    repo: Repository, limit: int = 20, min_edge: float = 0.03
) -> list[dict[str, Any]]:
    """Return deduplicated model-vs-market edges, newest market observation first."""
    with repo.connection() as conn:
        rows = conn.execute(
            """
            SELECT p.prediction_id, p.event_uid, p.market, p.line, p.outcome,
                   p.model_prob, p.odds_decimal, p.clv
            FROM predictions p
            WHERE p.odds_decimal IS NOT NULL
              AND p.model_prob > 0
            ORDER BY p.observed_at DESC, p.model_prob DESC
            LIMIT 2000
            """
        ).fetchall()

    seen: set[tuple] = set()
    out: list[dict[str, Any]] = []
    for r in rows:
        key = (r["event_uid"], r["market"], r["line"], r["outcome"])
        if key in seen:
            continue
        seen.add(key)
        odds = float(r["odds_decimal"])
        if odds <= 1.0:
            continue
        implied = 1.0 / odds
        model_p = float(r["model_prob"])
        edge = model_p - implied
        if edge >= min_edge:
            out.append(
                {
                    "prediction_id": r["prediction_id"],
                    "event": r["event_uid"],
                    "market": r["market"],
                    "line": r["line"],
                    "outcome": r["outcome"],
                    "model_p": round(model_p, 4),
                    "market_implied": round(implied, 4),
                    "edge_pct": round(edge * 100, 2),
                    "odds": odds,
                    "clv": r["clv"],
                }
            )
        if len(out) >= limit:
            break
    return out
