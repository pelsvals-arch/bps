#!/usr/bin/env python3
# ruff: noqa: E402
"""Report likely duplicate canonical events (read-only)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data/betdash.sqlite"


def main() -> int:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        select participant_ids, substr(start_at,1,13) as hour_bucket, count(*) c,
               group_concat(event_uid) as event_uids,
               group_concat(league) as leagues
        from canonical_events
        group by participant_ids, hour_bucket
        having c > 1
        order by c desc, hour_bucket desc
        limit 100
        """
    ).fetchall()
    out = []
    for row in rows:
        out.append(
            {
                "participant_ids": json.loads(row["participant_ids"]),
                "hour_bucket": row["hour_bucket"],
                "count": row["c"],
                "event_uids": (row["event_uids"] or "").split(","),
                "leagues": (row["leagues"] or "").split(","),
            }
        )
    print(json.dumps({"groups": len(out), "items": out[:50]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
