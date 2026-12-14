#!/usr/bin/env python3
# ruff: noqa: E402
"""Dry-run report for likely duplicate canonical events (read-only).

No DB mutation. Produces a merge plan proposal for manual review.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data/betdash.sqlite"
JUNK_RE = re.compile(
    r"^(?:name:)?\s*(?:\d+\s*[-–]?\s*(?:й|ый|ой)?\s*сет|set\s*\d+)\s*$", re.IGNORECASE
)


def is_junk(participant_ids: list[str]) -> bool:
    return any(bool(JUNK_RE.match(str(p or "").strip())) for p in participant_ids)


def table_counts(conn: sqlite3.Connection, event_uid: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for table, col in [
        ("odds_snapshots", "event_uid"),
        ("predictions", "event_uid"),
        ("prediction_outcomes", "event_uid"),
        ("results", "event_uid"),
        ("prediction_result_links", "prediction_event_uid"),
        ("closing_lines", "event_uid"),
        ("event_source_map", "event_uid"),
        ("event_observations", "event_uid"),
        ("bets", "event_uid"),
    ]:
        try:
            row = conn.execute(
                f"select count(*) c from {table} where {col}=?", (event_uid,)
            ).fetchone()
            out[table] = int(row["c"]) if row else 0
        except Exception:
            out[table] = -1
    return out


def score_candidate(meta: dict[str, Any]) -> tuple[int, int, int, str]:
    # Prefer event with most downstream evidence, then most snapshots, then earliest uid for stability.
    counts = meta["counts"]
    evidence = (
        counts.get("results", 0) * 100
        + counts.get("predictions", 0) * 10
        + counts.get("closing_lines", 0)
    )
    snaps = counts.get("raw_snapshots", 0)
    return (evidence, snaps, -len(meta["league"] or ""), meta["event_uid"])


def main() -> int:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        select participant_ids, substr(start_at,1,13) as hour_bucket, count(*) c,
               group_concat(event_uid) as event_uids
        from canonical_events
        group by participant_ids, hour_bucket
        having c > 1
        order by c desc, hour_bucket desc
        limit 200
        """
    ).fetchall()

    groups: list[dict[str, Any]] = []
    summary = {"groups": 0, "junk_groups": 0, "real_groups": 0, "events_in_groups": 0}
    for row in rows:
        pids = json.loads(row["participant_ids"])
        uids = [u for u in (row["event_uids"] or "").split(",") if u]
        items = []
        for uid in uids:
            ev = conn.execute(
                "select event_uid, sport, league, start_at, participant_ids, mapping_confidence from canonical_events where event_uid=?",
                (uid,),
            ).fetchone()
            if not ev:
                continue
            meta = {
                "event_uid": ev["event_uid"],
                "sport": ev["sport"],
                "league": ev["league"],
                "start_at": ev["start_at"],
                "mapping_confidence": ev["mapping_confidence"],
                "counts": table_counts(conn, ev["event_uid"]),
            }
            items.append(meta)
        if len(items) < 2:
            continue
        junk = is_junk(pids)
        winner = max(items, key=score_candidate)["event_uid"] if not junk else None
        has_conflicting_results = False
        result_scores = []
        for it in items:
            if it["counts"].get("results", 0) > 0:
                r = conn.execute(
                    "select score, participant_a, participant_b from results where event_uid=? limit 1",
                    (it["event_uid"],),
                ).fetchone()
                if r:
                    result_scores.append(
                        (
                            str(r["score"] or ""),
                            str(r["participant_a"] or ""),
                            str(r["participant_b"] or ""),
                        )
                    )
        uniq = {x for x in result_scores if x[0]}
        has_conflicting_results = len(uniq) > 1
        action = (
            "ignore_junk_placeholder"
            if junk
            else (
                "manual_review_conflicting_results"
                if has_conflicting_results
                else "manual_review_then_merge"
            )
        )
        group = {
            "participant_ids": pids,
            "hour_bucket": row["hour_bucket"],
            "count": len(items),
            "junk_placeholder": junk,
            "has_conflicting_results": has_conflicting_results,
            "recommended_action": action,
            "suggested_canonical_event_uid": winner,
            "events": sorted(items, key=score_candidate, reverse=True),
        }
        groups.append(group)
        summary["groups"] += 1
        summary["events_in_groups"] += len(items)
        summary["junk_groups" if junk else "real_groups"] += 1

    plan = {
        "mode": "dry_run_no_mutation",
        "db": str(DB),
        "summary": summary,
        "merge_policy": {
            "winner": "max(results,predictions,closing_lines,odds_snapshots); tie-breaker stable event_uid",
            "steps": [
                "Backup DB before any mutation.",
                "For each real group, verify same match (participants+time+sport) manually/sample.",
                "Repoint odds_snapshots, predictions, prediction_outcomes, results, prediction_result_links, closing_lines, event_source_map, event_observations, event_aliases, bets to winner event_uid.",
                "Deduplicate rows that would violate unique constraints after repoint (especially odds_snapshots/predictions/closing_lines).",
                "Delete non-winner canonical_events rows only after references moved.",
                "Re-run prediction/outcome linking and model quality report.",
            ],
            "do_not_merge": [
                "junk_placeholder groups (already filtered from training/prediction)",
                "groups with conflicting settled results without manual review",
            ],
            "risk": "DB mutation affects historical predictions/results; requires explicit approval and backup.",
        },
        "groups": groups[:60],
    }
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
