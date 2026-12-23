"""CLV: did the model get a better price than the market at close?"""

from __future__ import annotations

import logging
import math
import statistics
from datetime import datetime, timedelta, timezone

from betdash.db.repository import Repository

logger = logging.getLogger(__name__)


def _safe_odds(v):
    try:
        f = float(v)
        return f if math.isfinite(f) and f > 1.0 else None
    except (TypeError, ValueError):
        return None


def compute_clv(decision_odds, closing_odds):
    d = _safe_odds(decision_odds)
    c = _safe_odds(closing_odds)
    if d is None or c is None:
        return None
    return (1.0 / c) / (1.0 / d) - 1.0


def clv_split(
    decision_odds,
    *,
    fair_prob_at_decision: float | None = None,
    fair_prob_at_close: float | None = None,
    closing_odds=None,
):
    """Split CLV into edge taken vs market movement.

    Returns a dict with:
    - clv: total CLV against closing fair probability/odds
    - margin: edge captured at decision vs fair prob at decision
    - movement: market movement from decision fair prob to close fair prob

    Relationship (when all parts present):
        1 + clv ~= (1 + margin) * (1 + movement)

    This is a research/diagnostic metric; missing inputs yield None fields.
    """
    d = _safe_odds(decision_odds)
    c = _safe_odds(closing_odds)
    p_dec = None
    p_close = None
    try:
        if fair_prob_at_decision is not None:
            p_dec = float(fair_prob_at_decision)
            if not (math.isfinite(p_dec) and 0.0 < p_dec < 1.0):
                p_dec = None
    except (TypeError, ValueError):
        p_dec = None
    try:
        if fair_prob_at_close is not None:
            p_close = float(fair_prob_at_close)
            if not (math.isfinite(p_close) and 0.0 < p_close < 1.0):
                p_close = None
    except (TypeError, ValueError):
        p_close = None

    total = None
    if d is not None and p_close is not None:
        total = d * p_close - 1.0
    elif d is not None and c is not None:
        total = compute_clv(d, c)

    margin = (d * p_dec - 1.0) if (d is not None and p_dec is not None) else None
    movement = ((p_close / p_dec) - 1.0) if (p_dec is not None and p_close is not None) else None
    return {"clv": total, "margin": margin, "movement": movement}


_CLV_WRITE_CHUNK = 1000


def backfill_clv(repo: Repository, *, chunk_size: int = _CLV_WRITE_CHUNK) -> int:
    """Fill closing odds/CLV for predictions whose closing line changed.

    Only predictions with a missing CLV or a different stored closing price are
    candidates, and updates are committed in chunks. Keeping each transaction
    short means the collector and trainer wait seconds instead of minutes for
    SQLite's single write lock.
    """
    with repo.connection() as conn:
        rows = conn.execute("""
            SELECT p.prediction_id,p.odds_decimal,p.closing_odds,
                   c.odds_closing
            FROM predictions p
            LEFT JOIN closing_lines c
              ON c.event_uid=p.event_uid AND c.market=p.market
             AND (c.line=p.line OR (c.line IS NULL AND p.line IS NULL))
             AND c.outcome=p.outcome
            WHERE p.odds_decimal IS NOT NULL
              AND (p.clv IS NULL OR p.closing_odds IS NOT c.odds_closing)
        """).fetchall()
    updates = [
        (row["odds_closing"], clv, row["prediction_id"])
        for row in rows
        if (clv := compute_clv(row["odds_decimal"], row["odds_closing"])) is not None
    ]
    step = max(1, int(chunk_size))
    for start in range(0, len(updates), step):
        with repo.connection() as conn:
            conn.executemany(
                "UPDATE predictions SET closing_odds=?, clv=? WHERE prediction_id=?",
                updates[start : start + step],
            )
            conn.commit()
    logger.info("Backfilled CLV for %d predictions", len(updates))
    return len(updates)


def _pct(values, p):
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(round(p * (len(s) - 1)))))
    return s[k]


def _agg(values):
    if not values:
        return {
            "n": 0,
            "mean": None,
            "median": None,
            "pos_pct": None,
            "p10": None,
            "p90": None,
            "trimmed_mean": None,
            "outlier_pct": None,
        }
    s = sorted(values)
    trim = int(len(s) * 0.05)
    trimmed = s[trim:-trim] if trim else s
    return {
        "n": len(values),
        "mean": statistics.mean(values),
        "median": statistics.median(values),
        "pos_pct": sum(1 for x in values if x > 0) / len(values),
        "p10": _pct(values, 0.10),
        "p90": _pct(values, 0.90),
        "trimmed_mean": statistics.mean(trimmed) if trimmed else None,
        "outlier_pct": sum(1 for x in values if abs(x) > 1.0) / len(values),
    }


def clv_report(repo: Repository, min_samples: int = 20, days: int | None = None):
    query = """
        SELECT p.market,p.odds_decimal,p.clv
        FROM predictions p
        WHERE p.clv IS NOT NULL
    """
    params: tuple[object, ...] = ()
    if days is not None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))).isoformat()
        query += " AND julianday(p.observed_at) >= julianday(?)"
        params = (cutoff,)
    with repo.connection() as conn:
        rows = conn.execute(query, params).fetchall()

    def bucket(odds):
        if odds < 1.5:
            return "1.01-1.50"
        if odds < 2.0:
            return "1.50-2.00"
        if odds < 3.0:
            return "2.00-3.00"
        if odds < 5.0:
            return "3.00-5.00"
        return "5.00+"

    all_clv = []
    by_market = {}
    by_bucket = {}
    for row in rows:
        # The query already filters on p.clv IS NOT NULL.
        v = float(row["clv"])
        all_clv.append(v)
        by_market.setdefault(str(row["market"] or "?"), []).append(v)
        odds = _safe_odds(row["odds_decimal"])
        if odds is not None:
            by_bucket.setdefault(bucket(odds), []).append(v)
    return {
        "overall": _agg(all_clv),
        "by_market": {k: _agg(v) for k, v in by_market.items() if len(v) >= min_samples},
        "by_odds_bucket": {k: _agg(v) for k, v in by_bucket.items() if len(v) >= min_samples},
    }
