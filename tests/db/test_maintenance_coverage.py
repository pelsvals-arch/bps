from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from betdash.db import maintenance
from betdash.db.maintenance import (
    _delete_where,
    _sackmann_date,
    audit_db,
    cleanup_orphans,
    compact_snapshots,
    normalize_timestamps,
    prune_inactive_players,
    prune_prediction_artifacts,
    rebuild_db,
)
from betdash.db.repository import Repository


def _repo(tmp_path, name="t.sqlite") -> tuple[Repository, object]:
    db = tmp_path / name
    return Repository(str(db)), db


class _Cursor:
    def __init__(self, *, rows=(), rowcount=0):
        self._rows = list(rows)
        self.rowcount = rowcount

    def __iter__(self):
        return iter(list(self._rows))

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


# ---------------------------------------------------------------------------
# _delete_where retry loop
# ---------------------------------------------------------------------------


def test_delete_where_retries_busy_then_succeeds(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(maintenance.time, "sleep", lambda s: sleeps.append(s))
    attempts = {"n": 0}

    class FakeConn:
        rollbacks = 0

        def execute(self, sql, params=()):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise sqlite3.OperationalError("database is locked")
            return _Cursor(rowcount=3)

        def commit(self):
            pass

        def rollback(self):
            FakeConn.rollbacks += 1

    conn = FakeConn()
    assert _delete_where(conn, "t", "x = ?", (1,)) == 3
    assert FakeConn.rollbacks == 2
    assert len(sleeps) == 2


def test_delete_where_reraises_non_busy(monkeypatch):
    monkeypatch.setattr(maintenance.time, "sleep", lambda s: None)

    class FakeConn:
        def execute(self, sql, params=()):
            raise sqlite3.OperationalError("no such table: t")

        def commit(self):
            pass

        def rollback(self):
            pass

    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        _delete_where(FakeConn(), "t", "x = ?", (1,))


# ---------------------------------------------------------------------------
# prune_prediction_artifacts branches
# ---------------------------------------------------------------------------


def test_prune_artifacts_rejects_bad_keep_days_and_missing_db(tmp_path):
    assert prune_prediction_artifacts(tmp_path / "x.sqlite", keep_days=0)["error"] == (
        "keep_days_must_be_positive"
    )
    assert prune_prediction_artifacts(tmp_path / "missing.sqlite")["error"] == "db_not_found"


def test_prune_artifacts_dry_run_counts_without_deleting(tmp_path):
    repo, db = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,"
            "model_prob,actual,brier,log_loss,settled_at) VALUES "
            "('p1','e1','match_winner','p1',0.6,1,0.1,0.2,'2020-01-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO score_distributions(event_uid,model_run_id,provider,observed_at,"
            "distribution_json,p1_prob) VALUES "
            "('e1','run-x','blend','2020-01-01T00:00:00+00:00','{}',0.5)"
        )
        conn.commit()

    res = prune_prediction_artifacts(db, keep_days=90, dry_run=True)

    assert res["ok"] is True
    assert res["candidates"]["prediction_outcomes"] == 1
    assert res["candidates"]["score_distributions"] == 1
    assert all(v == 0 for v in res["deleted"].values())
    with repo.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM prediction_outcomes").fetchone()[0] == 1


def test_prune_artifacts_locked_count_reported(tmp_path, monkeypatch):
    _, db = _repo(tmp_path)

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(maintenance, "_execute_busy_retry", locked)
    res = prune_prediction_artifacts(db, keep_days=90)
    assert res["ok"] is False
    assert res["error"] == "database_locked"


def test_prune_artifacts_locked_delete_reported(tmp_path, monkeypatch):
    repo, db = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,"
            "model_prob,actual,brier,log_loss,settled_at) VALUES "
            "('p1','e1','match_winner','p1',0.6,1,0.1,0.2,'2020-01-01T00:00:00+00:00')"
        )
        conn.commit()

    def locked_delete(conn, table, where, params):
        raise sqlite3.OperationalError("database is busy")

    monkeypatch.setattr(maintenance, "_delete_where", locked_delete)
    res = prune_prediction_artifacts(db, keep_days=90)
    assert res["ok"] is False
    assert res["error"] == "database_locked"


