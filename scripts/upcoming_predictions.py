#!/usr/bin/env python3
# ruff: noqa: E402
"""Report saved predictions for upcoming matches (read-only)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data/betdash.sqlite"


def main(limit: int = 15) -> int:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    events = conn.execute(
        """
        select e.event_uid, e.league, e.participant_ids, e.start_at,
               (select count(*) from odds_snapshots s where s.event_uid=e.event_uid) as snaps
        from canonical_events e
        where e.start_at >= ?
          and exists (select 1 from predictions p where p.event_uid=e.event_uid)
        order by e.start_at asc
        limit ?
        """,
        (now, limit),
    ).fetchall()
    out = []
    for ev in events:
        parts = json.loads(ev["participant_ids"])
        preds = conn.execute(
            """select market,outcome,line,model_prob,raw_model_prob,market_prob,market_coverage,
                      odds_decimal,bookmaker,reasons_json,model_run_id,created_at
               from predictions where event_uid=? order by market,outcome,line""",
            (ev["event_uid"],),
        ).fetchall()
        markets = {}
        for p in preds:
            key = (p["market"], p["line"])
            markets.setdefault(key, []).append(
                {
                    "outcome": p["outcome"],
                    "model_prob": round(float(p["model_prob"]), 4),
                    "raw_model_prob": round(float(p["raw_model_prob"]), 4)
                    if p["raw_model_prob"] is not None
                    else None,
                    "market_prob": round(float(p["market_prob"]), 4)
                    if p["market_prob"] is not None
                    else None,
                    "market_coverage": p["market_coverage"],
                    "odds_decimal": p["odds_decimal"],
                    "bookmaker": p["bookmaker"],
                }
            )
        reasons = json.loads(preds[0]["reasons_json"] or "[]") if preds else []
        out.append(
            {
                "event_uid": ev["event_uid"],
                "start_at": ev["start_at"],
                "league": ev["league"],
                "players": parts,
                "snapshots": ev["snaps"],
                "prediction_count": len(preds),
                "model_run_id": str(preds[0]["model_run_id"])[:8] if preds else None,
                "created_at": preds[0]["created_at"] if preds else None,
                "reasons": reasons[:5],
                "markets": [
                    {"market": k[0], "line": k[1], "outcomes": v} for k, v in markets.items()
                ],
            }
        )
    print(
        json.dumps(
            {"count": len(out), "generated_at": now, "events": out}, ensure_ascii=False, indent=2
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
