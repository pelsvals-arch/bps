from __future__ import annotations

import builtins
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from betdash.app import cli
from betdash.config import Settings
from betdash.live.flashscore import FlashscoreError


def _invoke(args: list[str]):
    return CliRunner().invoke(cli.app, args)


class _FakeRepo:
    def __init__(self, *, status=None, runs=None, error=None) -> None:
        self._status = status or {}
        self._runs = runs or []
        self._error = error

    def __init_subclass__(cls) -> None:
        return None

    def status(self, **kwargs):
        if self._error is not None:
            raise self._error
        return dict(self._status)

    def model_runs(self, limit=1):
        if self._error is not None:
            raise self._error
        return list(self._runs)


def _repo_factory(fake: _FakeRepo):
    return lambda *args, **kwargs: fake


def test_check_prints_status(monkeypatch) -> None:
    monkeypatch.setattr(cli, "Repository", _repo_factory(_FakeRepo(status={"db": "ok"})))
    monkeypatch.setattr(cli, "autostart_status", lambda: {"installed": True})
    monkeypatch.setattr(cli, "service_status", lambda: {"active": True})

    result = _invoke(["check"])

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["db"] == "ok"
    assert payload["autostart"] == {"installed": True}
    assert payload["service"] == {"active": True}


def test_benchmark_backends_reports_db_error(monkeypatch) -> None:
    fake = _FakeRepo(error=sqlite3.OperationalError("locked"))
    monkeypatch.setattr(cli, "Repository", _repo_factory(fake))

    result = _invoke(["benchmark-backends"])

    payload = json.loads(result.output)
    assert payload["backend_comparison"] == {}
    assert "locked" in payload["error"]


def test_benchmark_backends_without_runs(monkeypatch) -> None:
    monkeypatch.setattr(cli, "Repository", _repo_factory(_FakeRepo(runs=[])))

    result = _invoke(["benchmark-backends"])

    assert json.loads(result.output) == {"backend_comparison": {}}


def test_benchmark_backends_parses_and_guards_metrics(monkeypatch) -> None:
    runs = [
        {"run_id": "r1", "created_at": "t1", "metrics": None, "metrics_json": "not json"},
        {"run_id": "r2", "created_at": "t2", "metrics": {"backend_comparison": {"hist_gb": 1.0}}},
        {"run_id": "r3", "created_at": "t3", "metrics": "bad", "metrics_json": '{"x": 1}'},
    ]
    monkeypatch.setattr(cli, "Repository", _repo_factory(_FakeRepo(runs=runs)))
    # limit picks the first run only
    result = _invoke(["benchmark-backends"])
    assert json.loads(result.output)["backend_comparison"] == {}


def test_benchmark_backends_ignores_non_mapping_metrics(monkeypatch) -> None:
    runs = [{"run_id": "r1", "created_at": "t1", "metrics": ["not", "a", "dict"]}]
    monkeypatch.setattr(cli, "Repository", _repo_factory(_FakeRepo(runs=runs)))

    result = _invoke(["benchmark-backends"])

    assert json.loads(result.output)["backend_comparison"] == {}


def test_worker_install_and_remove_commands_exit_on_failure(monkeypatch) -> None:
    monkeypatch.setattr(cli, "install_worker", lambda: {"ok": False})
    monkeypatch.setattr(cli, "remove_worker", lambda: {"ok": False})

    assert _invoke(["install-worker"]).exit_code == 1
    assert _invoke(["remove-worker"]).exit_code == 1


def test_flashscore_client_factory_builds_client(monkeypatch) -> None:
    sentinel = object()
    monkeypatch.setattr(cli, "FlashscoreClient", lambda: sentinel)

    assert cli._flashscore_client() is sentinel


def test_doctor_warns_on_degraded_and_stale_state(monkeypatch) -> None:
    status = {
        "warnings": "not-a-list",
        "degraded_adapters": 2,
        "stale_adapters": 2,
        "stale_adapter_names": ["pari", "bettery"],
        "parse_errors": 3,
        "rows_dropped": 30,
        "rows_parsed": 10,
        "snapshot_age_minutes": 200,
    }
    monkeypatch.setattr(cli, "Repository", _repo_factory(_FakeRepo(status=status)))
    monkeypatch.setattr(cli, "autostart_status", lambda: {})
    monkeypatch.setattr(
        cli,
        "service_status",
        lambda: {"ok": True, "active": "active", "load_state": "loaded"},
    )

    result = _invoke(["doctor"])

    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert "degraded_adapters=2" in payload["warnings"]
    assert "parse_errors=3" in payload["warnings"]
    assert "rows_dropped=30" in payload["warnings"]
    assert "stale_snapshots_minutes=200" in payload["warnings"]
    assert "stale_adapters=2 (pari, bettery)" in payload["warnings"]


