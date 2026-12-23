"""Detect and merge duplicate canonical events.

A duplicate is a pair (or group) of ``canonical_events`` rows that share the
exact ``participant_ids`` JSON and start hour. Tennis cannot play two matches
between the same two players inside one hour, so merging them is safe; groups
with conflicting result scores are reported and skipped.

The same UIDs are referenced by many tables, so every dependent is remapped to
the winner. Rows that cannot be remapped because they collide on a PK/UNIQUE
constraint (duplicate ``events``, results, score distributions, feature values,
observations, result links) keep the winner and drop the duplicate loser row.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

JUNK_RE = re.compile(
    r"^(?:name:)?\s*(?:\d+\s*[-–]?\s*(?:й|ый|ой)?\s*сет|set\s*\d+)\s*$", re.IGNORECASE
)
# (table, columns...) columns containing canonical/event UIDs to remap.
TABLES = [
    ("odds_snapshots", "event_uid"),
    ("predictions", "event_uid"),
    ("prediction_outcomes", "event_uid"),
    ("results", "event_uid"),
    ("prediction_result_links", "prediction_event_uid", "result_event_uid"),
    ("closing_lines", "event_uid"),
    ("closing_lines_book", "event_uid"),
    ("event_source_map", "event_uid"),
    ("event_observations", "event_uid"),
    ("events", "event_uid"),
    ("bets", "event_uid"),
    ("score_distributions", "event_uid"),
    ("feature_values", "event_uid"),
]


def is_junk(participant_ids: list[str]) -> bool:
    return any(bool(JUNK_RE.match(str(p or "").strip())) for p in participant_ids)


def score(conn: sqlite3.Connection, uid: str) -> tuple[int, int, str]:
    def c(table: str, col: str) -> int:
        try:
            return int(
                conn.execute(f"select count(*) from {table} where {col}=?", (uid,)).fetchone()[0]
            )
        except Exception:
            return 0

    evidence = (
        c("results", "event_uid") * 100
        + c("predictions", "event_uid") * 10
        + c("closing_lines", "event_uid")
    )
    snaps = c("odds_snapshots", "event_uid")
    return (evidence, snaps, uid)


def groups(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        select participant_ids, substr(start_at,1,13) as hour_bucket, group_concat(event_uid) as event_uids
        from canonical_events
        group by participant_ids, hour_bucket
        having count(*) > 1
        """
    ).fetchall()
    out = []
    for pids_json, hour_bucket, uids_csv in rows:
        pids = json.loads(pids_json)
        if is_junk(pids):
            continue
        uids = [u for u in (uids_csv or "").split(",") if u]
        items = []
        conflicting = False
        result_scores = set()
        for uid in uids:
            r = conn.execute(
                "select score, participant_a, participant_b from results where event_uid=? limit 1",
                (uid,),
            ).fetchone()
            if r and r[0]:
                result_scores.add(str(r[0]))
            items.append(uid)
        if len(result_scores) > 1:
            conflicting = True
        if len(items) < 2:
            continue
        ranked = sorted(items, key=lambda uid: score(conn, uid), reverse=True)
        winner = ranked[0]
        losers = [u for u in ranked[1:] if u != winner]
        out.append(
            {
                "participant_ids": pids,
                "hour_bucket": hour_bucket,
                "winner": winner,
                "losers": losers,
                "conflicting_results": conflicting,
            }
        )
    return out


def apply_group(conn: sqlite3.Connection, g: dict[str, Any]) -> dict[str, Any]:
    winner = g["winner"]
    merged_losers: list[str] = []
    for loser in g["losers"]:
        conn.execute("savepoint grp")
        try:
            for table, *cols in TABLES:
                for col in cols:
                    # Skip when table/column doesn't exist in this DB.
                    try:
                        conn.execute(
                            f"update or ignore {table} set {col}=? where {col}=?",
                            (winner, loser),
                        )
                    except sqlite3.OperationalError as exc:
                        if "no such" in str(exc).lower():
                            continue
                        raise
                    # Rows that could not be remapped collide with the winner on
                    # a PK/UNIQUE constraint (events, results, score
                    # distributions, feature values, observations, result
                    # links, ...). Keep the winner's row and drop the duplicate
                    # loser row; everything else was already remapped above.
                    conn.execute(f"delete from {table} where {col}=?", (loser,))
            # Remap aliases to the winner; drop only true duplicates so the
            # collector keeps its bookmaker/source_event_id mapping.
            conn.execute(
                "update or ignore event_aliases set event_uid=? where event_uid=?",
                (winner, loser),
            )
            conn.execute("delete from event_aliases where event_uid=?", (loser,))
            conn.execute("delete from canonical_events where event_uid=?", (loser,))
            conn.execute("release grp")
            merged_losers.append(loser)
        except sqlite3.IntegrityError:
            conn.execute("rollback to grp")
            # skip this loser/group on conflict (no silent data loss)
        except Exception:
            conn.execute("rollback to grp")
    return {
        "winner": winner,
        "merged_losers": merged_losers,
        "skipped_losers": [u for u in g["losers"] if u not in merged_losers],
    }


def dedup_canonical_events(db_path: str | Path, *, dry_run: bool = True) -> dict[str, Any]:
    """Report (or apply) duplicate canonical-event merges for one DB."""
    path = Path(db_path)
    if not path.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(path)}
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        gs = groups(conn)
        plan = [g for g in gs if not g["conflicting_results"]]
        skipped = [g for g in gs if g["conflicting_results"]]
        report: dict[str, Any] = {
            "ok": True,
            "db": str(path),
            "mode": "dry_run" if dry_run else "apply",
            "mergeable_groups": len(plan),
            "skipped_conflicting": len(skipped),
            "sample": plan[:5],
        }
        if dry_run:
            return report
        applied = []
        with conn:
            for group in plan:
                applied.append(apply_group(conn, group))
        report["applied_groups"] = len(applied)
        report["merged_losers"] = sum(len(x.get("merged_losers") or []) for x in applied)
        report["skipped_losers"] = sum(len(x.get("skipped_losers") or []) for x in applied)
        return report
    finally:
        conn.close()
