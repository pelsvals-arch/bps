"""Shared candidate-signal selection for both BetDash CLI entry points."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from betdash.analytics.edge import model_edge

if TYPE_CHECKING:
    from betdash.db.repository import Repository


def _observed_datetime(row: Any) -> datetime | None:
    raw = row["market_observed_at"] or row["observed_at"]
    if raw is None:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None


def list_signals(
    repo: Repository, limit: int = 20, min_edge: float = 0.03, *, read_only: bool = False
) -> list[dict[str, Any]]:
    """Return deduplicated model-vs-market edges, newest market observation first.

    ``read_only=True`` opens a schema-free read-only connection for callers
    (e.g. the MCP server) that must never mutate the database.
    """
    with repo.connection(ensure_schema=not read_only, read_only=read_only) as conn:
        rows = conn.execute(
            """
            SELECT p.prediction_id, p.event_uid, p.market, p.line, p.outcome,
                   p.model_prob, p.raw_model_prob, p.market_prob, p.market_coverage,
                   p.market_observed_at, p.odds_decimal, p.clv, p.observed_at
            FROM predictions p
            WHERE p.odds_decimal IS NOT NULL
              AND p.model_prob > 0
            ORDER BY p.observed_at DESC, p.model_prob DESC
            LIMIT 2000
            """
        ).fetchall()

    seen: set[tuple] = set()
    out: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    for r in rows:
        key = (r["event_uid"], r["market"], r["line"], r["outcome"])
        if key in seen:
            continue
        seen.add(key)
        odds = float(r["odds_decimal"])
        if odds <= 1.0:
            continue
        implied = 1.0 / odds
        raw_prob = r["raw_model_prob"]
        model_p = float(r["model_prob"])
        if raw_prob is not None and r["market_prob"] is not None:
            result = model_edge(
                float(raw_prob),
                implied,
                float(r["market_prob"]),
                int(r["market_coverage"] or 0),
                _observed_datetime(r),
                now=now,
            )
            edge = result.model_edge
            if result.status != "ok" or edge is None:
                continue
            status = result.status
            market_prob: float | None = result.market_prob
            coverage: int | None = result.coverage
            freshness = result.freshness_sec
            display_model = float(raw_prob)
        else:
            # Legacy rows predate market provenance: keep the historical
            # raw-inverse benchmark rather than silently dropping them.
            edge = model_p - implied
            status = "legacy_implied"
            market_prob = implied
            coverage = None
            freshness = None
            display_model = model_p
        if edge >= min_edge:
            out.append(
                {
                    "prediction_id": r["prediction_id"],
                    "event": r["event_uid"],
                    "market": r["market"],
                    "line": r["line"],
                    "outcome": r["outcome"],
                    "model_p": round(display_model, 4),
                    "market_implied": round(implied, 4),
                    "edge_pct": round(edge * 100, 2),
                    "odds": odds,
                    "clv": r["clv"],
                    "edge_status": status,
                    "model_prob": display_model,
                    "market_prob": market_prob,
                    "market_coverage": coverage,
                    "freshness_sec": freshness,
                }
            )
        if len(out) >= limit:
            break
    return out
