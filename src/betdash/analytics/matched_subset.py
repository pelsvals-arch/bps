"""Build an honest matched pre-match subset for betting-training diagnostics."""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from betdash.markets.de_vig import is_sane_book


def _to_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except TypeError, ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def build_matched_subset(repo: Any, *, holdout_days: int = 60) -> dict[str, Any]:
    """Return only settled, linked, pre-match match-winner pairs meeting quality guards."""
    excluded: dict[str, int] = defaultdict(int)
    rows: list[dict[str, Any]] = []
    cutoff = datetime.now(UTC)
    holdout_cutoff = cutoff
    if holdout_days > 0:
        holdout_cutoff = cutoff - timedelta(days=holdout_days)

    try:
        from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes

        backfill_prediction_outcomes(repo)
    except Exception:
        pass

    with repo.connection(read_only=True) as conn:
        query = """
            SELECT p.prediction_id, p.event_uid, p.market, p.outcome, p.model_prob,
                   p.odds_decimal, p.market_prob, p.market_coverage, p.clv,
                   p.observed_at, p.event_start_at,
                   c.participant_ids,
                   po.actual, po.clv AS settled_clv,
                   COUNT(l.result_event_uid) AS link_count,
                   MIN(l.confidence) AS link_confidence,
                   MAX(l.result_event_uid) AS result_event_uid,
                   r.participant_a, r.participant_b, r.score
            FROM predictions p
            JOIN canonical_events c ON c.event_uid = p.event_uid
            LEFT JOIN prediction_result_links l
              ON l.prediction_event_uid = p.event_uid
            LEFT JOIN prediction_outcomes po
              ON po.prediction_id = p.prediction_id
            LEFT JOIN results r
              ON r.event_uid = l.result_event_uid
            WHERE p.market = 'match_winner'
              AND p.outcome IN ('p1', 'p2')
              AND c.start_at IS NOT NULL
            GROUP BY p.prediction_id
            ORDER BY p.event_start_at DESC, p.event_uid, p.outcome
        """
        predictions = conn.execute(query).fetchall()

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for prediction in predictions:
        row = dict(prediction)
        grouped[str(row["event_uid"])].append(row)

    holdout_start: datetime | None = None

    for event_uid, pair in grouped.items():
        sides = {str(row["outcome"]): row for row in pair}
        if set(sides) != {"p1", "p2"}:
            excluded["incomplete_pair"] += 1
            continue

        p1 = sides["p1"]
        p2 = sides["p2"]
        link_count = int(p1["link_count"] or 0)
        if link_count == 0:
            excluded["no_result_link"] += 1
            continue
        if link_count != 1 or int(p2["link_count"] or 0) != 1:
            excluded["ambiguous_link"] += 1
            continue
        if float(p1["link_confidence"] or 0.0) <= 0.0:
            excluded["no_result_link"] += 1
            continue
        if p1["result_event_uid"] != p2["result_event_uid"]:
            excluded["ambiguous_link"] += 1
            continue

        start = _to_dt(p1["event_start_at"])
        if start is None:
            excluded["invalid_start"] += 1
            continue
        observed_ok = True
        for side in (p1, p2):
            observed = _to_dt(side["observed_at"])
            if observed is None or observed >= start:
                excluded["not_pre_match"] += 1
                observed_ok = False
                break
        if not observed_ok:
            continue
        if start < holdout_cutoff:
            excluded["outside_holdout"] += 1
            continue

        # The local settlement pipeline owns actual values; require both sides settled.
        if p1["actual"] not in (0, 1) or p2["actual"] not in (0, 1):
            excluded["no_result"] += 1
            continue
        score = p1["score"]
        if not p1["participant_a"] or not p1["participant_b"] or not score:
            excluded["no_result"] += 1
            continue

        odds = []
        models = []
        coverage = []
        for side in (p1, p2):
            try:
                odds.append(float(side["odds_decimal"]))
                models.append(float(side["model_prob"]))
                coverage.append(int(side["market_coverage"] or 0))
            except TypeError, ValueError:
                odds = []
                break
        if len(odds) != 2:
            excluded["invalid_probability_or_odds"] += 1
            continue
        if any(not math.isfinite(x) or x <= 1.0 for x in odds):
            excluded["invalid_probability_or_odds"] += 1
            continue
        if any(not math.isfinite(x) or not 0.0 < x < 1.0 for x in models):
            excluded["invalid_probability_or_odds"] += 1
            continue
        if min(coverage) < 2:
            excluded["market_coverage_below_2"] += 1
            continue
        if not is_sane_book(odds):
            excluded["implausible_market"] += 1
            continue

        if start > cutoff:
            excluded["future_leakage"] += 1
            continue

        if holdout_start is None:
            holdout_start = start

        for side in (p1, p2):
            row = dict(side)
            row["event_start_dt"] = start
            row["clv"] = side["settled_clv"] if side["settled_clv"] is not None else side["clv"]
            rows.append(row)

    rows.sort(key=lambda r: (str(r["event_start_at"]), str(r["event_uid"]), str(r["outcome"])))

    return {
        "rows": rows,
        "matched_matches": len({str(r["event_uid"]) for r in rows}),
        "matched_pairs": len(rows),
        "excluded_by_reason": dict(sorted(excluded.items())),
        "holdout_start_at": holdout_start.isoformat() if holdout_start is not None else None,
    }
