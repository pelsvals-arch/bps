from __future__ import annotations

import sqlite3

import pytest

from betdash.db import maintenance


class _Cursor:
    def __init__(self, row: tuple | None = None, rowcount: int = 0) -> None:
        self._row = row
        self.rowcount = rowcount

    def fetchone(self) -> tuple | None:
        return self._row


class _Conn:
    def __init__(self, results: list[object]) -> None:
        self.results = list(results)
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.statements: list[str] = []

    def execute(self, sql: str, params: tuple = ()) -> _Cursor:
        self.statements.append(sql)
        item = self.results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item  # type: ignore[return-value]

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    sleeps: list[float] = []
    monkeypatch.setattr(maintenance.time, "sleep", sleeps.append)
    return sleeps


def test_execute_busy_retry_retries_locked_then_succeeds(_no_sleep: list[float]) -> None:
    cursor = _Cursor()
    conn = _Conn([sqlite3.OperationalError("database is locked"), cursor])

    assert maintenance._execute_busy_retry(conn, "SELECT 1") is cursor
    assert _no_sleep == [0.5]


def test_execute_busy_retry_reraises_non_busy_errors(_no_sleep: list[float]) -> None:
    conn = _Conn([sqlite3.OperationalError("disk I/O error")])

    with pytest.raises(sqlite3.OperationalError):
        maintenance._execute_busy_retry(conn, "SELECT 1")
    assert _no_sleep == []


def test_execute_busy_retry_gives_up_after_last_attempt(_no_sleep: list[float]) -> None:
    conn = _Conn([sqlite3.OperationalError("database is busy")] * maintenance._RETRY_ATTEMPTS)

    with pytest.raises(sqlite3.OperationalError):
        maintenance._execute_busy_retry(conn, "SELECT 1")
    assert _no_sleep == [0.5, 1.0]


def test_delete_expired_retries_and_commits(_no_sleep: list[float]) -> None:
    conn = _Conn([sqlite3.OperationalError("database is locked"), _Cursor(rowcount=5)])

    assert maintenance._delete_expired(conn, "cutoff") == 5
    assert conn.rollbacks == 1
    assert conn.commits == 1


def test_delete_expired_reraises_non_busy_errors() -> None:
    conn = _Conn([sqlite3.OperationalError("disk I/O error")])

    with pytest.raises(sqlite3.OperationalError):
        maintenance._delete_expired(conn, "cutoff")
    assert conn.rollbacks == 1


def test_delete_expired_raises_when_always_locked(_no_sleep: list[float]) -> None:
    conn = _Conn([sqlite3.OperationalError("database is locked")] * maintenance._RETRY_ATTEMPTS)

    with pytest.raises(sqlite3.OperationalError):
        maintenance._delete_expired(conn, "cutoff")
    assert conn.rollbacks == maintenance._RETRY_ATTEMPTS


def test_compact_returns_false_on_checkpoint_error() -> None:
    assert maintenance._compact(_Conn([sqlite3.OperationalError("locked")])) is False


def test_compact_skips_vacuum_when_checkpoint_is_busy() -> None:
    conn = _Conn([_Cursor(row=(1,))])

    assert maintenance._compact(conn) is False
    assert not any("VACUUM" in statement for statement in conn.statements)


def test_compact_returns_false_on_vacuum_error() -> None:
    conn = _Conn([_Cursor(row=(0,)), sqlite3.OperationalError("database is locked")])

    assert maintenance._compact(conn) is False


def test_compact_vacuums_when_free() -> None:
    conn = _Conn([_Cursor(row=(0,)), _Cursor()])

    assert maintenance._compact(conn) is True
    assert conn.commits == 1


def test_prune_reports_locked_count(
    tmp_path, monkeypatch: pytest.MonkeyPatch, _no_sleep: list[float]
) -> None:
    db = tmp_path / "betdash.sqlite"
    db.touch()
    conn = _Conn([sqlite3.OperationalError("database is locked")] * maintenance._RETRY_ATTEMPTS)
    monkeypatch.setattr(maintenance, "_connect", lambda path: conn)

    result = maintenance.prune_old_snapshots(db, keep_days=7)

    assert result["ok"] is False
    assert result["error"] == "database_locked"
    assert result["deleted"] == 0
    assert conn.closed is True


def test_prune_reraises_non_busy_count_error(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "betdash.sqlite"
    db.touch()
    conn = _Conn([sqlite3.OperationalError("disk I/O error")])
    monkeypatch.setattr(maintenance, "_connect", lambda path: conn)

    with pytest.raises(sqlite3.OperationalError):
        maintenance.prune_old_snapshots(db, keep_days=7)
    assert conn.closed is True


def test_prune_rejects_non_positive_keep_days(tmp_path) -> None:
    result = maintenance.prune_old_snapshots(tmp_path / "missing.sqlite", keep_days=0)
    assert result == {"ok": False, "error": "keep_days_must_be_positive"}


def test_prune_reports_missing_database(tmp_path) -> None:
    result = maintenance.prune_old_snapshots(tmp_path / "missing.sqlite", keep_days=7)
    assert result["ok"] is False
    assert result["error"] == "db_not_found"


def test_prune_reraises_non_busy_delete_error(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "betdash.sqlite"
    db.touch()
    conn = _Conn([_Cursor(row=(1,)), sqlite3.OperationalError("disk I/O error")])
    monkeypatch.setattr(maintenance, "_connect", lambda path: conn)

    with pytest.raises(sqlite3.OperationalError):
        maintenance.prune_old_snapshots(db, keep_days=7, vacuum=False)
    assert conn.closed is True


def test_prune_reports_locked_delete(
    tmp_path, monkeypatch: pytest.MonkeyPatch, _no_sleep: list[float]
) -> None:
    db = tmp_path / "betdash.sqlite"
    db.touch()
    conn = _Conn(
        [_Cursor(row=(3,))]
        + [sqlite3.OperationalError("database is locked")] * maintenance._RETRY_ATTEMPTS
    )
    monkeypatch.setattr(maintenance, "_connect", lambda path: conn)

    result = maintenance.prune_old_snapshots(db, keep_days=7, vacuum=False)

    assert result["ok"] is False
    assert result["error"] == "database_locked"
    assert result["candidates"] == 3
    assert conn.closed is True
