import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import betdash.app.cli as cli
from _sqlite import sqlite_connection
from betdash.config import Settings
from betdash.db import maintenance
from betdash.db.maintenance import (
    cleanup_orphans,
    normalize_timestamps,
    prune_old_snapshots,
    prune_prediction_artifacts,
)
from betdash.db.repository import Repository, Snapshot, init_db


def _snap(ts, uid="e1"):
    return Snapshot(
        event_uid=uid,
        bookmaker="bk",
        market="m",
        outcome="o",
        odds_decimal=2.0,
        observed_at=ts,
        source_event_id="s1",
        adapter_version="v1",
    )


def test_prune_old_snapshots_dry_run(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    repo.save_snapshots([_snap(old, "old"), _snap(recent, "new")])
    res = prune_old_snapshots(db, keep_days=90, dry_run=True)
    assert res["ok"] is True
    assert res["candidates"] == 1
    assert res["deleted"] == 0
    with repo.connection() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM odds_snapshots").fetchone()["c"]
    assert n == 2


def test_prune_old_snapshots_deletes(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    repo.save_snapshots([_snap(old, "old"), _snap(recent, "new")])
    res = prune_old_snapshots(db, keep_days=90, dry_run=False)
    assert res["ok"] is True
    assert res["deleted"] == 1
    with repo.connection() as conn:
        rows = conn.execute("SELECT event_uid FROM odds_snapshots").fetchall()
    assert [r["event_uid"] for r in rows] == ["new"]


def test_prune_cli(tmp_path, monkeypatch, capsys):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    repo.save_snapshots([_snap(old, "old")])
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(db)))
    rc = cli.main(["--prune-snapshots", "--keep-days", "90", "--dry-run"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["candidates"] == 1


def _short_lock_settings(monkeypatch, *, busy_timeout_ms=100, attempts=2, delay=0.01):
    monkeypatch.setattr(maintenance, "_BUSY_TIMEOUT_MS", busy_timeout_ms)
    monkeypatch.setattr(maintenance, "_RETRY_ATTEMPTS", attempts)
    monkeypatch.setattr(maintenance, "_RETRY_DELAY_SECONDS", delay)


def test_prune_waits_for_transient_writer_lock(tmp_path, monkeypatch):
    db = tmp_path / "transient.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    repo.save_snapshots([_snap(old, "old")])
    _short_lock_settings(monkeypatch, busy_timeout_ms=3000, attempts=1)

    blocker = sqlite3.connect(db, check_same_thread=False)
    blocker.execute("BEGIN IMMEDIATE")

    def release():
        time.sleep(0.2)
        blocker.commit()
        blocker.close()

    thread = threading.Thread(target=release)
    thread.start()
    try:
        res = prune_old_snapshots(db, keep_days=90, vacuum=False)
    finally:
        thread.join()

    assert res["ok"] is True
    assert res["deleted"] == 1


def test_prune_reports_locked_database_without_raising(tmp_path, monkeypatch):
    db = tmp_path / "locked.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    repo.save_snapshots([_snap(old, "old")])
    _short_lock_settings(monkeypatch)

    blocker = sqlite3.connect(db)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        res = prune_old_snapshots(db, keep_days=90, vacuum=False)
    finally:
        blocker.rollback()
        blocker.close()

    assert res["ok"] is False
    assert res["error"] == "database_locked"
    assert res["deleted"] == 0
    with repo.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0] == 1


def test_prune_vacuum_flag_controls_compaction(tmp_path, monkeypatch):
    db = tmp_path / "vacuum.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    repo.save_snapshots([_snap(old, "old-1"), _snap(old, "old-2"), _snap(recent, "new")])
    calls = []
    monkeypatch.setattr(maintenance, "_compact", lambda conn: calls.append(True) or True)

    without = prune_old_snapshots(db, keep_days=90, vacuum=False)
    assert calls == []
    assert without["vacuum"] is False
    assert without["vacuumed"] is False

    repo.save_snapshots([_snap(old, "old-3")])
    with_vacuum = prune_old_snapshots(db, keep_days=90, vacuum=True)
    assert calls == [True]
    assert with_vacuum["vacuum"] is True
    assert with_vacuum["vacuumed"] is True


def test_prune_reports_actual_deleted_rowcount(tmp_path):
    db = tmp_path / "rowcount.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    repo.save_snapshots([_snap(old, "old-1"), _snap(old, "old-2")])
    with repo.connection() as conn:
        conn.execute(
            """
            CREATE TRIGGER skip_old_one BEFORE DELETE ON odds_snapshots
            WHEN old.event_uid = 'old-1'
            BEGIN SELECT RAISE(IGNORE); END
            """
        )
        conn.commit()

    res = prune_old_snapshots(db, keep_days=90, vacuum=False)

    assert res["candidates"] == 2
    assert res["deleted"] == 1


def _sackmann(conn, winner, loser, date, tour="ATP", tourney="T"):
    conn.execute(
        "INSERT INTO sackmann_matches(tour, tourney_id, tourney_name, surface,"
        " tourney_date, match_num, winner_name, loser_name)"
        " VALUES (?, 't1', ?, 'Hard', ?, 1, ?, ?)",
        (tour, tourney, date, winner, loser),
    )


def _sackmann_fixture(tmp_path):
    db = tmp_path / "players.sqlite"
    repo = Repository(str(db))
    from betdash.data.sackmann import ensure_sackmann_tables

    with repo.connection() as conn:
        ensure_sackmann_tables(conn)
        # Reference date comes from the newest row: 2026-01-01.
        _sackmann(conn, "Old One", "Old Two", "20240101")
        _sackmann(conn, "Old One", "Active One", "20240201")
        _sackmann(conn, "Active One", "Active Two", "20260101")
        conn.commit()
    return db, repo


def _names(repo):
    with repo.connection() as conn:
        rows = conn.execute(
            "SELECT winner_name FROM sackmann_matches UNION SELECT loser_name FROM sackmann_matches"
        ).fetchall()
    return {r[0] for r in rows}


def test_prune_inactive_players_dry_run_reports_without_deleting(tmp_path):
    db, repo = _sackmann_fixture(tmp_path)

    res = maintenance.prune_inactive_players(db, inactive_days=540, dry_run=True)

    assert res["ok"] is True
    assert res["reference_date"] == "20260101"
    assert res["cutoff_date"] == "20240710"
    assert res["candidates"] == 1
    assert res["deleted"] == 0
    assert res["players_removed"] == 0
    assert _names(repo) == {"Old One", "Old Two", "Active One", "Active Two"}


def test_prune_inactive_players_deletes_only_both_retired_matches(tmp_path):
    db, repo = _sackmann_fixture(tmp_path)

    res = maintenance.prune_inactive_players(db, inactive_days=540, dry_run=False)

    assert res["ok"] is True
    assert res["deleted"] == 1
    # Old Two lost his only match; Old One still appears against an active player.
    assert res["players_removed"] == 1
    assert _names(repo) == {"Old One", "Active One", "Active Two"}


def test_prune_inactive_players_keeps_everything_when_window_is_wide(tmp_path):
    db, repo = _sackmann_fixture(tmp_path)

    res = maintenance.prune_inactive_players(db, inactive_days=5000, dry_run=False)

    assert res["candidates"] == 0
    assert res["deleted"] == 0
    assert len(_names(repo)) == 4


def test_prune_inactive_players_rejects_bad_window(tmp_path):
    db, _ = _sackmann_fixture(tmp_path)

    assert maintenance.prune_inactive_players(db, inactive_days=0)["error"] == (
        "inactive_days_must_be_positive"
    )
    assert maintenance.prune_inactive_players(tmp_path / "nope.sqlite")["error"] == "db_not_found"


def test_prune_players_cli_dry_run(tmp_path, monkeypatch, capsys):
    db, _ = _sackmann_fixture(tmp_path)
    monkeypatch.setattr(cli, "Settings", lambda *a, **kw: Settings(db_path=str(db)))

    cli.prune_players_cmd(inactive_days=540, dry_run=True, vacuum=False)

    payload = json.loads(capsys.readouterr().out)
    assert payload["candidates"] == 1
    assert payload["deleted"] == 0


def test_normalize_timestamps_updates_mixed_formats(tmp_path):
    db = tmp_path / "bet.sqlite"
    init_db(str(db))
    with sqlite_connection(db) as conn:
        conn.execute(
            "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence,market_close_at) VALUES ('e1','tennis','ATP','[\"a\",\"b\"]','2026-03-01T12:00:00Z',1.0,'2026-03-01 11:00:00')"
        )
        conn.execute(
            "INSERT INTO predictions(prediction_id,model_run_id,event_uid,market,outcome,line,model_prob,odds_decimal,bookmaker,observed_at,decision_observed_at,event_start_at,created_at,closing_odds,clv,actual_outcome,settled_at,raw_model_prob,market_prob,market_coverage,market_observed_at,reasons_json) VALUES ('p1','r1','e1','mw','p1',NULL,0.6,2.0,'b','2026-03-01T10:00:00Z','2026-03-01T10:00:00Z','2026-03-01T12:00:00Z','2026-03-01T10:00:00Z',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'[]')"
        )
        conn.commit()

    res = normalize_timestamps(db, dry_run=False)
    assert res["ok"] is True
    assert res["updated"]["canonical_events.start_at"] == 1
    with sqlite_connection(db) as conn:
        row = conn.execute(
            "SELECT start_at, market_close_at FROM canonical_events WHERE event_uid='e1'"
        ).fetchone()
        assert row[0].endswith("+00:00")
        assert row[1].endswith("+00:00")
        pred = conn.execute(
            "SELECT observed_at FROM predictions WHERE prediction_id='p1'"
        ).fetchone()[0]
        assert pred.endswith("+00:00")


def test_cleanup_orphans_removes_orphan_rows_and_backfills_settled_at(tmp_path):
    db = tmp_path / "bet.sqlite"
    init_db(str(db))
    with sqlite_connection(db) as conn:
        conn.execute(
            "INSERT INTO model_runs(run_id,features_version,created_at,metrics_json) VALUES ('r1','v1','2026-03-01T00:00:00+00:00','{}')"
        )
        conn.execute(
            "INSERT INTO predictions(prediction_id,model_run_id,event_uid,market,outcome,line,model_prob,odds_decimal,bookmaker,observed_at,decision_observed_at,event_start_at,created_at,closing_odds,clv,actual_outcome,settled_at,raw_model_prob,market_prob,market_coverage,market_observed_at,reasons_json) VALUES ('p1','r1','e1','mw','p1',NULL,0.6,2.0,'b','2026-03-01T10:00:00+00:00','2026-03-01T10:00:00+00:00','2026-03-01T12:00:00+00:00','2026-03-01T10:00:00+00:00',NULL,NULL,1,NULL,NULL,NULL,NULL,NULL,'[]')"
        )
        conn.execute(
            "INSERT INTO predictions(prediction_id,model_run_id,event_uid,market,outcome,line,model_prob,odds_decimal,bookmaker,observed_at,decision_observed_at,event_start_at,created_at,closing_odds,clv,actual_outcome,settled_at,raw_model_prob,market_prob,market_coverage,market_observed_at,reasons_json) VALUES ('p2','missing-run','e1','mw','p2',NULL,0.6,2.0,'b','2026-03-01T10:00:00+00:00','2026-03-01T10:00:00+00:00','2026-03-01T12:00:00+00:00','2026-03-01T10:00:00+00:00',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'[]')"
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) VALUES ('p1','e1','mw','p1',0.6,2.0,1,0.16,0.5,NULL,'2026-03-02T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) VALUES ('orphan','e1','mw','p1',0.6,2.0,1,0.16,0.5,NULL,'2026-03-02T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO prediction_result_links(prediction_event_uid,result_event_uid,confidence) VALUES ('missing','missing',1.0)"
        )
        conn.commit()

    res = cleanup_orphans(db, dry_run=False)
    assert res["ok"] is True
    assert res["deleted"]["prediction_outcomes.missing_prediction"] == 1
    assert res["deleted"]["prediction_result_links.missing_prediction"] == 1
    assert res["updated"]["predictions.missing_run_set_null"] == 1
    with sqlite_connection(db) as conn:
        settled = conn.execute(
            "SELECT settled_at FROM predictions WHERE prediction_id='p1'"
        ).fetchone()[0]
        assert settled == "2026-03-02T00:00:00+00:00"
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM prediction_outcomes WHERE prediction_id='orphan'"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT model_run_id FROM predictions WHERE prediction_id='p1'"
            ).fetchone()[0]
            == "r1"
        )
        assert (
            conn.execute(
                "SELECT model_run_id FROM predictions WHERE prediction_id='p2'"
            ).fetchone()[0]
            is None
        )