def test_missing_db_guards(tmp_path):
    missing = tmp_path / "missing.sqlite"
    assert normalize_timestamps(missing)["error"] == "db_not_found"
    assert cleanup_orphans(missing)["error"] == "db_not_found"
    assert compact_snapshots(missing)["error"] == "db_not_found"
    assert rebuild_db(missing, tmp_path / "out.sqlite")["error"] == "db_not_found"


# ---------------------------------------------------------------------------
# normalize_timestamps fake-conn branches
# ---------------------------------------------------------------------------


class _NormalizeFakeConn:
    def __init__(self, mode: str):
        self.mode = mode
        self.rolled_back = False
        self.closed = False

    def execute(self, sql, params=()):
        if sql.startswith("PRAGMA table_info"):
            if self.mode == "pragma-error":
                raise sqlite3.OperationalError("no such table: x")
            return _Cursor(rows=[("0", "observed_at")])
        raise RuntimeError("select boom")

    def commit(self):
        pass

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def test_normalize_skips_tables_whose_pragma_fails(tmp_path, monkeypatch):
    db = tmp_path / "t.sqlite"
    db.touch()
    Repository(str(db))
    fake = _NormalizeFakeConn("pragma-error")
    monkeypatch.setattr(maintenance, "_connect", lambda path: fake)

    res = normalize_timestamps(db)

    assert res["ok"] is True
    assert res["updated"] == {}
    assert fake.closed is True


def test_normalize_rolls_back_and_reraises(tmp_path, monkeypatch):
    db = tmp_path / "t.sqlite"
    db.touch()
    Repository(str(db))
    fake = _NormalizeFakeConn("select-error")
    monkeypatch.setattr(maintenance, "_connect", lambda path: fake)

    with pytest.raises(RuntimeError, match="select boom"):
        normalize_timestamps(db)
    assert fake.rolled_back is True


# ---------------------------------------------------------------------------
# cleanup_orphans branches
# ---------------------------------------------------------------------------


def test_cleanup_clears_settled_missing_outcome(tmp_path):
    repo, db = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,"
            "observed_at,actual_outcome,settled_at) VALUES "
            "('p1','e1','match_winner','p1',0.6,'2026-01-01T00:00:00+00:00',1,"
            "'2026-01-02T00:00:00+00:00')"
        )
        conn.commit()

    res = cleanup_orphans(db, dry_run=False)

    assert res["updated"]["predictions.settled_missing_outcome_cleared"] == 1
    with repo.connection() as conn:
        row = conn.execute("SELECT actual_outcome, settled_at FROM predictions").fetchone()
    assert row[0] is None and row[1] is None


def test_cleanup_tolerates_missing_outcomes_table(tmp_path):
    repo, db = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DROP TABLE prediction_outcomes")
        conn.commit()

    res = cleanup_orphans(db, dry_run=True)

    assert res["ok"] is True
    assert res["deleted"]["prediction_outcomes.missing_prediction"] == 0
    assert res["updated"] == {}


def test_cleanup_reports_missing_snapshots_table_as_zero_orphans(tmp_path):
    repo, db = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DROP TABLE odds_snapshots")
        conn.commit()

    res = cleanup_orphans(db, dry_run=True)

    assert res["orphans"]["odds_snapshots.missing_event_ref"] == 0


def test_cleanup_reraises_non_missing_table_errors(tmp_path, monkeypatch):
    _, db = _repo(tmp_path)

    class FakeConn:
        def execute(self, sql, params=()):
            raise sqlite3.OperationalError("disk I/O error")

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(maintenance, "_connect", lambda path: FakeConn())
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        cleanup_orphans(db)


# ---------------------------------------------------------------------------
# compact_snapshots fake-conn branches
# ---------------------------------------------------------------------------


class _CompactFakeConn:
    def __init__(
        self,
        *,
        busy_events: bool = False,
        busy_delete: bool = False,
        events_error: str = "database is locked",
        delete_error: str = "database is locked",
    ):
        self.busy_events = busy_events
        self.busy_delete = busy_delete
        self.events_error = events_error
        self.delete_error = delete_error
        self.index_calls = 0
        self.total_changes = 0
        self.closed = False

    def execute(self, sql, params=()):
        if "DISTINCT event_uid" in sql:
            if self.busy_events:
                raise sqlite3.OperationalError(self.events_error)
            return _Cursor(rows=[("e1",)])
        if "PRAGMA index_list(odds_snapshots)" in sql:
            self.index_calls += 1
            if self.index_calls == 1:
                return _Cursor(rows=[("idx", "idx_odds_snapshots_unique_key", 1)])
            raise sqlite3.OperationalError("index_list unavailable")
        if sql.startswith("DELETE FROM odds_snapshots"):
            if self.busy_delete:
                raise sqlite3.OperationalError(self.delete_error)
            return _Cursor(rowcount=0)
        if "SELECT COUNT(*) FROM odds_snapshots" in sql:
            return _Cursor(rows=[(7,)])
        if "COUNT(*)" in sql:
            return _Cursor(rows=[(1,)])
        return _Cursor()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        self.closed = True


