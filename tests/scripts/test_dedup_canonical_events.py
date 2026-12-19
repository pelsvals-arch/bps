from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def test_dedup_script_dry_run_and_apply_guard(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    script = root / "scripts" / "dedup_canonical_events.py"
    db = root / "data" / "betdash.sqlite"

    dry = subprocess.run(
        [sys.executable, str(script), "--db", str(db)], cwd=root, capture_output=True, text=True
    )
    assert dry.returncode == 0, dry.stdout + dry.stderr
    payload = json.loads(dry.stdout)
    assert payload["mode"] == "dry_run"
    assert "mergeable_groups" in payload

    bad = subprocess.run(
        [sys.executable, str(script), "--db", str(db), "--apply"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert bad.returncode != 0
    assert "Refusing to apply" in (bad.stdout + bad.stderr)
