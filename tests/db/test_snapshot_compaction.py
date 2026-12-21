import json
from datetime import datetime, timedelta, timezone

import betdash.app.cli as cli
from betdash.config import Settings
from betdash.db import maintenance
from betdash.db.maintenance import compact_snapshots
from betdash.db.repository import Repository, Snapshot

BASE = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def _snap(minutes, odds, *, uid="e1", book="bk", market="match_winner", outcome="p1", live=False):
    return Snapshot(
        event_uid=uid,
        bookmaker=book,
        market=market,
        outcome=outcome,
        odds_decimal=odds,
        observed_at=BASE + timedelta(minutes=minutes),
        source_event_id="s1",
        adapter_version="v1",
        is_live=live,
    )


def _rows(repo):
    with repo.connection() as conn:
        return [
            (r["odds_decimal"], r["bookmaker"], r["outcome"], r["is_live"])
            for r in conn.execute(
                "SELECT odds_decimal, bookmaker, outcome, is_live FROM odds_snapshots "
                "ORDER BY observed_at, id"
            ).fetchall()
        ]


def test_compact_snapshots_dry_run_reports_without_deleting(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    repo.save_snapshots([_snap(0, 2.0), _snap(5, 2.0), _snap(10, 2.0), _snap(15, 2.0)])

    res = compact_snapshots(db, dry_run=True)

    assert res["ok"] is True
    assert res["candidates"] == 2
    assert res["deleted"] == 0
    assert res["remaining"] == 4
    assert len(_rows(repo)) == 4


def test_compact_snapshots_keeps_first_and_last_row_of_each_price_run(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    repo.save_snapshots(
        [
            _snap(0, 2.0),
            _snap(5, 2.0),
            _snap(10, 2.0),
            _snap(15, 2.2),
            _snap(20, 2.2),
            _snap(25, 2.2),
            _snap(30, 2.0),
        ]
    )

    res = compact_snapshots(db, dry_run=False)

    # Middle polls of an unchanged run are dropped, but the newest row of each
    # run survives so closing lines inside the fallback window still exist.
    assert res["deleted"] == 2
    assert [row[0] for row in _rows(repo)] == [2.0, 2.0, 2.2, 2.2, 2.0]


def test_compact_snapshots_keeps_a_stale_run_reachable_from_later_windows(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    repo.save_snapshots([_snap(0, 2.4), _snap(600, 2.4), _snap(1200, 2.4)])

    compact_snapshots(db, dry_run=False)

    kept = _rows(repo)
    assert len(kept) == 2
    assert kept[-1] == (2.4, "bk", "p1", False)


def test_compact_snapshots_treats_books_and_outcomes_as_separate_series(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    repo.save_snapshots(
        [
            _snap(0, 2.0, book="bk1", outcome="p1"),
            _snap(0, 2.0, book="bk2", outcome="p1"),
            _snap(0, 2.0, book="bk1", outcome="p2"),
            _snap(5, 2.0, book="bk1", outcome="p1"),
            _snap(10, 2.0, book="bk1", outcome="p1"),
        ]
    )

    res = compact_snapshots(db, dry_run=False)

    assert res["deleted"] == 1
    assert len(_rows(repo)) == 4


def test_compact_snapshots_leaves_live_rows_alone(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    repo.save_snapshots([_snap(0, 2.0, live=True), _snap(5, 2.0, live=True)])

    res = compact_snapshots(db, dry_run=False)

    assert res["deleted"] == 0
    assert len(_rows(repo)) == 2


def test_compact_snapshots_drops_redundant_indexes(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    with repo.connection() as conn:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_odds_snapshots_upsert_key "
            "ON odds_snapshots(event_uid, bookmaker, market, outcome, line_key, "
            "observed_at, adapter_version)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_odds_snapshots_adapter_version "
            "ON odds_snapshots(adapter_version)"
        )

    res = compact_snapshots(db, dry_run=False)

    with Repository(str(db)).connection() as conn:
        names = {r[1] for r in conn.execute("PRAGMA index_list(odds_snapshots)")}
    # The table-level UNIQUE already provides an autoindex, so the explicit
    # duplicate unique index is dropped to save space.
    assert "idx_odds_snapshots_unique_key" not in names
    assert "idx_odds_snapshots_upsert_key" not in names
    assert "idx_odds_snapshots_adapter_version" not in names
    assert res["indexes_dropped"] == 2


def test_fresh_schema_has_no_duplicate_snapshot_indexes(tmp_path):
    repo = Repository(str(tmp_path / "t.sqlite"))

    with repo.connection() as conn:
        names = {r[1] for r in conn.execute("PRAGMA index_list(odds_snapshots)")}

    assert "idx_odds_snapshots_unique_key" not in names
    assert "idx_odds_snapshots_upsert_key" not in names
    assert "idx_odds_snapshots_adapter_version" not in names


def test_compact_snapshots_vacuum_runs_compaction(tmp_path, monkeypatch):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    repo.save_snapshots([_snap(0, 2.0), _snap(5, 2.0)])
    calls = []
    monkeypatch.setattr(maintenance, "_compact", lambda conn: calls.append(conn) or True)

    res = compact_snapshots(db, dry_run=False, vacuum=True)

    assert res["vacuumed"] is True
    assert len(calls) == 1


def test_compact_snapshots_rejects_bad_batch_size(tmp_path):
    db = tmp_path / "t.sqlite"
    Repository(str(db))

    res = compact_snapshots(db, dry_run=False, batch=0)

    assert res["ok"] is False
    assert res["error"] == "batch_must_be_positive"


def test_compact_snapshots_cli_dry_run(tmp_path, monkeypatch, capsys):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    repo.save_snapshots([_snap(0, 2.0), _snap(5, 2.0), _snap(10, 2.0)])
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(db)))

    cli.compact_snapshots_command(dry_run=True, vacuum=False, batch=50)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["candidates"] == 1
    assert payload["dry_run"] is True
