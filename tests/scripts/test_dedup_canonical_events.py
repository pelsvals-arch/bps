from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path


def test_dedup_script_dry_run_and_apply_guard(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    script = root / "scripts" / "dedup_canonical_events.py"
    db = tmp_path / "dedup.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE canonical_events (
            event_uid TEXT PRIMARY KEY,
            participant_ids TEXT NOT NULL,
            start_at TEXT NOT NULL
        );
        CREATE TABLE results (
            event_uid TEXT,
            score TEXT,
            participant_a TEXT,
            participant_b TEXT
        );
        """
    )
    conn.executemany(
        "INSERT INTO canonical_events(event_uid, participant_ids, start_at) VALUES (?, ?, ?)",
        [
            ("dup-1", '["p1", "p2"]', "2026-01-01T12:10:00+00:00"),
            ("dup-2", '["p1", "p2"]', "2026-01-01T12:30:00+00:00"),
        ],
    )
    conn.commit()
    conn.close()

    dry = subprocess.run(
        [sys.executable, str(script), "--db", str(db)], cwd=root, capture_output=True, text=True
    )
    assert dry.returncode == 0, dry.stdout + dry.stderr
    payload = json.loads(dry.stdout)
    assert payload["mode"] == "dry_run"
    assert payload["mergeable_groups"] == 1
    assert "mergeable_groups" in payload

    bad = subprocess.run(
        [sys.executable, str(script), "--db", str(db), "--apply"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert bad.returncode != 0
    assert "Refusing to apply" in (bad.stdout + bad.stderr)