def test_compact_busy_events_query_returns_locked(tmp_path, monkeypatch):
    _, db = _repo(tmp_path)
    monkeypatch.setattr(maintenance, "_connect", lambda path: _CompactFakeConn(busy_events=True))

    res = compact_snapshots(db, dry_run=False)

    assert res["ok"] is False
    assert res["error"] == "database_locked"


def test_compact_busy_delete_returns_locked_with_counts(tmp_path, monkeypatch):
    _, db = _repo(tmp_path)
    monkeypatch.setattr(maintenance, "_connect", lambda path: _CompactFakeConn(busy_delete=True))

    res = compact_snapshots(db, dry_run=False)

    assert res["ok"] is False
    assert res["error"] == "database_locked"
    assert res["candidates"] == 1
    assert res["deleted"] == 0


def test_compact_index_list_failure_keeps_unique_index(tmp_path, monkeypatch):
    _, db = _repo(tmp_path)
    monkeypatch.setattr(maintenance, "_connect", lambda path: _CompactFakeConn())

    res = compact_snapshots(db, dry_run=False)

    assert res["ok"] is True
    assert res["indexes_dropped"] == 0
    assert res["remaining"] == 7


# ---------------------------------------------------------------------------
# _sackmann_date
# ---------------------------------------------------------------------------


def test_sackmann_date_parsing():
    assert _sackmann_date("20260101") == "20260101"
    assert _sackmann_date(20260101) == "20260101"
    assert _sackmann_date(None) is None
    assert _sackmann_date("") is None
    assert _sackmann_date("2026") is None
    assert _sackmann_date("abcdefgh") is None
    assert _sackmann_date("20261301") is None
    assert _sackmann_date(" 20260101 ") == "20260101"


# ---------------------------------------------------------------------------
# rebuild_db branches
# ---------------------------------------------------------------------------


def test_rebuild_rejects_existing_output_without_overwrite(tmp_path):
    _, db = _repo(tmp_path)
    out = tmp_path / "out.sqlite"
    out.touch()

    res = rebuild_db(db, out)

    assert res["error"] == "output_exists"
    res2 = rebuild_db(db, out, overwrite=True)
    assert res2["ok"] is True


def test_rebuild_corrupt_source_raises(tmp_path):
    src = tmp_path / "corrupt.sqlite"
    src.write_bytes(b"not a database" * 64)

    with pytest.raises(sqlite3.DatabaseError):
        rebuild_db(src, tmp_path / "out.sqlite")


def test_rebuild_batch_flush_counts_skipped_duplicates(tmp_path):
    repo, db = _repo(tmp_path)
    with repo.connection() as conn:
        # Source table without the PK: 5001 duplicate rows collapse to 1 in
        # the rebuild schema (INSERT OR IGNORE), exercising batch flush+skip.
        conn.execute("DROP TABLE score_distributions")
        conn.execute(
            "CREATE TABLE score_distributions(event_uid TEXT, model_run_id TEXT,"
            " provider TEXT, observed_at TEXT, distribution_json TEXT, p1_prob REAL,"
            " blend_weight REAL)"
        )
        conn.executemany(
            "INSERT INTO score_distributions VALUES "
            "('e1','run-1','blend','2026-01-01T00:00:00+00:00','{}',0.5,0.5)",
            [()] * 5001,
        )
        conn.commit()

    res = rebuild_db(db, tmp_path / "out.sqlite")

    assert res["ok"] is True
    assert res["copied"]["score_distributions"] == 1
    assert res["skipped_fk"]["score_distributions"] == 5000


# ---------------------------------------------------------------------------
# audit_db branches
# ---------------------------------------------------------------------------


