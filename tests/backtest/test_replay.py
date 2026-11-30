from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

from betdash.backtest.replay import replay_report
from betdash.db.repository import Repository, Snapshot

T = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _rows(repo: Repository) -> list[dict]:
    with repo.connection() as connection:
        return [
            dict(row)
            for row in connection.execute(
                "SELECT id, payload_hash, superseded_by FROM odds_snapshots ORDER BY id"
            ).fetchall()
        ]


def test_correction_is_appended_and_reported(tmp_path):
    repo = Repository(tmp_path / "betdash.sqlite")
    original = Snapshot(
        event_uid="e",
        bookmaker="B",
        market="m",
        outcome="p1",
        odds_decimal=2.0,
        observed_at=T,
        source_event_id="s",
        adapter_version="v1",
        payload_hash="old",
    )
    assert repo.save_snapshots([original]) == 1
    original_id = _rows(repo)[0]["id"]

    corrected = replace(original, odds_decimal=2.1, payload_hash="new")
    assert repo.record_correction(corrected, original_id) > original_id

    rows = _rows(repo)
    assert len(rows) == 2
    assert rows[0]["id"] == original_id
    assert rows[-1]["superseded_by"] == original_id

    report = replay_report(repo, "e")
    assert report["rows"] == 2
    assert report["corrections"] == 1
    assert report["unmatched_superseded_by"] == []
