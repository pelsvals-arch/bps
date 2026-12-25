"""Score stored predictions against settled results."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import UTC, datetime
from typing import Any

from betdash.analytics.prediction_links import _canonical_key, _resolver_for
from betdash.tennis.markets import resolve_tennis_market
from betdash.tennis.score import parse_tennis_score, winner_side_with_source_fallback

_LINE_MARKETS = {"total_games", "game_handicap"}

_PROB_EPS = 1e-12
# Settle in short transactions so the hourly backfill does not hold SQLite's
# write lock for the whole table while the collector and trainer try to write.
_OUTCOME_COMMIT_CHUNK = 500


def _norm_pid(value: str) -> str:
    return _canonical_key(value)


def _resolved_pid(value: str, resolver: Any, cache: dict[str, str]) -> str:
    key = _norm_pid(value)
    if not key or resolver is None:
        return key
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        resolved = resolver.resolve(key)
    except Exception:
        resolved = None
    out = _norm_pid(resolved.canonical_name) if resolved is not None else key
    cache[key] = out
    return out


def _participant_side(
    participants: list[str],
    result: sqlite3.Row,
    resolver: Any = None,
    cache: dict[str, str] | None = None,
) -> str | None:
    """Return the canonical p1/p2 side matching result participant_a."""
    if len(participants) != 2 or not result["participant_a"]:
        return None
    raw_a = _norm_pid(str(result["participant_a"]))
    raw_b = _norm_pid(str(result["participant_b"] or ""))
    name_cache = cache if cache is not None else {}
    # Preserve original participant order: participants[0] is canonical p1.
    canonical_raw = [_norm_pid(p) for p in participants]
    if sorted((raw_a, raw_b)) == sorted(canonical_raw):
        if raw_a == canonical_raw[0] and raw_a != canonical_raw[1]:
            return "p1"
        if raw_a == canonical_raw[1] and raw_a != canonical_raw[0]:
            return "p2"
        return None
    # Results often arrive under Latin names while canonical events keep
    # the bookmaker (Cyrillic) spelling, so compare through the resolver.
    if resolver is None:
        return None
    canonical_resolved = [_resolved_pid(p, resolver, name_cache) for p in canonical_raw]
    raw_a_r = _resolved_pid(raw_a, resolver, name_cache)
    raw_b_r = _resolved_pid(raw_b, resolver, name_cache)
    if sorted((raw_a_r, raw_b_r)) != sorted(canonical_resolved):
        return None
    if raw_a_r == canonical_resolved[0] and raw_a_r != canonical_resolved[1]:
        return "p1"
    if raw_a_r == canonical_resolved[1] and raw_a_r != canonical_resolved[0]:
        return "p2"
    return None


def _outcome(
    participants: list[str],
    result: sqlite3.Row,
    resolver: Any = None,
    cache: dict[str, str] | None = None,
) -> str | None:
    side = _participant_side(participants, result, resolver, cache)
    if side is None:
        return None
    try:
        comment = str(result["comment"] or "")
    except (IndexError, KeyError):
        comment = ""
    try:
        source = str(result["source"] or "")
    except (IndexError, KeyError):
        source = ""
    winner_side = winner_side_with_source_fallback(str(result["score"] or ""), comment, source)
    if winner_side not in {"left", "right"}:
        return None
    if winner_side == "left":
        return side
    return "p2" if side == "p1" else "p1"


def _line_actual(
    market: str,
    line: Any,
    outcome: str,
    result: sqlite3.Row,
    side: str,
) -> int | None:
    """Settle a total/handicap line from a reliable completed score."""
    if market not in _LINE_MARKETS or outcome not in {"over", "under", "p1", "p2"}:
        return None
    try:
        line_value = float(line)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(line_value):
        return None
    try:
        comment = str(result["comment"] or "")
    except (IndexError, KeyError):
        comment = ""
    score = parse_tennis_score(str(result["score"] or ""), comment)
    if score is None or not score.totals_reliable:
        # Retirements, walkovers and match tiebreaks do not provide reliable
        # game totals or margins.
        return None
    value = resolve_tennis_market(market, line_value, outcome, score, side)
    if value not in {0.0, 1.0}:
        # A push (0.5) cannot be scored as a binary outcome; leave it unsettled.
        return None
    return int(value)


def _safe_prob(value: Any) -> float | None:
    try:
        p = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(p):
        return None
    return min(1.0 - _PROB_EPS, max(_PROB_EPS, p))


def _line_failure_reason(
    market: str,
    line: Any,
    outcome: str,
    result: sqlite3.Row,
    side: str,
) -> str:
    """Name why ``_line_actual`` returned ``None`` for a line market."""
    try:
        line_value = float(line)
    except (TypeError, ValueError):
        return "invalid_line"
    if not math.isfinite(line_value):
        return "invalid_line"
    try:
        comment = str(result["comment"] or "")
    except (IndexError, KeyError):
        comment = ""
    score = parse_tennis_score(str(result["score"] or ""), comment)
    if score is None or not score.totals_reliable:
        return "unreliable_score"
    value = resolve_tennis_market(market, line_value, outcome, score, side)
    if value not in {0.0, 1.0}:
        return "push"
    return "unknown_line_failure"  # pragma: no cover - kept for defensive clarity


def _record_skip(report: dict[str, Any], reason: str, market: str) -> None:
    report["skipped"] += 1
    by_reason = report["skipped_by_reason"]
    by_market = report["skipped_by_market"]
    by_reason[reason] = int(by_reason.get(reason, 0)) + 1
    by_market[market] = int(by_market.get(market, 0)) + 1


def backfill_prediction_outcomes(repo: Any) -> dict[str, Any]:
    """Write one outcome row per settled settled-able prediction.

    ``skipped_by_reason`` and ``skipped_by_market`` explain every row that did
    not settle, so missing coverage is a data problem with a name instead of a
    single opaque counter.
    """
    report: dict[str, Any] = {
        "settled": 0,
        "skipped": 0,
        "skipped_by_reason": {},
        "skipped_by_market": {},
    }
    with repo.connection() as connection:
        rows = connection.execute(
            """
            SELECT p.prediction_id, p.event_uid, p.market, p.outcome, p.line,
                   p.model_prob, p.odds_decimal, p.clv, c.participant_ids,
                   r.participant_a, r.participant_b, r.score, r.league,
                   r.source, r.comment
            FROM predictions p
            JOIN canonical_events c ON c.event_uid = p.event_uid
            LEFT JOIN results r ON r.rowid = (
                SELECT MAX(r2.rowid) FROM results r2
                WHERE r2.event_uid = p.event_uid
                   OR r2.event_uid IN (
                       SELECT l.result_event_uid FROM prediction_result_links l
                       WHERE l.prediction_event_uid = p.event_uid
                   )
            )
            WHERE p.outcome IN ('p1', 'p2', 'over', 'under')
            """
        ).fetchall()
        resolver: Any = None
        name_cache: dict[str, str] = {}
        for row in rows:
            market = str(row["market"])
            actual: int | None = None
            p: float | None = None
            reason: str | None = None
            try:
                participants = json.loads(row["participant_ids"])
                if not isinstance(participants, list):
                    raise ValueError("participant_ids must be a list")
                if (
                    market == "match_winner"
                    and row["outcome"] not in {"p1", "p2"}
                    or market != "match_winner"
                    and market not in _LINE_MARKETS
                ):
                    reason = "unsupported_market"
                elif row["participant_a"] is None:
                    reason = "no_result"
                elif market == "match_winner":
                    winner = _outcome(participants, row)
                    if winner is None and resolver is None:
                        resolver = _resolver_for(repo)
                    if winner is None and resolver is not None:
                        winner = _outcome(participants, row, resolver, name_cache)
                    if winner is None:
                        reason = (
                            "pair_mismatch"
                            if _participant_side(participants, row, resolver, name_cache) is None
                            else "unknown_winner"
                        )
                    else:
                        actual = 1 if row["outcome"] == winner else 0
                else:
                    side = _participant_side(participants, row)
                    if side is None and resolver is None:
                        resolver = _resolver_for(repo)
                    if side is None and resolver is not None:
                        side = _participant_side(participants, row, resolver, name_cache)
                    if side is None:
                        reason = "pair_mismatch"
                    else:
                        actual = _line_actual(market, row["line"], row["outcome"], row, side)
                        if actual is None:
                            reason = _line_failure_reason(
                                market, row["line"], row["outcome"], row, side
                            )
                p = _safe_prob(row["model_prob"])
            except (TypeError, ValueError, json.JSONDecodeError):
                actual, p, reason = None, None, "bad_participants"
            if actual is not None and p is None:
                reason = "invalid_probability"
            if actual is None or p is None:
                _record_skip(report, reason or "unknown", market)
                continue
            clv = row["clv"]
            connection.execute(
                """
                INSERT INTO prediction_outcomes (
                    prediction_id, event_uid, market, outcome, model_prob, odds_decimal,
                    actual, brier, log_loss, clv, settled_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(prediction_id) DO UPDATE SET
                    actual = excluded.actual, brier = excluded.brier,
                    log_loss = excluded.log_loss, clv = excluded.clv,
                    settled_at = excluded.settled_at
                """,
                (
                    row["prediction_id"],
                    row["event_uid"],
                    row["market"],
                    row["outcome"],
                    p,
                    row["odds_decimal"],
                    actual,
                    (p - actual) ** 2,
                    -(math.log(p) if actual else math.log(1.0 - p)),
                    clv,
                    datetime.now(UTC).isoformat(timespec="microseconds"),
                ),
            )
            connection.execute(
                "UPDATE predictions SET actual_outcome = ?, settled_at = COALESCE(settled_at, ?) WHERE prediction_id = ?",
                (
                    actual,
                    datetime.now(UTC).isoformat(timespec="microseconds"),
                    row["prediction_id"],
                ),
            )
            report["settled"] += 1
            if report["settled"] % _OUTCOME_COMMIT_CHUNK == 0:
                connection.commit()
    return report


def prediction_outcomes(repo: Any) -> list[dict[str, Any]]:
    with repo.connection() as connection:
        rows = connection.execute(
            """
            SELECT
                o.*,
                COALESCE(p.event_start_at, c.start_at) AS event_start_at,
                p.raw_model_prob,
                p.market_prob AS prediction_market_prob,
                p.market_coverage,
                p.closing_odds
            FROM prediction_outcomes o
            LEFT JOIN predictions p ON p.prediction_id = o.prediction_id
            LEFT JOIN canonical_events c ON c.event_uid = o.event_uid
            ORDER BY o.event_uid, o.prediction_id
            """
        ).fetchall()
    return [dict(row) for row in rows]