def test_audit_duplicate_groups_error_sets_none(tmp_path, monkeypatch):
    _, db = _repo(tmp_path)

    def boom(conn):
        raise sqlite3.Error("groups unavailable")

    monkeypatch.setattr("betdash.db.canonical_dedup.groups", boom)
    res = audit_db(db)

    assert res["duplicate_event_groups"] is None
    assert res["duplicate_event_conflicts"] is None


def test_audit_orphan_check_skips_missing_results_table(tmp_path):
    repo, db = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DROP TABLE results")
        conn.commit()

    res = audit_db(db)

    assert res["ok"] is True
    assert "prediction_result_links.missing_result" not in res["orphans"]


def test_audit_reports_redundant_unique_index(tmp_path):
    repo, db = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_odds_snapshots_unique_key ON odds_snapshots(event_uid)"
        )
        conn.commit()

    res = audit_db(db)

    assert "idx_odds_snapshots_unique_key" in res["redundant_indexes"].get("odds_snapshots", [])


# ---------------------------------------------------------------------------
# prune_inactive_players branches
# ---------------------------------------------------------------------------


def _sackmann_db(tmp_path, rows):
    from betdash.data.sackmann import ensure_sackmann_tables

    repo, db = _repo(tmp_path, "players.sqlite")
    with repo.connection() as conn:
        ensure_sackmann_tables(conn)
        for date, winner, loser in rows:
            conn.execute(
                "INSERT INTO sackmann_matches(tour, tourney_id, tourney_name, surface,"
                " tourney_date, match_num, winner_name, loser_name)"
                " VALUES ('ATP', 't1', 'T', 'Hard', ?, 1, ?, ?)",
                (date, winner, loser),
            )
        conn.commit()
    return db


def test_prune_inactive_players_skips_invalid_dates_and_empty_names(tmp_path):
    db = _sackmann_db(
        tmp_path,
        [
            ("20240101", "Old One", "Old Two"),
            ("baddate", "Old One", "Old Two"),
            ("20261301", "Old One", "Old Two"),
            ("20240202", "", "Old Two"),
            ("20260101", "Active One", "Active Two"),
        ],
    )

    res = prune_inactive_players(db, inactive_days=540, dry_run=True)

    assert res["ok"] is True
    assert res["candidates"] == 1


def test_prune_inactive_players_vacuum_after_delete(tmp_path):
    db = _sackmann_db(
        tmp_path,
        [
            ("20240101", "Old One", "Old Two"),
            ("20260101", "Active One", "Active Two"),
        ],
    )

    res = prune_inactive_players(db, inactive_days=540, dry_run=False, vacuum=True)

    assert res["deleted"] == 1
    assert res["vacuumed"] is True


class _PlayersFakeConn:
    def __init__(
        self,
        *,
        delete_locked: bool = False,
        union_fails: bool = False,
        delete_error: str = "database is locked",
    ):
        self.delete_locked = delete_locked
        self.union_fails = union_fails
        self.delete_error = delete_error
        self.total_changes = 0
        self.rolled_back = False

    def execute(self, sql, params=()):
        if "UNION" in sql:
            if self.union_fails:
                raise sqlite3.OperationalError("no such table: sackmann_matches")
            return _Cursor(rows=[("Active One",), ("Active Two",)])
        return _Cursor(
            rows=[
                ("20240101", "Old One", "Old Two"),
                ("20260101", "Active One", "Active Two"),
            ]
        )

    def executemany(self, sql, seq):
        if self.delete_locked:
            raise sqlite3.OperationalError(self.delete_error)
        self.total_changes += len(seq)

    def commit(self):
        pass

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


def test_prune_inactive_players_locked_delete(tmp_path, monkeypatch):
    db = tmp_path / "players.sqlite"
    db.touch()
    Repository(str(db))
    fake = _PlayersFakeConn(delete_locked=True)
    monkeypatch.setattr(maintenance, "_connect", lambda path: fake)

    res = prune_inactive_players(db, inactive_days=540, dry_run=False)

    assert res["ok"] is False
    assert res["error"] == "database_locked"
    assert res["candidates"] == 1
    assert fake.rolled_back is True


def test_prune_inactive_players_remaining_query_failure_counts_all_stale(tmp_path, monkeypatch):
    db = tmp_path / "players.sqlite"
    db.touch()
    Repository(str(db))
    fake = _PlayersFakeConn(union_fails=True)
    monkeypatch.setattr(maintenance, "_connect", lambda path: fake)

    res = prune_inactive_players(db, inactive_days=540, dry_run=False)

    assert res["ok"] is True
    assert res["deleted"] == 1
    assert res["players_removed"] == 2