def test_doctor_fails_when_service_not_ok(monkeypatch) -> None:
    status = {"degraded_adapters": 0, "parse_errors": 0, "rows_dropped": 0, "rows_parsed": 1}
    monkeypatch.setattr(cli, "Repository", _repo_factory(_FakeRepo(status=status)))
    monkeypatch.setattr(cli, "autostart_status", lambda: {})
    monkeypatch.setattr(cli, "service_status", lambda: {"ok": False, "active": "inactive"})

    result = _invoke(["doctor"])

    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["service"]["ok"] is False


def test_doctor_records_db_and_import_errors(monkeypatch) -> None:
    monkeypatch.setattr(cli, "Repository", _repo_factory(_FakeRepo(error=RuntimeError("db down"))))
    original_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "betdash.app.dashboard":
            raise ImportError("dashboard unavailable")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    result = _invoke(["doctor"])

    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["db_error"] == "RuntimeError: db down"
    assert payload["imports"]["betdash.app.dashboard"] == "ImportError: dashboard unavailable"


def test_tray_starts_controller(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(cli, "Settings", lambda: "settings")

    class FakeTray:
        def __init__(self, settings, *, autostart_dashboard=True) -> None:
            calls.append((settings, autostart_dashboard))

        def run(self) -> None:
            calls.append("run")

    import betdash.app.tray as tray_module

    monkeypatch.setattr(tray_module, "TrayController", FakeTray)

    result = _invoke(["tray", "--no-autostart-dashboard"])

    assert result.exit_code == 0
    assert calls == [("settings", False), "run"]


def test_install_autostart_start_now_and_error(monkeypatch) -> None:
    monkeypatch.setattr(cli, "install_autostart", lambda: Path("/tmp/unit"))
    monkeypatch.setattr(cli, "start_tray_now", lambda: object())

    result = _invoke(["install-autostart"])
    payload = json.loads(result.output)
    assert payload == {"installed": True, "path": "/tmp/unit", "started_now": True}

    def boom():
        raise RuntimeError("nope")

    monkeypatch.setattr(cli, "install_autostart", boom)
    result = _invoke(["install-autostart", "--no-start-now"])
    assert result.exit_code == 1
    assert json.loads(result.output) == {"installed": False, "error": "nope"}


def test_remove_autostart_and_error(monkeypatch) -> None:
    monkeypatch.setattr(cli, "remove_autostart", lambda: Path("/tmp/unit"))
    result = _invoke(["remove-autostart"])
    assert json.loads(result.output) == {"installed": False, "path": "/tmp/unit"}

    def boom():
        raise RuntimeError("nope")

    monkeypatch.setattr(cli, "remove_autostart", boom)
    result = _invoke(["remove-autostart"])
    assert result.exit_code == 1
    assert json.loads(result.output) == {"error": "nope"}


def test_autostart_status_prints_json(monkeypatch) -> None:
    monkeypatch.setattr(cli, "autostart_status", lambda: {"installed": True})
    assert json.loads(_invoke(["autostart-status"]).output) == {"installed": True}


def test_install_service_branches(monkeypatch) -> None:
    monkeypatch.setattr(cli, "install_service", lambda enable_now=True: {"ok": True})
    assert json.loads(_invoke(["install-service"]).output) == {"ok": True}

    monkeypatch.setattr(cli, "install_service", lambda enable_now=True: {"ok": False})
    result = _invoke(["install-service", "--no-enable-now"])
    assert result.exit_code == 1


def test_remove_service_branches(monkeypatch) -> None:
    monkeypatch.setattr(cli, "remove_service", lambda: {"ok": True})
    assert json.loads(_invoke(["remove-service"]).output) == {"ok": True}

    monkeypatch.setattr(cli, "remove_service", lambda: {"ok": False})
    assert _invoke(["remove-service"]).exit_code == 1


def test_service_status_prints_json(monkeypatch) -> None:
    monkeypatch.setattr(cli, "service_status", lambda: {"active": True})
    assert json.loads(_invoke(["service-status"]).output) == {"active": True}


def test_backup_command_calls_backup_sqlite(monkeypatch, tmp_path: Path) -> None:
    import betdash.db.backup as backup_module

    calls = []
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(tmp_path / "db")))
    monkeypatch.setattr(
        backup_module,
        "backup_sqlite",
        lambda db, output, keep=None: calls.append((db, output, keep)) or {"ok": True},
    )

    result = _invoke(["backup"])

    assert result.exit_code == 0
    assert calls == [(str(tmp_path / "db"), None, None)]
    assert json.loads(result.output) == {"ok": True}


