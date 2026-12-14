#!/usr/bin/env python3
# ruff: noqa: E402
"""Dry-run/apply merge for duplicate canonical events.

Safety:
- Default is DRY RUN (no mutation).
- --apply mutates the target DB and requires --confirm APPLY and --backup <existing file>.
- On unique conflicts, the group is skipped (no silent data loss).
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

JUNK_RE = re.compile(
    r"^(?:name:)?\s*(?:\d+\s*[-–]?\s*(?:й|ый|ой)?\s*сет|set\s*\d+)\s*$", re.IGNORECASE
)
TABLES = [
    ("odds_snapshots", "event_uid"),
    ("predictions", "event_uid"),
    ("prediction_outcomes", "event_uid"),
    ("results", "event_uid"),
    ("prediction_result_links", "prediction_event_uid"),
    ("closing_lines", "event_uid"),
    ("event_source_map", "event_uid"),
    ("event_observations", "event_uid"),
    ("bets", "event_uid"),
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
            for table, col in TABLES:
                conn.execute(f"update {table} set {col}=? where {col}=?", (winner, loser))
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/betdash.sqlite")
    ap.add_argument(
        "--apply", action="store_true", help="Apply mutations (requires explicit approval + backup)"
    )
    ap.add_argument("--confirm", default="", help="Must be APPLY when --apply is used")
    ap.add_argument(
        "--backup", default="", help="Path to existing backup file (required for --apply)"
    )
    args = ap.parse_args()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    gs = groups(conn)
    plan = [g for g in gs if not g["conflicting_results"]]
    skipped = [g for g in gs if g["conflicting_results"]]
    report = {
        "mode": "apply" if args.apply else "dry_run",
        "db": args.db,
        "mergeable_groups": len(plan),
        "skipped_conflicting": len(skipped),
        "sample": plan[:5],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not args.apply:
        return 0
    backup = Path(args.backup) if args.backup else None
    if (
        args.confirm != "APPLY"
        or backup is None
        or not backup.exists()
        or backup.stat().st_size == 0
    ):
        raise SystemExit(
            "Refusing to apply: require --confirm APPLY and --backup <existing non-empty backup>"
        )
    applied = []
    with conn:
        for g in plan:
            applied.append(apply_group(conn, g))
    merged = sum(len(x.get("merged_losers") or []) for x in applied)
    skipped_losers = sum(len(x.get("skipped_losers") or []) for x in applied)
    print(
        json.dumps(
            {
                "applied_groups": len(applied),
                "merged_losers": merged,
                "skipped_losers": skipped_losers,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
