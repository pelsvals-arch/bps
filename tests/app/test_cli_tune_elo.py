from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from betdash.app import cli


def _rows() -> list[dict[str, object]]:
    return [
        {
            "tourney_date": f"2023{month:02d}{day:02d}",
            "surface": "hard",
            "winner_name": "Alpha",
            "loser_name": "Beta",
        }
        for month in range(1, 13)
        for day in range(1, 6)
    ]


class _FakeConnection:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def execute(self, statement: str):
        return SimpleNamespace(fetchall=lambda: self._rows)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class _FakeRepository:
    def __init__(self, path: str, init: bool = True) -> None:
        self.path = path

    def connection(self) -> _FakeConnection:
        return _FakeConnection(_rows())


def _invoke(args: list[str]):
    return CliRunner().invoke(cli.app, args)


def test_tune_elo_command_writes_config(monkeypatch, tmp_path: Path) -> None:
    db = tmp_path / "data" / "betdash.sqlite"
    monkeypatch.setattr(cli, "Repository", _FakeRepository)
    monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(db_path=str(db)))

    result = _invoke(["tune-elo", "--validation-start", "20230801"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["validation_start"] == "20230801"
    assert payload["best"]["k"] > 0
    assert 0.0 <= payload["best"]["surface_weight"] <= 1.0
    saved = json.loads((db.parent / "elo_tuning.json").read_text(encoding="utf-8"))
    assert saved["k"] == payload["best"]["k"]


def test_tune_elo_command_can_skip_writing(monkeypatch, tmp_path: Path) -> None:
    db = tmp_path / "data" / "betdash.sqlite"
    monkeypatch.setattr(cli, "Repository", _FakeRepository)
    monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(db_path=str(db)))

    result = _invoke(["tune-elo", "--validation-start", "20230801", "--no-write"])

    assert result.exit_code == 0, result.output
    assert not (db.parent / "elo_tuning.json").exists()


def test_tune_elo_command_reports_db_errors(monkeypatch, tmp_path: Path) -> None:
    import sqlite3

    def _broken_repository(path: str, init: bool = True) -> None:
        raise sqlite3.Error("database is locked")

    monkeypatch.setattr(cli, "Repository", _broken_repository)
    monkeypatch.setattr(
        cli, "Settings", lambda: SimpleNamespace(db_path=str(tmp_path / "locked.sqlite"))
    )

    result = _invoke(["tune-elo"])

    assert result.exit_code == 1
    assert "database is locked" in json.loads(result.output)["error"]


def test_tune_elo_command_reports_empty_history(monkeypatch, tmp_path: Path) -> None:
    class _EmptyRepository(_FakeRepository):
        def connection(self) -> _FakeConnection:
            return _FakeConnection([])

    monkeypatch.setattr(cli, "Repository", _EmptyRepository)
    monkeypatch.setattr(
        cli, "Settings", lambda: SimpleNamespace(db_path=str(tmp_path / "empty.sqlite"))
    )

    result = _invoke(["tune-elo"])

    assert result.exit_code == 1
    assert "empty" in result.output
