"""Extra repository coverage: legacy migrations, corrections, status branches."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from _sqlite import sqlite_connection
from betdash.db.repository import (
    AdapterHealth,
    Repository,
    Snapshot,
    _decode_score_distribution,
    _encode_score_distribution,
    _snapshot_from_row,
)
from betdash.normalize.models import CanonicalEvent
from betdash.results.ingest import ResultRow

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def make_snapshot(**overrides) -> Snapshot:
    values = dict(
        event_uid="e1",
        bookmaker="pari",
        market="match_winner",
        outcome="p1",
        odds_decimal=2.0,
        observed_at=NOW,
        source_event_id="p1",
        adapter_version="1",
        is_live=False,
    )
    values.update(overrides)
    return Snapshot(**values)


def make_event(**overrides) -> CanonicalEvent:
    values = dict(
        event_uid="e1",
        sport="tennis",
        league="ATP",
        participant_ids=("a", "b"),
        start_at=NOW,
        mapping_confidence=1.0,
    )
    values.update(overrides)
    return CanonicalEvent(**values)


def test_score_distribution_tuple_keys_round_trip():
    encoded = _encode_score_distribution({((6, 4), (7, 5)): 0.25, "plain": 0.5})

    assert encoded == {"6-4|7-5": 0.25, "plain": 0.5}
    decoded = _decode_score_distribution(encoded)
    assert decoded[((6, 4), (7, 5))] == 0.25
    assert decoded["plain"] == 0.5


def test_decode_score_distribution_keeps_unparseable_keys():
    decoded = _decode_score_distribution({"a-b": 1.0, "x|y": 2.0})

    assert decoded == {"a-b": 1.0, "x|y": 2.0}


def test_snapshot_from_row_rejects_missing_observed_at():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    try:
        connection.execute(
            """
            CREATE TABLE odds_snapshots (
                event_uid TEXT, bookmaker TEXT, market TEXT, outcome TEXT,
                odds_decimal REAL, observed_at TEXT, source_event_id TEXT,
                adapter_version TEXT, is_live INTEGER
            )
            """
        )
        connection.execute(
            "INSERT INTO odds_snapshots VALUES ('e1', 'pari', 'm', 'p1', 2.0, NULL, 's', 'v', 0)"
        )
        row = connection.execute("SELECT * FROM odds_snapshots").fetchone()

        with pytest.raises(ValueError, match="observed_at missing"):
            _snapshot_from_row(row)
    finally:
        connection.close()


def test_ready_key_is_none_when_path_cannot_resolve(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))

    def unresolvable(self, *args, **kwargs):
        raise OSError("cannot resolve")

    monkeypatch.setattr(Path, "resolve", unresolvable)

    assert repo._ready_key() is None
    assert repo._schema_ready() is False
    repo._mark_schema_ready()  # no-op, must not raise


def test_model_runs_decodes_metrics_and_skips_bad_json(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    with sqlite_connection(repo.path) as conn:
        conn.executemany(
            "INSERT INTO model_runs(run_id, features_version, created_at, metrics_json) "
            "VALUES (?, ?, ?, ?)",
            [
                ("run-1", "v1", "2026-03-01T10:00:00+00:00", json.dumps({"auc": 0.7})),
                ("run-2", "v1", "2026-03-01T11:00:00+00:00", "not json"),
                ("run-3", "v1", "2026-03-01T12:00:00+00:00", json.dumps([1, 2])),
                ("run-4", "v1", "2026-03-01T13:00:00+00:00", None),
            ],
        )

    runs = repo.model_runs(limit=10)

    assert [run["run_id"] for run in runs] == ["run-4", "run-3", "run-2", "run-1"]
    metrics = {run["run_id"]: run["metrics"] for run in runs}
    assert metrics["run-1"] == {"auc": 0.7}
    assert metrics["run-2"] == {}
    assert metrics["run-3"] == {}
    assert metrics["run-4"] == {}
    assert repo.model_runs(limit=0) == []


def test_status_reports_age_for_naive_snapshot_timestamp(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.save_snapshots([make_snapshot(observed_at=datetime(2026, 3, 1, 12, 0))])

    payload = repo.status()

    assert payload["ok"] is True
    assert payload["last_snapshot_at"].startswith("2026-03-01T12:00:00")
    assert payload["snapshot_age_minutes"] is not None


def test_status_tolerates_unparseable_last_snapshot_timestamp(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    with sqlite_connection(repo.path) as conn:
        conn.execute(
            "INSERT INTO odds_snapshots "
            "(event_uid, bookmaker, market, outcome, odds_decimal, observed_at, adapter_version) "
            "VALUES ('e1', 'pari', 'm', 'p1', 2.0, 'not-a-date', 'v')"
        )

    payload = repo.status()

    assert payload["last_snapshot_at"] == "not-a-date"
    assert payload["snapshot_age_minutes"] is None


def test_status_recomputes_adapter_freshness_and_flags_stale(tmp_path):
    now = datetime.now(timezone.utc)
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.upsert_adapter_health(
        AdapterHealth("pari", "ok", now - timedelta(days=8), 0, "json_family/1")
    )
    repo.upsert_adapter_health(
        AdapterHealth("bettery", "ok", now - timedelta(days=8), 0, "json_family/1")
    )
    repo.upsert_adapter_health(
        AdapterHealth("winline", "ok", now - timedelta(minutes=5), 0, "winline_ws/2")
    )

    payload = repo.status()

    assert payload["stale_adapters"] == 2
    assert set(payload["stale_adapter_names"]) == {"pari", "bettery"}
    by_name = {row["bookmaker"]: row for row in payload["adapters"]}
    assert by_name["winline"]["freshness_sec"] < 600
    assert by_name["pari"]["freshness_sec"] > 8 * 86400
    assert by_name["pari"]["stale"] is True

    # Doctor passes the currently polled adapters: decommissioned pari/bettery
    # health rows must not count as stale.
    payload = repo.status(expected_bookmakers=("fonbet", "winline"))
    assert payload["stale_adapters"] == 0
    assert payload["stale_adapter_names"] == []


def test_status_reports_missing_adapter_health_table(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    with sqlite_connection(repo.path) as conn:
        conn.execute("DROP TABLE adapter_health")

    payload = repo.status()

    assert payload["ok"] is False
    assert payload["db_readable"] is False
    assert "adapter_health" in payload["error"]


def test_status_reports_missing_count_tables(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    with sqlite_connection(repo.path) as conn:
        conn.execute("DROP TABLE predictions")
        conn.execute("DROP TABLE odds_snapshots")

    payload = repo.status()

    assert payload["ok"] is False
    assert payload["db_readable"] is False
    assert payload["last_snapshot_at"] is None
    assert payload["snapshot_age_minutes"] is None


def test_status_reports_unreadable_connection(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))

    class BrokenConnection:
        def execute(self, *args, **kwargs):
            raise sqlite3.OperationalError("cannot open database")

    @contextmanager
    def broken_connection(self, *, ensure_schema=True, read_only=False):
        yield BrokenConnection()

    monkeypatch.setattr(Repository, "connection", broken_connection)

    payload = repo.status()

    assert payload["ok"] is False
    assert payload["db_readable"] is False
    assert "cannot open" in payload["error"]


def test_status_reports_connection_setup_error(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))

    @contextmanager
    def failing_connection(self, *, ensure_schema=True, read_only=False):
        raise sqlite3.OperationalError("database went away")
        yield  # pragma: no cover

    monkeypatch.setattr(Repository, "connection", failing_connection)

    payload = repo.status()

    assert payload["ok"] is False
    assert payload["db_readable"] is False
    assert "database went away" in payload["error"]


def test_status_without_database_file(tmp_path):
    repo = Repository(str(tmp_path / "missing.sqlite"), init=False)

    payload = repo.status()

    assert payload["ok"] is True
    assert payload["db_exists"] is False
    assert payload["snapshots"] == 0


def test_empty_writes_are_noops(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))

    assert repo.save_snapshots([]) == 0
    assert repo.save_ingest_batch([], []) == 0
    assert repo.save_predictions([]) == 0
    assert repo.save_score_distributions([]) == 0


def test_event_uids_with_snapshots_after(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.save_snapshots([make_snapshot()])
    with repo.connection() as conn:
        first_id = conn.execute("SELECT MAX(id) FROM odds_snapshots").fetchone()[0]

    repo.save_snapshots([make_snapshot(event_uid="e2", observed_at=NOW + timedelta(minutes=1))])

    assert repo.event_uids_with_snapshots_after(first_id) == {"e2"}
    assert repo.event_uids_with_snapshots_after(0) == {"e1", "e2"}


def test_replace_predictions_with_empty_rows_clears_run(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.save_predictions([{"event_uid": "e1", "model_run_id": "r1"}])
    assert len(repo.predictions_for_run("r1")) == 1

    assert repo.replace_predictions("r1", []) == 0

    assert repo.predictions_for_run("r1") == []

    assert repo.replace_predictions("r1", [{"event_uid": "e2", "model_run_id": "r1"}]) == 1
    assert [row["event_uid"] for row in repo.predictions_for_run("r1")] == ["e2"]


def test_save_score_distributions_defaults_observed_at(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    rows = [
        {
            "event_uid": "e1",
            "model_run_id": "r1",
            "provider": "empirical",
            "observed_at": None,
            "distribution": {((6, 4), (7, 5)): 1.0},
            "p1_prob": 0.6,
        }
    ]

    assert repo.save_score_distributions(rows) == 1
    [stored] = repo.score_distributions(event_uid="e1")

    assert stored["observed_at"]
    assert stored["distribution"] == {((6, 4), (7, 5)): 1.0}


def test_save_result_rejects_same_pair_under_another_event_uid(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    assert repo.save_result("e1", ResultRow("A", "B", "2026-03-01", "2-0", "ATP")) is True

    # Same normalized pair, date and source: storing it again would double Elo.
    assert repo.save_result("e2", ResultRow("A.", "B", "2026-03-01", "2-1", "ATP")) is False


def test_record_correction_appends_once_and_counts(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    assert repo.save_snapshots([make_snapshot()]) == 1
    with repo.connection() as conn:
        supersedes = conn.execute("SELECT id FROM odds_snapshots").fetchone()["id"]

    correction = make_snapshot(odds_decimal=2.2, line=21.5, correction_type="provider")
    first = repo.record_correction(correction, supersedes)

    assert first > supersedes
    # Re-recording the same correction is idempotent and returns the stored id.
    assert repo.record_correction(correction, supersedes) == first
    assert repo.correction_counts_by_bookmaker() == {"pari": 1}


def test_snapshot_history_filters_by_line(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.save_snapshots([make_snapshot(), make_snapshot(outcome="p2", line=21.5, odds_decimal=1.9)])

    assert [snap.outcome for snap in repo.snapshot_history("e1", line=21.5)] == ["p2"]
    assert [snap.outcome for snap in repo.snapshot_history("e1", line=None)] == ["p1"]


def test_adapter_health_legacy_upsert_and_partial_args(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))

    assert repo.adapter_health("pari", "ok", NOW, 2, "v1") is None
    [health] = repo.list_adapter_health()
    assert health.error_count == 2
    assert health.status == "ok"

    with pytest.raises(TypeError, match="adapter_health upsert requires"):
        repo.adapter_health(bookmaker="pari")


def test_health_alias_returns_adapter_rows(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.upsert_adapter_health(AdapterHealth("pari", "ok", NOW, 0, "v1"))

    assert repo.health() == repo.list_adapter_health()


def test_set_market_close_at_updates_canonical_event(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.upsert_canonical_event(make_event())
    close = NOW + timedelta(hours=2)

    repo.set_market_close_at("e1", close)

    assert repo.market_close_at("e1") == close


def test_events_for_resolution_skips_rows_without_start_at(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.upsert_canonical_event(make_event(event_uid="good"))
    with sqlite_connection(repo.path) as conn:
        conn.execute("ALTER TABLE canonical_events RENAME TO canonical_events_old")
        conn.execute(
            """
            CREATE TABLE canonical_events (
                event_uid TEXT PRIMARY KEY,
                sport TEXT NOT NULL,
                league TEXT NOT NULL,
                participant_ids TEXT NOT NULL,
                start_at TEXT,
                mapping_confidence REAL NOT NULL,
                market_close_at TEXT
            )
            """
        )
        conn.execute("INSERT INTO canonical_events SELECT * FROM canonical_events_old")
        conn.execute(
            "INSERT INTO canonical_events VALUES "
            "('legacy', 'tennis', 'ATP', '[\"a\", \"b\"]', NULL, 0.5, NULL)"
        )
        conn.execute("DROP TABLE canonical_events_old")

    events = repo.events_for_resolution()

    assert [event.event_uid for event in events] == ["good"]


def test_results_filter_by_event_uid(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    assert repo.save_result("e1", ResultRow("A", "B", "2026-03-01", "2-0", "ATP")) is True
    assert repo.save_result("e2", ResultRow("C", "D", "2026-03-01", "2-1", "ATP")) is True

    assert [row["event_uid"] for row in repo.results("e1")] == ["e1"]
    assert len(repo.results()) == 2


def test_legacy_schema_columns_are_restored(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    with sqlite_connection(repo.path) as conn:
        conn.execute("ALTER TABLE odds_snapshots DROP COLUMN line")
        conn.execute("ALTER TABLE results DROP COLUMN comment")
        conn.execute("ALTER TABLE bets DROP COLUMN risk_status")
        conn.execute("ALTER TABLE bets DROP COLUMN risk_reasons")
        conn.execute("ALTER TABLE adapter_health DROP COLUMN parse_errors")
        conn.execute("ALTER TABLE canonical_events DROP COLUMN market_close_at")
        conn.execute("ALTER TABLE score_distributions DROP COLUMN blend_weight")

    with repo.connection() as conn:
        columns = {
            table: {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for table in (
                "odds_snapshots",
                "results",
                "bets",
                "adapter_health",
                "canonical_events",
                "score_distributions",
            )
        }

    assert "line" in columns["odds_snapshots"]
    assert "comment" in columns["results"]
    assert {"risk_status", "risk_reasons"} <= columns["bets"]
    assert "parse_errors" in columns["adapter_health"]
    assert "market_close_at" in columns["canonical_events"]
    assert "blend_weight" in columns["score_distributions"]


def test_predictions_tolerates_malformed_reasons_json(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    rows = [
        {"event_uid": "e1", "model_run_id": "r1", "reasons_json": "{broken"},
        {"event_uid": "e2", "model_run_id": "r1", "reasons_json": '{"not": "a list"}'},
        {"event_uid": "e3", "model_run_id": "r1", "reasons": ["edge", " ", ""]},
    ]

    assert repo.save_predictions(rows) == 3
    stored = {row["event_uid"]: row["reasons"] for row in repo.predictions("r1")}

    assert stored == {"e1": [], "e2": [], "e3": ["edge"]}