def test_prune_inactive_players_missing_db_and_bad_window(tmp_path):
    assert prune_inactive_players(tmp_path / "missing.sqlite")["error"] == "db_not_found"
    assert (
        prune_inactive_players(tmp_path / "missing.sqlite", inactive_days=0)["error"]
        == "inactive_days_must_be_positive"
    )


def test_compact_missing_db_and_bad_batch(tmp_path):
    assert compact_snapshots(tmp_path / "missing.sqlite")["error"] == "db_not_found"
    _, db = _repo(tmp_path)
    assert compact_snapshots(db, batch=0)["error"] == "batch_must_be_positive"


def test_fake_conn_sanity():
    # Guards the SimpleNamespace import used by other tests in this repo style.
    assert SimpleNamespace(x=1).x == 1


def test_delete_where_zero_attempts_returns_zero(monkeypatch):
    monkeypatch.setattr(maintenance, "_RETRY_ATTEMPTS", 0)

    class FakeConn:
        def execute(self, sql, params=()):
            raise AssertionError("must not be called")

    assert _delete_where(FakeConn(), "t", "x = ?", (1,)) == 0


def test_audit_db_missing_returns_error(tmp_path):
    assert audit_db(tmp_path / "missing.sqlite")["error"] == "db_not_found"


def test_prune_inactive_players_no_valid_dates(tmp_path):
    db = _sackmann_db(
        tmp_path,
        [
            ("baddate", "Old One", "Old Two"),
            ("20261301", "Old One", "Old Two"),
        ],
    )

    res = prune_inactive_players(db, inactive_days=540, dry_run=False)

    assert res["ok"] is True
    assert res["reference_date"] is None
    assert res["candidates"] == 0
    assert res["deleted"] == 0


def test_prune_inactive_players_nonbusy_delete_raises(tmp_path, monkeypatch):
    db = tmp_path / "players.sqlite"
    db.touch()
    Repository(str(db))
    fake = _PlayersFakeConn(delete_locked=True, delete_error="disk I/O error")
    monkeypatch.setattr(maintenance, "_connect", lambda path: fake)

    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        prune_inactive_players(db, inactive_days=540, dry_run=False)


def test_prune_artifacts_nonbusy_count_error_raises(tmp_path, monkeypatch):
    _, db = _repo(tmp_path)

    def disk_error(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(maintenance, "_execute_busy_retry", disk_error)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        prune_prediction_artifacts(db, keep_days=90)


def test_prune_artifacts_nonbusy_delete_error_raises(tmp_path, monkeypatch):
    repo, db = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,"
            "model_prob,actual,brier,log_loss,settled_at) VALUES "
            "('p1','e1','match_winner','p1',0.6,1,0.1,0.2,'2020-01-01T00:00:00+00:00')"
        )
        conn.commit()

    def disk_delete(conn, table, where, params):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(maintenance, "_delete_where", disk_delete)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        prune_prediction_artifacts(db, keep_days=90)


def test_cleanup_report_only_nonbusy_error_raises(tmp_path, monkeypatch):
    _, db = _repo(tmp_path)

    class FakeConn:
        def execute(self, sql, params=()):
            if "FROM odds_snapshots" in sql:
                raise sqlite3.OperationalError("disk I/O error")
            return _Cursor(rows=[(0,)])

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(maintenance, "_connect", lambda path: FakeConn())
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        cleanup_orphans(db, dry_run=True)


def test_compact_nonbusy_events_error_raises(tmp_path, monkeypatch):
    _, db = _repo(tmp_path)
    monkeypatch.setattr(
        maintenance,
        "_connect",
        lambda path: _CompactFakeConn(busy_events=True, events_error="disk I/O error"),
    )

    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        compact_snapshots(db, dry_run=False)


def test_compact_nonbusy_delete_error_raises(tmp_path, monkeypatch):
    _, db = _repo(tmp_path)
    monkeypatch.setattr(
        maintenance,
        "_connect",
        lambda path: _CompactFakeConn(busy_delete=True, delete_error="disk I/O error"),
    )

    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        compact_snapshots(db, dry_run=False)