def test_prune_prediction_artifacts_removes_old_rows(tmp_path):
    db = tmp_path / "bet.sqlite"
    init_db(str(db))
    old = "2020-01-01T00:00:00+00:00"
    with sqlite_connection(db) as conn:
        conn.execute(
            "INSERT INTO model_runs(run_id,features_version,created_at,metrics_json) VALUES ('r1','v1','2020-01-01T00:00:00+00:00','{}')"
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) VALUES ('p1','e1','mw','p1',0.6,2.0,1,0.16,0.5,NULL,?)",
            (old,),
        )
        conn.execute(
            "INSERT INTO score_distributions(event_uid,model_run_id,provider,observed_at,distribution_json,p1_prob,blend_weight) VALUES ('e1','r1','empirical',?, '{\"2-0\":1.0}',1.0,0.5)",
            (old,),
        )
        conn.commit()

    res = prune_prediction_artifacts(db, keep_days=30, dry_run=False)
    assert res["ok"] is True
    assert res["deleted"]["prediction_outcomes"] == 1
    assert res["deleted"]["score_distributions"] == 1


def test_rebuild_db_creates_fk_enforced_snapshot_and_sanitizes(tmp_path):
    src = tmp_path / "src.sqlite"
    out = tmp_path / "out.sqlite"
    init_db(str(src))
    with sqlite_connection(src) as conn:
        conn.execute(
            "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence,market_close_at) VALUES ('e1','tennis','ATP','[\"a\",\"b\"]','2026-03-01T12:00:00Z',1.0,NULL)"
        )
        conn.execute(
            "INSERT INTO events(event_uid,sport,league,participant_ids,start_at,market_close_at,mapping_confidence,created_at) VALUES ('e1','tennis','ATP','[\"a\",\"b\"]','2026-03-01T12:00:00Z',NULL,1.0,'2026-03-01T10:00:00Z')"
        )
        conn.execute(
            "INSERT INTO predictions(prediction_id,model_run_id,event_uid,market,outcome,line,model_prob,odds_decimal,bookmaker,observed_at,decision_observed_at,event_start_at,created_at,closing_odds,clv,actual_outcome,settled_at,raw_model_prob,market_prob,market_coverage,market_observed_at,reasons_json) "
            "VALUES ('p1','missing-run','e1','mw','p1',NULL,0.6,2.0,'b','2026-03-01T10:00:00Z','2026-03-01T10:00:00Z','2026-03-01T12:00:00Z','2026-03-01T10:00:00Z',NULL,NULL,1,NULL,NULL,NULL,NULL,NULL,'[]')"
        )
        conn.execute(
            "INSERT INTO score_distributions(event_uid,model_run_id,provider,observed_at,distribution_json,p1_prob,blend_weight) "
            "VALUES ('e1','missing-run','empirical','2026-03-01T10:00:00Z','{}',0.5,0.5)"
        )
        conn.commit()

    res = maintenance.rebuild_db(src, out, overwrite=False)
    assert res["ok"] is True
    assert res["integrity_check"] == "ok"
    assert res["foreign_key_violations"] == 0
    assert res["sanitized"]["predictions.missing_run_set_null"] == 1
    assert res["sanitized"]["predictions.settled_missing_outcome_cleared"] == 1

    with sqlite_connection(out) as conn:
        row = conn.execute(
            "SELECT model_run_id, actual_outcome, settled_at FROM predictions WHERE prediction_id='p1'"
        ).fetchone()
        assert row == (None, None, None)
        assert conn.execute("SELECT COUNT(*) FROM score_distributions").fetchone()[0] == 0