def test_prune_snapshots_branches(monkeypatch) -> None:
    import betdash.db.maintenance as maintenance

    monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(db_path="db"))
    monkeypatch.setattr(
        maintenance,
        "prune_old_snapshots",
        lambda db, keep_days=90, dry_run=False: {"ok": True, "keep_days": keep_days},
    )
    result = _invoke(["prune-snapshots", "--keep-days", "30", "--dry-run"])
    assert result.exit_code == 0
    assert json.loads(result.output)["keep_days"] == 30

    monkeypatch.setattr(
        maintenance, "prune_old_snapshots", lambda db, keep_days=90, dry_run=False: {"ok": False}
    )
    assert _invoke(["prune-snapshots"]).exit_code == 1


def test_refresh_results_command(monkeypatch) -> None:
    monkeypatch.setattr(cli, "_repo", lambda: "repo")
    calls: list[tuple[str, int, tuple[str, ...]]] = []
    monkeypatch.setattr(
        cli,
        "ingest_recent_results",
        lambda repo, days=3, tours=("atp", "wta"): (
            calls.append((repo, days, tours)) or {"fetched": 2, "stored": 1, "duplicates": 1}
        ),
    )

    result = _invoke(["refresh-results", "--days", "5", "--tour", "atp"])

    assert result.exit_code == 0
    assert json.loads(result.output) == {"fetched": 2, "stored": 1, "duplicates": 1}
    assert calls == [("repo", 5, ("atp",))]


def test_closing_and_clv_commands(monkeypatch) -> None:
    monkeypatch.setattr(cli, "_repo", lambda: "repo")
    monkeypatch.setattr(cli, "refresh_closing_lines", lambda repo: 3)
    monkeypatch.setattr(cli, "backfill_clv", lambda repo: 4)
    monkeypatch.setattr(cli, "clv_report", lambda repo, min_samples=20, days=None: {"overall": {}})

    assert "closing lines refreshed: 3" in _invoke(["refresh-closing"]).output
    assert "clv backfilled: 4" in _invoke(["refresh-clv"]).output
    assert json.loads(_invoke(["clv"]).output) == {"overall": {}}


def test_repair_db_dry_run(monkeypatch, tmp_path: Path) -> None:
    db = tmp_path / "bet.sqlite"
    from betdash.db.repository import init_db

    init_db(str(db))
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(db)))

    result = _invoke(["repair-db"])

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["apply"] is False
    assert payload["normalize_timestamps"]["dry_run"] is True
    assert payload["cleanup_orphans"]["dry_run"] is True


def test_rebuild_db_command(monkeypatch, tmp_path: Path) -> None:
    src = tmp_path / "src.sqlite"
    out = tmp_path / "out.sqlite"
    from betdash.db.repository import init_db

    init_db(str(src))
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(src)))

    result = _invoke(["rebuild-db", str(out), "--source", str(src)])

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["integrity_check"] == "ok"
    assert out.exists()


def test_dedup_events_command_dry_run(monkeypatch, tmp_path: Path) -> None:
    from betdash.db.repository import init_db

    db = tmp_path / "bet.sqlite"
    init_db(str(db))
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(db)))

    result = _invoke(["dedup-events", "--source", str(db)])

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["mode"] == "dry_run"
    assert payload["mergeable_groups"] == 0
    assert payload["db"] == str(db)


