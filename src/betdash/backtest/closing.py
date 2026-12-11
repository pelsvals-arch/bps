"""Build closing_lines from odds_snapshots.

Definition of "closing line":
    For each (event, market, line, outcome), the MAX decimal odds across all
    bookmakers observed in the window [start_at - close_window, start_at).

Why max and not last:
    predictions.odds_decimal is "best price across books at decision time"
    (see Trainer._generate_predictions). Comparing best-at-decision with
    last-at-close would produce a positive bias by construction. Using max
    on both sides makes CLV apples-to-apples.

Why the aggregation runs in SQL:
    ``odds_snapshots`` grows without bound (13M+ rows in production). Pulling
    every row into Python cost multiple GiB of RSS and pushed the 24/7 worker
    past its 4G cgroup limit. SQLite ranks the rows in its own temp storage,
    so the process keeps a flat, tiny memory footprint.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from betdash.db.repository import Repository

logger = logging.getLogger(__name__)

# Eligibility mirrors the previous Python implementation exactly:
#   * canonical events joined by event_uid (unparseable start_at drops out)
#   * only pre-match snapshots (is_live = 0) observed strictly before start_at
#   * observed no earlier than the fallback window (default 24h) before start
#   * finite odds strictly above 1.0. SQLite has no isfinite(); +inf compares
#     greater than every finite double, so ``< 1e308`` excludes it, and NaN is
#     stored as NULL, which fails ``> 1.0``.
# ``is_primary`` marks the narrower close window, which always wins.
_ELIGIBLE = """
WITH eligible AS (
    SELECT s.event_uid AS event_uid,
           s.market AS market,
           s.line AS line,
           s.outcome AS outcome,
           COALESCE(s.bookmaker, 'None') AS bookmaker,
           s.odds_decimal AS odds_closing,
           s.observed_at AS captured_at,
           s.id AS row_id,
           CASE
               WHEN julianday(s.observed_at) >=
                    julianday(c.start_at) - (:close_minutes / 1440.0)
               THEN 1 ELSE 0
           END AS is_primary
    FROM canonical_events c
    JOIN odds_snapshots s ON s.event_uid = c.event_uid
    WHERE s.is_live = 0
      AND s.odds_decimal > 1.0
      AND s.odds_decimal < 1e308
      AND julianday(s.observed_at) < julianday(c.start_at)
      AND julianday(s.observed_at) >= julianday(c.start_at) - (:fallback_hours / 24.0)
),
ranked AS (
    SELECT *,
           ROW_NUMBER() OVER (
               PARTITION BY event_uid, market, line, outcome, is_primary
               ORDER BY odds_closing DESC, captured_at, row_id
           ) AS rn_event,
           ROW_NUMBER() OVER (
               PARTITION BY event_uid, market, line, outcome, bookmaker, is_primary
               ORDER BY odds_closing DESC, captured_at, row_id
           ) AS rn_book
    FROM eligible
)
"""

# One pass over the snapshots keeps both the per-key and the per-book winners;
# everything after that touches only ~360k rows in SQLite temp storage.
_STAGE = (
    _ELIGIBLE
    + """
INSERT INTO closing_ranked(
    event_uid, market, line, outcome, bookmaker, odds_closing, captured_at,
    is_primary, rn_event, rn_book
)
SELECT event_uid, market, line, outcome, bookmaker, odds_closing, captured_at,
       is_primary, rn_event, rn_book
FROM ranked
WHERE rn_event = 1 OR rn_book = 1
"""
)

_CLOSING_ROWS = """
INSERT INTO closing_lines(
    event_uid, market, line, outcome, odds_closing, bookmaker, captured_at
)
SELECT event_uid, market, line, outcome, odds_closing, bookmaker, captured_at
FROM (
    SELECT *,
           ROW_NUMBER() OVER (
               PARTITION BY event_uid, market, line, outcome
               ORDER BY is_primary DESC
           ) AS pick
    FROM closing_ranked
    WHERE rn_event = 1
)
WHERE pick = 1
"""

_PER_BOOK_ROWS = """
INSERT INTO closing_lines_book(
    event_uid, market, line, outcome, bookmaker, odds_closing, captured_at
)
SELECT event_uid, market, line, outcome, bookmaker, odds_closing, captured_at
FROM (
    SELECT *,
           ROW_NUMBER() OVER (
               PARTITION BY event_uid, market, line, outcome, bookmaker
               ORDER BY is_primary DESC
           ) AS pick
    FROM closing_ranked
    WHERE rn_book = 1
)
WHERE pick = 1
"""

_CREATE_STAGE = """
CREATE TEMP TABLE IF NOT EXISTS closing_ranked (
    event_uid TEXT NOT NULL,
    market TEXT NOT NULL,
    line REAL,
    outcome TEXT NOT NULL,
    bookmaker TEXT NOT NULL,
    odds_closing REAL NOT NULL,
    captured_at TEXT NOT NULL,
    is_primary INTEGER NOT NULL,
    rn_event INTEGER NOT NULL,
    rn_book INTEGER NOT NULL
)
"""


def _to_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def refresh_closing_lines(
    repo: Repository,
    close_window_minutes: int = 60,
    fallback_window_hours: int = 24,
) -> int:
    """Rebuild closing_lines. Returns number of closing lines written."""
    params = {
        "close_minutes": float(close_window_minutes),
        "fallback_hours": float(fallback_window_hours),
    }
    with repo.connection() as conn:
        conn.execute("DELETE FROM closing_lines")
        conn.execute("DELETE FROM closing_lines_book")
        conn.execute(_CREATE_STAGE)
        conn.execute("DELETE FROM temp.closing_ranked")
        conn.execute(_STAGE, params)
        conn.execute(_CLOSING_ROWS)
        conn.execute(_PER_BOOK_ROWS)
        counts = conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(pick = 1 AND is_primary = 1), 0) AS primary_rows"
            " FROM ("
            "   SELECT is_primary, ROW_NUMBER() OVER ("
            "       PARTITION BY event_uid, market, line, outcome"
            "       ORDER BY is_primary DESC) AS pick"
            "   FROM closing_ranked WHERE rn_event = 1"
            " )"
        ).fetchone()
        per_book = int(conn.execute("SELECT COUNT(*) FROM closing_lines_book").fetchone()[0])
        written = int(conn.execute("SELECT COUNT(*) FROM closing_lines").fetchone()[0])
        conn.commit()
    if not written:
        logger.warning("No closing lines found; cleared stale closing lines tables")
        return 0
    logger.info(
        "Refreshed %d closing lines (%d primary, %d fallback-only, %d per-book)",
        written,
        int(counts["primary_rows"]),
        written - int(counts["primary_rows"]),
        per_book,
    )
    return written