def test_audit_db_reports_drift_and_orphans(tmp_path):
    db = tmp_path / "bet.sqlite"
    init_db(str(db))
    with sqlite_connection(db) as conn:
        conn.execute(
            "INSERT INTO model_runs(run_id,features_version,created_at,metrics_json) VALUES ('r1','v1','2026-03-01T00:00:00Z','{}')"
        )
        conn.execute(
            "INSERT INTO predictions(prediction_id,model_run_id,event_uid,market,outcome,line,model_prob,odds_decimal,bookmaker,observed_at,decision_observed_at,event_start_at,created_at,closing_odds,clv,actual_outcome,settled_at,raw_model_prob,market_prob,market_coverage,market_observed_at,reasons_json) "
            "VALUES ('p1','missing-run','e1','mw','p1',NULL,0.6,2.0,'b','2026-03-01 10:00:00','2026-03-01T10:00:00Z','2026-03-01T12:00:00Z','2026-03-01T10:00:00Z',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'[]')"
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) "
            "VALUES ('orphan','e1','mw','p1',0.6,2.0,1,0.16,0.5,NULL,'2026-03-02T00:00:00Z')"
        )
        conn.commit()

    res = maintenance.audit_db(db)
    assert res["ok"] is True
    assert res["integrity_check"] == "ok"
    assert res["row_counts"]["predictions"] == 1
    assert res["timestamp_drift"]["predictions.observed_at"] == 1
    assert res["orphans"]["prediction_outcomes.missing_prediction"] == 1
    assert res["orphans"]["predictions.missing_run"] == 1
    assert res["duplicate_event_groups"] == 0
    assert res["duplicate_event_conflicts"] == 0