def test_prune_artifacts_command(monkeypatch, tmp_path: Path) -> None:
    import betdash.db.maintenance as maintenance

    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(tmp_path / "db")))
    monkeypatch.setattr(
        maintenance,
        "prune_prediction_artifacts",
        lambda db, keep_days=90, dry_run=False, vacuum=False: {
            "ok": True,
            "keep_days": keep_days,
            "dry_run": dry_run,
            "vacuum": vacuum,
        },
    )
    result = _invoke(["prune-artifacts", "--keep-days", "30", "--dry-run"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["keep_days"] == 30
    assert payload["dry_run"] is True


def test_db_audit_command(monkeypatch, tmp_path: Path) -> None:
    db = tmp_path / "bet.sqlite"
    from betdash.db.repository import init_db

    init_db(str(db))
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(db)))
    result = _invoke(["db-audit", "--source", str(db)])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["integrity_check"] == "ok"


def test_signals_command(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(cli, "_repo", lambda: "repo")
    monkeypatch.setattr(
        cli,
        "list_signals",
        lambda repo, limit=20, min_edge=0.03: calls.append((repo, limit, min_edge)) or [{"x": 1}],
    )

    result = _invoke(["signals", "--limit", "5", "--min-edge", "0.1"])

    assert json.loads(result.output) == [{"x": 1}]
    assert calls == [("repo", 5, 0.1)]


class _FakeFlashscore:
    def __init__(self) -> None:
        self.calls = []
        self.fail = False

    def _maybe_fail(self) -> None:
        if self.fail:
            raise FlashscoreError("sidecar down", status=503)

    def live_matches(self, sport):
        self._maybe_fail()
        self.calls.append(("live", sport))
        return {"matches": []}

    def matches(self, sport, day_offset=0):
        self.calls.append(("matches", sport, day_offset))
        return {"matches": []}

    def search(self, query):
        self._maybe_fail()
        self.calls.append(("search", query))
        return {"results": []}

    def rankings(self, sport):
        self._maybe_fail()
        self.calls.append(("rankings", sport))
        return {"rankings": []}

    def match_details(self, match):
        self.calls.append(("details", match))
        return {"id": match}

    def match_h2h(self, match):
        self.calls.append(("h2h", match))
        return {"sections": []}

    def match_statistics(self, match):
        self.calls.append(("statistics", match))
        return {"periods": []}

    def match_point_by_point(self, match):
        self.calls.append(("points", match))
        return {"sets": []}

    def match_odds(self, match):
        self.calls.append(("odds", match))
        return {"markets": []}


def test_flashscore_command_routes_each_option(monkeypatch) -> None:
    fake = _FakeFlashscore()
    monkeypatch.setattr(cli, "_flashscore_client", lambda: fake)

    assert _invoke(["flashscore", "--live"]).exit_code == 0
    assert _invoke(["flashscore", "--search", "Nadal"]).exit_code == 0
    assert _invoke(["flashscore", "--rankings"]).exit_code == 0
    assert _invoke(["flashscore", "--match", "M1", "--section", "h2h"]).exit_code == 0
    assert fake.calls == [
        ("live", "tennis"),
        ("search", "Nadal"),
        ("rankings", "tennis"),
        ("h2h", "M1"),
    ]


def test_flashscore_command_rejects_unknown_section_and_missing_option(monkeypatch) -> None:
    monkeypatch.setattr(cli, "_flashscore_client", lambda: _FakeFlashscore())

    unknown = _invoke(["flashscore", "--match", "M1", "--section", "nope"])
    assert unknown.exit_code == 2
    assert json.loads(unknown.output)["error"] == "unknown section: nope"

    missing = _invoke(["flashscore"])
    assert missing.exit_code == 2
    assert "pass one of" in json.loads(missing.output)["error"]


def test_flashscore_command_reports_client_error(monkeypatch) -> None:
    fake = _FakeFlashscore()
    fake.fail = True
    monkeypatch.setattr(cli, "_flashscore_client", lambda: fake)

    result = _invoke(["flashscore", "--live"])

    assert result.exit_code == 1
    assert json.loads(result.output) == {"error": "sidecar down", "status": 503}


def test_live_forecast_match_not_found(monkeypatch) -> None:
    monkeypatch.setattr(cli, "_flashscore_client", lambda: _FakeFlashscore())

    result = _invoke(["live-forecast", "--match", "MISSING"])

    assert result.exit_code == 1
    assert json.loads(result.output) == {"error": "match not found: MISSING"}


def _live_entry() -> dict:
    return {
        "id": "M1",
        "home": {"name": "Player A"},
        "away": {"name": "Player B"},
        "home_score": 0,
        "away_score": 0,
        "periods": [{"home": 0, "away": 0}],
        "current_game": {"home_points": "0", "away_points": "0"},
    }


def _odds_payload() -> dict:
    return {
        "markets": [
            {
                "bookmaker": {"id": 1, "name": "Book"},
                "bet_type": "HOME_AWAY",
                "bet_scope": "FULL_TIME",
                "has_live_betting": True,
                "selections": [
                    {"selection": "home", "value": 2.0, "is_active": True},
                    {"selection": "away", "value": 2.0, "is_active": True},
                ],
            }
        ]
    }


class _LiveFlashscore(_FakeFlashscore):
    def live_matches(self, sport):
        return _live_entry()

    def matches(self, sport, day_offset=0):
        return {}

    def match_point_by_point(self, match):
        raise FlashscoreError("no points")

    def match_odds(self, match):
        return _odds_payload()

    def match_h2h(self, match):
        return {
            "sections": [
                {
                    "name": "Head-to-head matches",
                    "matches": [
                        {
                            "id": "h1",
                            "home_score": 2,
                            "away_score": 0,
                            "home": {"name": "Player A"},
                            "away": {"name": "Player B"},
                            "start_time": "2025-01-01",
                        }
                    ],
                }
            ]
        }

    def match_statistics(self, match):
        return {"periods": []}


def test_live_forecast_with_market_prior_h2h_stats_and_odds(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(cli, "_flashscore_client", lambda: _LiveFlashscore())
    # Never touch the production DB: the worker holds it while running.
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(tmp_path / "db")))

    result = _invoke(["live-forecast", "--match", "M1", "--odds"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["prior_source"] == "market"
    assert payload["h2h"]["matches"] == 1
    assert payload["markets"]["match_winner"]["h2h_adjusted"]["p1"] > 0.0
    assert payload["statistics"] == {}
    assert payload["odds"]["quote_count"] == 1


def test_live_forecast_value_signals_include_kelly_stake(monkeypatch, tmp_path) -> None:
    class Client(_LiveFlashscore):
        def match_odds(self, match):
            return {
                "markets": [
                    {
                        "bookmaker": {"id": 1, "name": "Book"},
                        "bet_type": "HOME_AWAY",
                        "bet_scope": "FULL_TIME",
                        "has_live_betting": True,
                        "selections": [
                            {"selection": "home", "value": 2.5, "is_active": True},
                            {"selection": "away", "value": 1.6, "is_active": True},
                        ],
                    }
                ]
            }

    class _BrokenBankrollJournal:
        def __init__(self, repo) -> None:
            self.repo = repo

        def current_bankroll(self) -> float:
            raise RuntimeError("no bankroll yet")

    monkeypatch.setattr(cli, "_flashscore_client", lambda: Client())
    monkeypatch.setattr(cli, "BetJournal", _BrokenBankrollJournal)
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(tmp_path / "db")))

    result = _invoke(["live-forecast", "--match", "M1", "--odds", "--prob", "0.7"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["odds"]["bankroll"] == 1000.0
    assert payload["odds"]["value_signals"]
    signal = payload["odds"]["value_signals"][0]
    assert signal["stake"] > 0
    assert signal["stake_bankroll_pct"] > 0


def test_live_forecast_manual_prior_and_odds_errors(monkeypatch) -> None:
    class Client(_LiveFlashscore):
        def match_odds(self, match):
            raise FlashscoreError("no odds")

        def match_h2h(self, match):
            raise FlashscoreError("no h2h")

        def match_statistics(self, match):
            raise FlashscoreError("no stats")

    monkeypatch.setattr(cli, "_flashscore_client", lambda: Client())

    result = _invoke(["live-forecast", "--match", "M1", "--prob", "0.7"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["prior_source"] == "manual"
    assert "h2h" not in payload
    assert "statistics" not in payload


def test_live_forecast_default_prior_and_value_error(monkeypatch) -> None:
    class Client(_LiveFlashscore):
        def match_odds(self, match):
            return {"markets": []}

    monkeypatch.setattr(cli, "_flashscore_client", lambda: Client())
    result = _invoke(["live-forecast", "--match", "M1"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["prior_source"] == "default"

    class Broken(Client):
        def live_matches(self, sport):
            return {"id": "M1", "home": {}, "away": {}, "periods": []}

    monkeypatch.setattr(cli, "_flashscore_client", lambda: Broken())
    result = _invoke(["live-forecast", "--match", "M1"])
    assert result.exit_code == 1
    assert "no live periods" in json.loads(result.output)["error"]


def test_mcp_command_runs_server_and_reports_import_error(monkeypatch) -> None:
    import betdash.mcp_server as mcp_module

    calls = []
    monkeypatch.setattr(mcp_module, "main", lambda: calls.append("run"))
    assert _invoke(["mcp"]).exit_code == 0
    assert calls == ["run"]

    monkeypatch.setitem(__import__("sys").modules, "betdash.mcp_server", None)
    result = _invoke(["mcp"])
    assert result.exit_code == 1
    assert json.loads(result.output)["ok"] is False


class _FakeJournal:
    def __init__(self, repo) -> None:
        self.repo = repo

    def place(self, prediction_id, stake, odds, bookmaker, notes, *, risk_override=False):
        return {"bet_id": "B1", "bankroll_after": 900.0}

    def settle(self, bet_id, won, notes=None):
        return {"pnl": 10.0, "bankroll_after": 910.0}

    def open_positions(self):
        return [{"bet_id": "B1"}]

    def report(self):
        return {"roi": 0.1}

    def set_bankroll(self, amount):
        self.amount = amount


def test_betting_commands(monkeypatch) -> None:
    monkeypatch.setattr(cli, "_repo", lambda: "repo")
    monkeypatch.setattr(cli, "BetJournal", _FakeJournal)

    assert "placed B1" in _invoke(["bet", "P1", "10", "2.0"]).output
    assert "settled B1" in _invoke(["settle", "B1", "--won"]).output
    assert json.loads(_invoke(["pending"]).output) == [{"bet_id": "B1"}]
    assert json.loads(_invoke(["report"]).output) == {"roi": 0.1}
    assert "bankroll set to 500.00" in _invoke(["set-bankroll", "500"]).output


def test_main_passes_full_argv_to_subcommand(monkeypatch) -> None:
    calls: list[list[str] | None] = []
    monkeypatch.setattr(cli, "app", lambda args=None: calls.append(args))

    # Regression: argparse used to consume --keep-days/--dry-run before typer,
    # so the subcommand silently ran with defaults (a real prune, not a dry run).
    assert cli.main(["prune-snapshots", "--keep-days", "30", "--dry-run"]) == 0
    assert calls == [["prune-snapshots", "--keep-days", "30", "--dry-run"]]


def test_main_dispatches_legacy_flags(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(cli, "tray_cmd", lambda no_autostart_dashboard: calls.append("tray"))
    monkeypatch.setattr(
        cli, "install_autostart_cmd", lambda start_now: calls.append(("autostart", start_now))
    )
    monkeypatch.setattr(cli, "backup_cmd", lambda output: calls.append(("backup", output)))

    assert cli.main(["--tray", "--no-autostart-dashboard"]) == 0
    assert cli.main(["--install-autostart", "--no-start-now"]) == 0
    assert cli.main(["--backup"]) == 0
    assert cli.main(["--backup", "out.sqlite"]) == 0
    assert calls == ["tray", ("autostart", False), ("backup", None), ("backup", "out.sqlite")]


def test_main_dispatches_service_flags(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(cli, "check_cmd", lambda: calls.append("check"))
    monkeypatch.setattr(cli, "doctor_cmd", lambda: calls.append("doctor"))
    monkeypatch.setattr(cli, "remove_autostart_cmd", lambda: calls.append("remove-autostart"))
    monkeypatch.setattr(cli, "autostart_status_cmd", lambda: calls.append("autostart-status"))
    monkeypatch.setattr(
        cli, "install_service_cmd", lambda enable_now=True: calls.append("install-service")
    )
    monkeypatch.setattr(cli, "remove_service_cmd", lambda: calls.append("remove-service"))
    monkeypatch.setattr(cli, "service_status_cmd", lambda: calls.append("service-status"))
    monkeypatch.setattr(cli, "worker_cmd", lambda: calls.append("worker"))
    monkeypatch.setattr(cli, "install_worker_cmd", lambda: calls.append("install-worker"))
    monkeypatch.setattr(cli, "remove_worker_cmd", lambda: calls.append("remove-worker"))
    monkeypatch.setattr(
        cli,
        "prune_snapshots_cmd",
        lambda keep_days, dry_run: calls.append(("prune", keep_days, dry_run)),
    )

    assert cli.main(["--check"]) == 0
    assert cli.main(["--doctor"]) == 0
    assert cli.main(["--remove-autostart"]) == 0
    assert cli.main(["--autostart-status"]) == 0
    assert cli.main(["--install-service"]) == 0
    assert cli.main(["--remove-service"]) == 0
    assert cli.main(["--service-status"]) == 0
    assert cli.main(["--worker"]) == 0
    assert cli.main(["--install-worker"]) == 0
    assert cli.main(["--remove-worker"]) == 0
    assert cli.main(["--prune-snapshots", "--keep-days", "7", "--dry-run"]) == 0
    assert calls == [
        "check",
        "doctor",
        "remove-autostart",
        "autostart-status",
        "install-service",
        "remove-service",
        "service-status",
        "worker",
        "install-worker",
        "remove-worker",
        ("prune", 7, True),
    ]


def test_odds_commands_cover_error_and_extra_branches(monkeypatch) -> None:
    fractional = _invoke(["odds", "convert", "--fractional", "5/2"])
    assert fractional.exit_code == 0
    assert json.loads(fractional.output)["decimal"] == 3.5

    missing = _invoke(["odds", "convert"])
    assert missing.exit_code == 2
    assert "pass one of" in json.loads(missing.output)["error"]

    too_low = _invoke(["odds", "convert", "--decimal", "1.0"])
    assert too_low.exit_code == 2
    assert json.loads(too_low.output)["error"] == "odds must be > 1.0"

    bad_ev = _invoke(["odds", "ev", "--odds", "1.0", "--probability", "0.5"])
    assert bad_ev.exit_code == 2

    bad_parlay = _invoke(["odds", "parlay", "--odds", "1.0"])
    assert bad_parlay.exit_code == 2


def test_odds_arb_uses_live_matches_and_reports_errors(monkeypatch) -> None:
    class Client(_FakeFlashscore):
        def live_matches(self, sport):
            self.calls.append(("live", sport))
            return _odds_payload()

    fake = Client()
    monkeypatch.setattr(cli, "_flashscore_client", lambda: fake)
    result = _invoke(["odds", "arb", "--all"])
    assert result.exit_code == 0
    assert json.loads(result.output)["quote_count"] == 1
    assert fake.calls == [("live", "tennis")]

    class Broken(Client):
        def match_odds(self, match):
            raise FlashscoreError("no odds")

    monkeypatch.setattr(cli, "_flashscore_client", lambda: Broken())
    result = _invoke(["odds", "arb", "--match", "M1"])
    assert result.exit_code == 1
    assert json.loads(result.output) == {"error": "no odds"}


def test_main_rejects_extra_arguments_and_bad_keep_days(monkeypatch) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--check", "extra"])
    with pytest.raises(SystemExit):
        cli.main(["--keep-days", "0"])


def test_main_ingest_tennis(monkeypatch, capsys) -> None:
    import betdash.results.ingest as ingest_module

    calls = []

    class Report:
        def as_dict(self):
            return {"ok": True}

    monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(db_path="db"))
    monkeypatch.setattr(cli, "Repository", lambda path: "repo")
    monkeypatch.setattr(
        ingest_module,
        "ingest_tennis_results_report",
        lambda source, repo, create_missing_events=False: (
            calls.append((source, repo, create_missing_events)) or Report()
        ),
    )

    assert cli.main(["--ingest-tennis", "https://x", "--create-missing-events"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert calls == [("https://x", "repo", True)]
    assert payload["db_path"] == "db"
    assert payload["create_missing_events"] is True


def test_main_passes_remaining_arguments_to_typer(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(cli, "app", lambda args=None: calls.append(args))

    assert cli.main(["odds", "ev", "--odds", "2"]) == 0
    assert calls == [["odds", "ev", "--odds", "2"]]


def test_main_without_arguments_prints_help(capsys) -> None:
    assert cli.main([]) == 0
    assert "usage" in capsys.readouterr().out.lower()


def test_module_entrypoint_raises_system_exit(monkeypatch) -> None:
    import importlib.util
    import sys

    monkeypatch.setattr(sys, "argv", ["betdash"])
    spec = importlib.util.spec_from_file_location("__main__", cli.__file__)
    assert spec is not None and spec.loader is not None
    with pytest.raises(SystemExit) as exc:
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
    assert exc.value.code == 0
