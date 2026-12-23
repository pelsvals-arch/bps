#!/usr/bin/env python3
"""Dry-run/apply merge for duplicate canonical events.

Safety:
- Default is DRY RUN (no mutation).
- --apply mutates the target DB and requires --confirm APPLY and --backup <existing file>.

The core logic lives in ``betdash.db.canonical_dedup`` so the worker can run it
during daily maintenance as well.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from betdash.db.canonical_dedup import (
    TABLES,
    apply_group,
    dedup_canonical_events,
    groups,
    is_junk,
    score,
)

__all__ = ["TABLES", "apply_group", "groups", "is_junk", "score"]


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

    if not args.apply:
        report = dedup_canonical_events(args.db, dry_run=True)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1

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
    report = dedup_canonical_events(args.db, dry_run=False)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