def test_rebuild_db_deletes_orphan_event_observations(tmp_path):
    src = tmp_path / "src-obs.sqlite"
    out = tmp_path / "out-obs.sqlite"
    Repository(str(src))
    with sqlite_connection(src) as conn:
        # Legacy/auxiliary table not created by the core schema.
        conn.execute(
            """
            CREATE TABLE event_observations (
                event_uid TEXT NOT NULL,
                source TEXT NOT NULL,
                source_event_id TEXT,
                source_scope TEXT NOT NULL DEFAULT 'live',
                observed_at TEXT NOT NULL,
                status TEXT,
                score_json TEXT,
                payload_hash TEXT,
                PRIMARY KEY (event_uid, source, observed_at, payload_hash)
            )
            """
        )
        conn.execute(
            "INSERT INTO event_observations(event_uid, source, observed_at, payload_hash) "
            "VALUES ('missing-event', 'flashscore', '2026-03-01T00:00:00+00:00', 'h1')"
        )
        conn.commit()

    res = maintenance.rebuild_db(src, out, overwrite=False)

    assert res["ok"] is True
    assert res["sanitized"]["event_observations.missing_event_deleted"] == 1
    with sqlite_connection(out) as conn:
        assert conn.execute("SELECT COUNT(*) FROM event_observations").fetchone()[0] == 0
