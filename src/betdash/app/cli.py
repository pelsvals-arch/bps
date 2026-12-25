"""Canonical CLI for betdash."""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import typer

from betdash.analytics.edge_gate import gate_payload as edge_gate_payload
from betdash.app.autostart import (
    autostart_status,
    install_autostart,
    remove_autostart,
    start_tray_now,
)
from betdash.app.maintenance import run_maintenance
from betdash.app.service import (
    install_service,
    install_worker,
    remove_service,
    remove_worker,
    service_status,
)
from betdash.app.worker import run_worker
from betdash.backtest.closing import refresh_closing_lines
from betdash.backtest.clv import backfill_clv, clv_report
from betdash.bets.journal import BetJournal
from betdash.bets.signals import list_signals
from betdash.config import ACTIVE_BOOKMAKERS, Settings
from betdash.db.repository import Repository
from betdash.live.arb import quote_report
from betdash.live.flashscore import FlashscoreClient, FlashscoreError
from betdash.live.live_odds import normalize_odds, quote_probabilities, value_signals
from betdash.live.tennis_explorer import ingest_recent_results
from betdash.markets.de_vig import is_sane_book
from betdash.markets.odds_math import (
    american_to_decimal,
    breakeven_probability,
    decimal_to_american,
    decimal_to_fractional,
    expected_value,
    fractional_to_decimal,
    implied_probability,
    parlay_decimal,
)
from betdash.models.elo_tuning import (
    DEFAULT_K_GRID,
    DEFAULT_SURFACE_WEIGHTS,
    default_validation_start,
    save_elo_config,
    tune_elo,
)
from betdash.models.model_artifact import read_maintenance_report
from betdash.tennis.h2h import h2h_adjusted_probability, h2h_summary_from_flashscore
from betdash.tennis.live import live_state_from_flashscore
from betdash.tennis.live_markets import find_match, forecast_from_flashscore
from betdash.tennis.match_stats import serve_coverage, statistics_summary


def _opt(value: Any) -> Any:
    # Typer passes OptionInfo objects when command functions are called directly in tests.
    if value.__class__.__name__ == "OptionInfo":
        return None
    return value


logger = logging.getLogger(__name__)

app = typer.Typer(help="betdash personal betting/research system")
odds_app = typer.Typer(help="Local odds math and cross-book checks")
app.add_typer(odds_app, name="odds")


def _repo() -> Repository:
    return Repository(Settings().db_path)


def _flashscore_client() -> FlashscoreClient:
    return FlashscoreClient()


@app.command("check")
def check_cmd() -> None:
    """Print system status JSON without mutating DB."""
    settings = Settings()
    status = Repository(settings.db_path, init=False).status()
    status["autostart"] = autostart_status()
    status["service"] = service_status()
    typer.echo(json.dumps(status, default=str))


@app.command("benchmark-backends")
def benchmark_backends(limit: int = 1) -> None:
    """Print the latest backend comparison JSON without mutating the DB."""
    settings = Settings()
    try:
        runs = Repository(settings.db_path, init=False).model_runs(limit=limit)
    except (OSError, sqlite3.Error) as exc:
        typer.echo(
            json.dumps(
                {"backend_comparison": {}, "error": str(exc)},
                default=str,
            )
        )
        return
    if not runs:
        typer.echo(json.dumps({"backend_comparison": {}}, default=str))
        return
    run = runs[0]
    metrics = run.get("metrics")
    if metrics is None:
        try:
            metrics = json.loads(run.get("metrics_json") or "{}")
        except (TypeError, ValueError):
            metrics = {}
    if not isinstance(metrics, dict):
        metrics = {}
    payload = {
        "run_id": run.get("run_id"),
        "created_at": run.get("created_at"),
        "backend_comparison": metrics.get("backend_comparison", {}),
    }
    typer.echo(json.dumps(payload, default=str))


@app.command("tune-elo")
def tune_elo_cmd(
    validation_start: str | None = typer.Option(
        None,
        "--validation-start",
        metavar="YYYYMMDD",
        help="First date graded by Brier; defaults to the last fifth of history.",
    ),
    write: bool = typer.Option(
        True,
        "--write/--no-write",
        help="Save the tuned config so feature building picks it up.",
    ),
) -> None:
    """Tune the Sackmann Elo K factor and surface blend on historical Brier."""
    settings = Settings()
    try:
        repo = Repository(settings.db_path, init=False)
        with repo.connection() as conn:
            rows = [
                dict(row)
                for row in conn.execute(
                    "SELECT tourney_date, surface, winner_name, loser_name FROM sackmann_matches"
                ).fetchall()
            ]
    except (OSError, sqlite3.Error) as exc:
        typer.echo(json.dumps({"error": str(exc)}, default=str))
        raise typer.Exit(code=1) from exc
    if not rows:
        typer.echo(json.dumps({"error": "sackmann_matches is empty"}))
        raise typer.Exit(code=1)
    start = validation_start or default_validation_start(rows)
    result = tune_elo(
        rows,
        k_values=DEFAULT_K_GRID,
        surface_weights=DEFAULT_SURFACE_WEIGHTS,
        validation_start=start,
    )
    best = result["best"]
    config = best["config"]
    payload = {
        "validation_start": start,
        "best": {
            "k": config.k,
            "surface_weight": config.surface_weight,
            "brier": best["brier"],
            "matches": best["matches"],
        },
        "results": [
            {
                "k": row["config"].k,
                "surface_weight": row["config"].surface_weight,
                "brier": row["brier"],
                "matches": row["matches"],
            }
            for row in result["results"]
        ],
    }
    if write:
        target = Path(settings.db_path).parent / "elo_tuning.json"
        save_elo_config(target, config)
        payload["written_to"] = str(target)
    typer.echo(json.dumps(payload, indent=2, default=str))


@app.command("worker")
def worker_cmd() -> None:
    """Run the long-lived collection and training worker."""
    run_worker()


def _maintenance_failed(report: object) -> bool:
    return isinstance(report, dict) and bool(report.get("errors"))


@app.command("maintenance")
def maintenance_cmd() -> None:
    """Run the heavy maintenance pass (refit, OOF, metrics, artifact)."""
    report = run_maintenance()
    if _maintenance_failed(report):
        raise typer.Exit(code=1)


@app.command("maintenance-report")
def maintenance_report_cmd() -> None:
    """Print the last maintenance report."""
    report = read_maintenance_report(Settings().checkpoint_dir)
    if report:
        typer.echo(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        typer.echo("Нет отчёта maintenance")


@app.command("betting-training")
def betting_training_cmd(
    holdout_days: int = typer.Option(60, "--holdout-days", min=7, max=365),
) -> None:
    """Research-only matched-subset GO/NO_GO betting-training report."""
    from betdash.analytics.betting_training import matched_subset_report

    report = matched_subset_report(_repo(), holdout_days=holdout_days)
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2, default=str))


@app.command("edge-status")
def edge_status_cmd() -> None:
    """Show whether the model has proven edge over the market (read-only)."""
    settings = Settings()
    report = read_maintenance_report(settings.checkpoint_dir) or {}
    metrics = report.get("metrics") or {}
    holdout = metrics.get("holdout") or {}
    verdict = metrics.get("edge_verdict") or {}
    checkpoint_path = Path(settings.checkpoint_dir) / "trainer_checkpoint.json"
    rows_total = rows_with_market = 0
    rows_min = rows_max = None
    if checkpoint_path.exists():
        try:
            checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        except Exception:
            checkpoint = {}
        rows = checkpoint.get("processed_rows") or []
        rows_total = len(rows)
        rows_with_market = sum(1 for r in rows if r.get("market_p1") is not None)
        dates = [r.get("event_start_at") or r.get("observed_at") for r in rows]
        dates = [d for d in dates if d]
        if dates:
            rows_min, rows_max = min(dates), max(dates)
    snapshot_range = None
    eligible_snapshot_candidates = None
    try:
        repo = Repository(settings.db_path, init=False)
        with repo.connection(read_only=True) as conn:
            row = conn.execute(
                "select min(observed_at), max(observed_at), count(*) from odds_snapshots"
            ).fetchone()
            snapshot_range = {
                "min_observed_at": row[0],
                "max_observed_at": row[1],
                "count": row[2],
            }
            # How many snapshot-backed events are already linked to results but
            # still not present in trainer processed rows (unblocks market baseline).
            checkpoint_path2 = Path(settings.checkpoint_dir) / "trainer_checkpoint.json"
            processed_uids = set()
            if checkpoint_path2.exists():
                try:
                    cp = json.loads(checkpoint_path2.read_text(encoding="utf-8"))
                    processed_uids = {str(u) for u in (cp.get("processed_event_uids") or [])}
                    processed_uids.update(
                        str(r.get("event_uid")) for r in (cp.get("processed_rows") or [])
                    )
                except Exception:
                    processed_uids = set()
            snap_uids = {
                r[0]
                for r in conn.execute("select distinct event_uid from odds_snapshots").fetchall()
            }
            linked = {
                r[0]
                for r in conn.execute(
                    "select distinct prediction_event_uid from prediction_result_links"
                ).fetchall()
            }
            eligible = [u for u in linked if u in snap_uids and u not in processed_uids]
            eligible_snapshot_candidates = {
                "snapshot_uids": len(snap_uids),
                "linked_snapshot_uids": len([u for u in linked if u in snap_uids]),
                "eligible_unprocessed": len(eligible),
            }
            clv_rows = conn.execute(
                """
                SELECT market, COUNT(*) as n, AVG(clv) as avg_clv
                FROM prediction_outcomes
                WHERE clv IS NOT NULL
                GROUP BY market ORDER BY market
                """
            ).fetchall()
            settled_clv = {
                str(r[0]): {"n": int(r[1]), "avg_clv": (float(r[2]) if r[2] is not None else None)}
                for r in clv_rows
            }
    except Exception as exc:
        snapshot_range = {"error": str(exc)}
        settled_clv = {"error": str(exc)}
    model_artifact = None
    try:
        artifact_path = Path(settings.checkpoint_dir) / "trainer_model.json"
        if artifact_path.exists():
            model_artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
            model_artifact = {
                "backend_type": model_artifact.get("backend_type"),
                "source": model_artifact.get("source"),
                "created_at": model_artifact.get("created_at"),
                "rows_count": model_artifact.get("rows_count"),
                "features_version": model_artifact.get("features_version"),
            }
    except Exception:
        model_artifact = {"error": "unreadable"}
    bootstrap = holdout.get("bootstrap") or {}

    report_settled_clv = report.get("settled_clv")
    if (
        not settled_clv or (isinstance(settled_clv, dict) and settled_clv.get("error"))
    ) and isinstance(report_settled_clv, dict):
        settled_clv = report_settled_clv
    gate = edge_gate_payload(verdict, settled_clv, min_n=30)
    payload = {
        "artifact_written": report.get("artifact_written"),
        "artifact_status": report.get("artifact_status"),
        "artifact_path": report.get("artifact_path"),
        "report_backend_type": report.get("backend_type"),
        "model_artifact": model_artifact,
        "backend_selection": report.get("backend_selection"),
        "holdout": {
            "n": holdout.get("n"),
            "market_n": holdout.get("market_n"),
            "log_loss": holdout.get("log_loss"),
            "market_log_loss": holdout.get("market_log_loss"),
            "delta_log_loss": holdout.get("delta_log_loss"),
            "bootstrap_excludes_zero_log_loss": bool(
                (bootstrap.get("excludes_zero") or {}).get("log_loss")
            ),
            "bootstrap_delta_log_loss": bootstrap.get("delta_log_loss"),
            "market_sanity": holdout.get("market_sanity"),
        },
        "edge_verdict": verdict,
        "processed_rows": {
            "total": rows_total,
            "with_market_p1": rows_with_market,
            "min_time": rows_min,
            "max_time": rows_max,
        },
        "odds_snapshots": snapshot_range,
        "eligible_snapshot_candidates": eligible_snapshot_candidates,
        "settled_clv": settled_clv,
        "clv_gate": gate["clv_gate"],
        "gate": gate["gate"],
        "gate_reasons": gate["gate_reasons"],
    }
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


@app.command("install-worker")
def install_worker_cmd() -> None:
    result = install_worker()
    typer.echo(json.dumps(result, default=str))
    if isinstance(result, dict) and not result.get("ok", True):
        raise typer.Exit(code=1)


@app.command("remove-worker")
def remove_worker_cmd() -> None:
    result = remove_worker()
    typer.echo(json.dumps(result, default=str))
    if isinstance(result, dict) and not result.get("ok", True):
        raise typer.Exit(code=1)


@app.command("doctor")
def doctor_cmd() -> None:
    """Run non-mutating diagnostics: check + import/config smoke."""
    settings = Settings()
    checks: dict[str, object] = {"ok": True}
    try:
        status = Repository(settings.db_path, init=False).status(
            expected_bookmakers=ACTIVE_BOOKMAKERS
        )
        checks["db"] = status
        checks["autostart"] = autostart_status()
        checks["service"] = service_status()
        if not checks["service"].get("ok"):
            checks["ok"] = False
        warnings: list[str] = []
        if int(status.get("degraded_adapters") or 0) > 0:
            warnings.append(f"degraded_adapters={status['degraded_adapters']}")
        stale_adapters = int(status.get("stale_adapters") or 0)
        if stale_adapters:
            names = ", ".join(str(name) for name in (status.get("stale_adapter_names") or []))
            warnings.append(f"stale_adapters={stale_adapters}" + (f" ({names})" if names else ""))
        parse_errors = int(status.get("parse_errors") or 0)
        if parse_errors > 0:
            warnings.append(f"parse_errors={parse_errors}")
        dropped = int(status.get("rows_dropped") or 0)
        parsed = int(status.get("rows_parsed") or 0)
        if dropped > 0 and dropped >= max(20, parsed):
            warnings.append(f"rows_dropped={dropped}")
        age = status.get("snapshot_age_minutes")
        if isinstance(age, (int, float)) and age > 180:
            warnings.append(f"stale_snapshots_minutes={age}")
        if warnings:
            checks["warnings"] = warnings
    except Exception as exc:
        logger.warning("doctor: status check failed", exc_info=True)
        checks["ok"] = False
        checks["db_error"] = f"{type(exc).__name__}: {exc}"

    imports: dict[str, str] = {}
    for mod in (
        "betdash.adapters",
        "betdash.app.api",
        "betdash.models.trainer",
        "betdash.ingest.collector",
        "betdash.app.dashboard",
    ):
        try:
            __import__(mod)
            imports[mod] = "ok"
        except Exception as exc:
            logger.warning("doctor: import failed for %s", mod, exc_info=True)
            imports[mod] = f"{type(exc).__name__}: {exc}"
            checks["ok"] = False
    checks["imports"] = imports
    checks["python"] = sys.version.split()[0]
    checks["db_path"] = settings.db_path
    typer.echo(json.dumps(checks, default=str, indent=2))


@app.command("tray")
def tray_cmd(
    no_autostart_dashboard: bool = typer.Option(False, "--no-autostart-dashboard"),
) -> None:
    from betdash.app.tray import TrayController

    TrayController(Settings(), autostart_dashboard=not no_autostart_dashboard).run()


@app.command("install-autostart")
def install_autostart_cmd(
    start_now: bool = typer.Option(True, "--start-now/--no-start-now"),
) -> None:
    try:
        path = install_autostart()
        started = False
        if start_now:
            proc = start_tray_now()
            started = proc is not None
        typer.echo(
            json.dumps({"installed": True, "path": str(path), "started_now": started}, default=str)
        )
    except Exception as e:
        typer.echo(json.dumps({"installed": False, "error": str(e)}, default=str))
        raise typer.Exit(code=1) from e


@app.command("remove-autostart")
def remove_autostart_cmd() -> None:
    try:
        path = remove_autostart()
        typer.echo(json.dumps({"installed": False, "path": str(path)}, default=str))
    except Exception as e:
        typer.echo(json.dumps({"error": str(e)}, default=str))
        raise typer.Exit(code=1) from e


@app.command("autostart-status")
def autostart_status_cmd() -> None:
    typer.echo(json.dumps(autostart_status(), default=str))


@app.command("install-service")
def install_service_cmd(
    enable_now: bool = typer.Option(True, "--enable-now/--no-enable-now"),
) -> None:
    """Install the user systemd service for the dashboard only (use `install-worker` for collector+trainer+maintenance)."""
    result = install_service(enable_now=enable_now)
    typer.echo(json.dumps(result, default=str))
    if isinstance(result, dict) and not result.get("ok", True):
        raise typer.Exit(code=1)


@app.command("remove-service")
def remove_service_cmd() -> None:
    result = remove_service()
    typer.echo(json.dumps(result, default=str))
    if isinstance(result, dict) and not result.get("ok", True):
        raise typer.Exit(code=1)


@app.command("service-status")
def service_status_cmd() -> None:
    typer.echo(json.dumps(service_status(), default=str))


@app.command("backup")
def backup_cmd(
    output: str | None = typer.Argument(
        None, help="Backup file path. Defaults to data/backups/<db>-<ts>.sqlite"
    ),
    keep: int | None = typer.Option(
        None,
        "--keep",
        min=1,
        help="Keep only N newest timestamped backups (default: keep all).",
    ),
) -> None:
    """Create a consistent SQLite backup (non-destructive)."""
    from betdash.db.backup import backup_sqlite

    settings = Settings()
    res = backup_sqlite(settings.db_path, output, keep=_opt(keep))
    typer.echo(json.dumps(res, default=str, indent=2))


@app.command("prune-snapshots")
def prune_snapshots_cmd(
    keep_days: int = typer.Option(
        90, "--keep-days", min=1, help="Keep snapshots newer than N days."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run/--no-dry-run", help="Only report what would be deleted."
    ),
    source: Path | None = typer.Option(None, "--source", help="DB path (default: configured DB)"),
) -> None:
    """Prune old odds snapshots (destructive unless --dry-run)."""
    from betdash.db.maintenance import prune_old_snapshots

    settings = Settings()
    source = _opt(source)
    db_path = Path(source) if source is not None else Path(settings.db_path)
    res = prune_old_snapshots(db_path, keep_days=keep_days, dry_run=dry_run)
    typer.echo(json.dumps(res, default=str, indent=2))
    if not res.get("ok"):
        raise typer.Exit(1)


@app.command("prune-players")
def prune_players_cmd(
    inactive_days: int = typer.Option(
        540,
        "--inactive-days",
        min=1,
        help="Drop matches where both players stopped playing N days before the newest row.",
    ),
    dry_run: bool = typer.Option(True, "--dry-run/--apply", help="Default is a read-only report."),
    vacuum: bool = typer.Option(
        False, "--vacuum/--no-vacuum", help="Compact the DB after deleting rows."
    ),
    source: Path | None = typer.Option(None, "--source", help="DB path (default: configured DB)"),
) -> None:
    """Prune Sackmann history for players who no longer compete."""
    from betdash.db.maintenance import prune_inactive_players

    settings = Settings()
    source = _opt(source)
    db_path = Path(source) if source is not None else Path(settings.db_path)
    res = prune_inactive_players(
        db_path, inactive_days=inactive_days, dry_run=dry_run, vacuum=vacuum
    )
    typer.echo(json.dumps(res, default=str, indent=2))
    if not res.get("ok"):
        raise typer.Exit(1)


@app.command("repair-db")
def repair_db_cmd(
    apply: bool = typer.Option(
        False, "--apply/--dry-run", help="Apply changes; default is dry-run."
    ),
    keep_snapshots_days: int = typer.Option(60, "--keep-snapshots-days", min=1),
    keep_artifacts_days: int = typer.Option(90, "--keep-artifacts-days", min=1),
    source: Path | None = typer.Option(None, "--source", help="DB path (default: configured DB)"),
) -> None:
    """Normalize timestamps and prune old artifacts/orphan-safe maintenance."""
    from betdash.db.maintenance import (
        cleanup_orphans,
        normalize_timestamps,
        prune_old_snapshots,
        prune_prediction_artifacts,
    )

    settings = Settings()
    source = _opt(source)
    db_path = Path(source) if source is not None else Path(settings.db_path)
    report = {
        "db_path": str(db_path),
        "normalize_timestamps": normalize_timestamps(db_path, dry_run=not apply),
        "cleanup_orphans": cleanup_orphans(db_path, dry_run=not apply),
        "prune_snapshots": prune_old_snapshots(
            db_path, keep_days=keep_snapshots_days, dry_run=not apply, vacuum=False
        ),
        "prune_prediction_artifacts": prune_prediction_artifacts(
            db_path, keep_days=keep_artifacts_days, dry_run=not apply, vacuum=False
        ),
        "apply": apply,
    }
    typer.echo(json.dumps(report, default=str, indent=2))


@app.command("dedup-events")
def dedup_events_cmd(
    apply: bool = typer.Option(
        False, "--apply/--dry-run", help="Apply merges; default is a read-only report."
    ),
    source: Path | None = typer.Option(None, "--source", help="DB path (default: configured DB)"),
) -> None:
    """Merge duplicate canonical events (same participants and start hour)."""
    from betdash.db.canonical_dedup import dedup_canonical_events

    settings = Settings()
    source = _opt(source)
    db_path = Path(source) if source is not None else Path(settings.db_path)
    report = dedup_canonical_events(db_path, dry_run=not apply)
    typer.echo(json.dumps(report, default=str, indent=2))
    if not report.get("ok"):
        raise typer.Exit(1)


@app.command("rebuild-db")
def rebuild_db_cmd(
    output: Path = typer.Argument(..., help="Output path for rebuilt DB snapshot"),
    source: Path | None = typer.Option(
        None, "--source", help="Source DB path (default: configured DB)"
    ),
    overwrite: bool = typer.Option(False, "--overwrite", help="Overwrite output if it exists"),
) -> None:
    """Rebuild DB into a fresh FK-enforced snapshot (source is never modified)."""
    from betdash.db.maintenance import rebuild_db

    settings = Settings()
    source = _opt(source)
    src = Path(source) if source is not None else Path(settings.db_path)
    report = rebuild_db(src, output, overwrite=overwrite)
    typer.echo(json.dumps(report, default=str, indent=2))
    if not report.get("ok"):
        raise typer.Exit(code=1)


@app.command("db-audit")
def db_audit_cmd(
    source: Path | None = typer.Option(
        None, "--source", help="DB path to audit (default: configured DB)"
    ),
) -> None:
    """Read-only DB health audit (no mutations)."""
    from betdash.db.maintenance import audit_db

    settings = Settings()
    source = _opt(source)
    db = Path(source) if source is not None else Path(settings.db_path)
    report = audit_db(db)
    typer.echo(json.dumps(report, default=str, indent=2))
    if not report.get("ok"):
        raise typer.Exit(code=1)


@app.command("compact-snapshots")
def compact_snapshots_command(
    dry_run: bool = typer.Option(True, "--dry-run/--apply", help="Default is a read-only report."),
    vacuum: bool = typer.Option(
        False,
        "--vacuum/--no-vacuum",
        help="VACUUM afterwards. Needs an idle DB; the worker must be stopped.",
    ),
    batch: int = typer.Option(50, "--batch", min=1, help="Events per write transaction."),
    source: Path | None = typer.Option(None, "--source", help="DB path (default: configured DB)"),
) -> None:
    """Drop odds snapshots that only repeat the previous price of the same line."""
    from betdash.db.maintenance import compact_snapshots as compact

    settings = Settings()
    source = _opt(source)
    db_path = Path(source) if source is not None else Path(settings.db_path)
    res = compact(db_path, dry_run=dry_run, vacuum=vacuum, batch=batch)
    typer.echo(json.dumps(res, default=str, indent=2))
    if not res.get("ok"):
        raise typer.Exit(1)


@app.command("prune-artifacts")
def prune_artifacts_cmd(
    keep_days: int = typer.Option(
        90, "--keep-days", min=1, help="Keep prediction artifacts newer than N days."
    ),
    dry_run: bool = typer.Option(True, "--dry-run/--apply", help="Default is a read-only report."),
    vacuum: bool = typer.Option(
        False, "--vacuum/--no-vacuum", help="VACUUM afterwards (only when idle)."
    ),
    source: Path | None = typer.Option(None, "--source", help="DB path (default: configured DB)"),
) -> None:
    """Prune old prediction_outcomes/score_distributions rows."""
    from betdash.db.maintenance import prune_prediction_artifacts

    settings = Settings()
    source = _opt(source)
    db_path = Path(source) if source is not None else Path(settings.db_path)
    res = prune_prediction_artifacts(db_path, keep_days=keep_days, dry_run=dry_run, vacuum=vacuum)
    typer.echo(json.dumps(res, default=str, indent=2))
    if not res.get("ok"):
        raise typer.Exit(1)


@app.command("refresh-closing")
def refresh_closing_cmd() -> None:
    n = refresh_closing_lines(_repo())
    typer.echo(f"closing lines refreshed: {n}")


@app.command("refresh-results")
def refresh_results_cmd(
    days: int = typer.Option(3, "--days", min=1, help="How many days back to fetch."),
    tour: list[str] | None = typer.Option(
        None, "--tour", help="Tour to fetch (repeatable); defaults to atp and wta."
    ),
) -> None:
    """Fetch completed match results so predictions can settle."""
    tours = tuple(tour) if tour else ("atp", "wta")
    report = ingest_recent_results(_repo(), days=days, tours=tours)
    typer.echo(json.dumps(report, indent=2, default=str))


@app.command("refresh-clv")
def refresh_clv_cmd() -> None:
    n = backfill_clv(_repo())
    typer.echo(f"clv backfilled: {n}")


@app.command("clv")
def clv_cmd() -> None:
    typer.echo(json.dumps(clv_report(_repo(), min_samples=20), indent=2, default=str))


@app.command("clv-report")
def clv_report_cmd(
    days: int = typer.Option(
        30, "--days", min=1, help="Only include predictions observed in the last N days."
    ),
) -> None:
    typer.echo(json.dumps(clv_report(_repo(), min_samples=20, days=days), indent=2, default=str))


@app.command("signals")
def signals_cmd(limit: int = 20, min_edge: float = 0.03) -> None:
    typer.echo(
        json.dumps(list_signals(_repo(), limit=limit, min_edge=min_edge), indent=2, default=str)
    )


@app.command("flashscore")
def flashscore_cmd(
    live: bool = typer.Option(False, "--live", help="Live tennis matches."),
    search: str | None = typer.Option(
        None, "--search", metavar="NAME", help="Search teams, players or competitions."
    ),
    match: str | None = typer.Option(None, "--match", metavar="ID", help="Flashscore match id."),
    section: str = typer.Option(
        "details",
        "--section",
        help="Match section: details, statistics, h2h, points, odds, summary.",
    ),
    rankings: bool = typer.Option(False, "--rankings", help="Tennis rankings."),
) -> None:
    """Query the local Flashscore sidecar (JSON output)."""
    try:
        client = _flashscore_client()
        if live:
            payload = client.live_matches("tennis")
        elif search:
            payload = client.search(search)
        elif match:
            sections = {
                "details": "match_details",
                "statistics": "match_statistics",
                "h2h": "match_h2h",
                "points": "match_point_by_point",
                "odds": "match_odds",
                "summary": "match_summary",
            }
            method = sections.get(section.casefold())
            if method is None:
                typer.echo(
                    json.dumps(
                        {
                            "error": f"unknown section: {section}",
                            "sections": sorted(sections),
                        },
                        ensure_ascii=False,
                    )
                )
                raise typer.Exit(code=2)
            payload = getattr(client, method)(match)
        elif rankings:
            payload = client.rankings("tennis")
        else:
            typer.echo(
                json.dumps(
                    {"error": "pass one of --live, --search, --match or --rankings"},
                    ensure_ascii=False,
                )
            )
            raise typer.Exit(code=2)
    except FlashscoreError as exc:
        typer.echo(json.dumps({"error": str(exc), "status": exc.status}, ensure_ascii=False))
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(payload, indent=2, default=str, ensure_ascii=False))


@app.command("live-forecast")
def live_forecast_cmd(
    match: str = typer.Option(..., "--match", metavar="ID", help="Flashscore match id."),
    prob: float | None = typer.Option(
        None,
        "--prob",
        min=0.01,
        max=0.99,
        help="Pre-match P(player 1 wins); default: live match-winner market or 0.5.",
    ),
    best_of: int = typer.Option(3, "--best-of", help="Best of 3 or 5."),
    odds: bool = typer.Option(False, "--odds", help="Include bookmaker odds and value signals."),
    min_edge: float = typer.Option(0.03, "--min-edge", help="Minimum edge for a value signal."),
) -> None:
    """Exact in-play probabilities for the five main tennis markets."""
    try:
        client = _flashscore_client()
        entry = find_match(client.live_matches("tennis"), match)
        if entry is None:
            entry = find_match(client.matches("tennis"), match)
        if entry is None:
            typer.echo(json.dumps({"error": f"match not found: {match}"}, ensure_ascii=False))
            raise typer.Exit(code=1)
        try:
            point_by_point = client.match_point_by_point(match)
        except FlashscoreError:
            point_by_point = None
        try:
            odds_payload = client.match_odds(match)
        except FlashscoreError:
            odds_payload = None
        quotes = normalize_odds(odds_payload) if odds_payload else []
        if prob is None:
            winners = [
                q
                for q in quotes
                if q.market == "match_winner" and q.live and is_sane_book([q.odds1, q.odds2])
            ]
            if winners:
                prior = sum(q.fair_probabilities()[0] for q in winners) / len(winners)
                prior_source = "market"
            else:
                prior = 0.5
                prior_source = "default"
        else:
            prior = prob
            prior_source = "manual"
        report = forecast_from_flashscore(entry, point_by_point, prior, best_of=best_of)
        report["prior_source"] = prior_source
        home = str((entry.get("home") or {}).get("name") or "")
        away = str((entry.get("away") or {}).get("name") or "")
        try:
            h2h_payload = client.match_h2h(match)
        except FlashscoreError:
            h2h_payload = None
        if h2h_payload and home and away:
            summary = h2h_summary_from_flashscore(h2h_payload, home, away)
            report["h2h"] = summary.as_dict()
            winner = report["markets"]["match_winner"]
            adjusted = h2h_adjusted_probability(float(winner["p1"]), summary)
            winner["h2h_adjusted"] = {"p1": round(adjusted, 4), "p2": round(1 - adjusted, 4)}
        try:
            stats_payload = client.match_statistics(match)
        except FlashscoreError:
            stats_payload = None
        if stats_payload:
            report["statistics"] = statistics_summary(stats_payload)
        report["serve_coverage"] = serve_coverage(report.get("serve_observations") or {})
        if odds and quotes:
            probabilities = {
                "match_winner": report["markets"]["match_winner"],
                "set_winner": report["markets"]["set_winner"],
            }
            state = live_state_from_flashscore(entry)
            if state is not None:
                serve = report.get("serve_point_probability") or {}
                probabilities.update(
                    quote_probabilities(
                        state,
                        float(serve.get("p1", 0.62)),
                        float(serve.get("p2", 0.62)),
                        quotes,
                    )
                )
            signals = value_signals(
                quotes,
                probabilities,
                min_edge=min_edge,
                kelly_fraction=Settings().kelly_fraction,
            )
            # Compute recommended stake for each value signal using Kelly sizing.
            _repo = Repository(Settings().db_path)
            _journal = BetJournal(_repo)
            try:
                _bankroll = _journal.current_bankroll()
            except Exception:
                _bankroll = 1000.0
            value_signals_with_stake = []
            for signal in signals:
                _stake = signal.kelly_fraction * _bankroll
                _sig = dict(signal.as_dict())
                _sig["stake"] = round(_stake, 4)
                _sig["stake_bankroll_pct"] = (
                    round(_stake / _bankroll * 100, 2) if _bankroll > 0 else 0.0
                )
                value_signals_with_stake.append(_sig)
            report["odds"] = {
                "quote_count": len(quotes),
                "quotes": [quote.as_dict() for quote in quotes],
                "value_signals": value_signals_with_stake,
                "bankroll": _bankroll,
                "kelly_fraction": Settings().kelly_fraction,
            }
    except (FlashscoreError, ValueError) as exc:
        typer.echo(json.dumps({"error": str(exc)}, ensure_ascii=False))
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(report, indent=2, ensure_ascii=False, default=str))


@app.command("import-matches")
def import_matches_cmd(
    ids: str | None = typer.Option(
        None, "--ids", metavar="ID1 ID2 ...", help="Flashscore match ids (space separated)."
    ),
    live: bool = typer.Option(False, "--live", help="Import all live matches."),
    search: str | None = typer.Option(
        None,
        "--search",
        metavar="NAME",
        help="Search teams/players/competitions and import their matches.",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Report without writing."),
) -> None:
    """Bulk import tennis matches from Flashscore into the local DB.

    The project's pipeline starts from a list of tennis matches, so this command
    lets you import many ids at once (or all live/search results) instead of one
    at a time with --match.
    """
    from betdash.config import Settings
    from betdash.db.repository import Repository
    from betdash.normalize.models import RawOdd
    from betdash.normalize.registry import normalize_event

    repo = Repository(Settings().db_path)
    client = _flashscore_client()
    match_ids: list[str] = []
    if live:
        payload = client.live_matches("tennis")
        for comp in payload.get("competitions", []) or []:
            match_ids.extend(
                str(m.get("id")) for m in comp.get("matches") or [] if m.get("id") not in (None, "")
            )
    elif search:
        payload = client.search(search)
        match_ids.extend(
            str(m.get("id")) for m in _flatten_matches(payload) if m.get("id") not in (None, "")
        )
    elif ids:
        match_ids.extend(token for token in ids.replace(",", " ").split() if token)
    else:
        typer.echo(json.dumps({"error": "pass --ids, --live or --search"}, ensure_ascii=False))
        raise typer.Exit(code=2)

    seen: set[str] = set()
    imported = 0
    skipped = 0
    for raw_id in match_ids:
        if raw_id in seen:
            skipped += 1
            continue
        seen.add(raw_id)
        found_entry: dict[str, Any] | None = find_match(client.live_matches("tennis"), raw_id)
        if found_entry is None:
            found_entry = find_match(client.matches("tennis"), raw_id)
        if found_entry is None:
            skipped += 1
            continue
        entry: dict[str, Any] = found_entry
        if not isinstance(entry, dict):
            typer.echo(
                json.dumps(
                    {"error": f"expected dict, got {type(entry).__name__}: {entry!r}"},
                    ensure_ascii=False,
                )
            )
            raise typer.Exit(code=2)
        # Build a minimal RawOdd so normalize_event can canonicalize the event.
        raw = RawOdd(
            bookmaker="flashscore",
            source_event_id=raw_id,
            sport="tennis",
            league="",
            participants=(
                (entry.get("home") or {}).get("name", ""),
                (entry.get("away") or {}).get("name", ""),
            ),
            market="match_winner",
            outcome="p1",
            odds_decimal=1.0,
            observed_at=datetime.now(UTC),
            is_live=bool(entry.get("status") == "live"),  # type: ignore[union-attr]
            start_at=_parse_start(entry.get("start_time")),  # type: ignore[union-attr]
        )
        canonical = normalize_event(raw, _registry())
        if canonical.mapping_confidence < 0.5:
            skipped += 1
            continue
        if not dry_run:
            repo.upsert_canonical_event(canonical)
        imported += 1
    typer.echo(
        json.dumps(
            {
                "imported": imported,
                "skipped": skipped,
                "ids_requested": len(match_ids),
                "dry_run": dry_run,
            },
            ensure_ascii=False,
        )
    )


def _flatten_matches(payload: object) -> list[dict]:
    """Recursively pull match dicts out of any Flashscore payload shape."""
    out: list[dict] = []
    if isinstance(payload, dict):
        if payload.get("id"):
            # A bare match dict (e.g. {"id": ..., "home": ...}) — keep it as a match.
            out.append(payload)
            return out
        for v in payload.values():
            out.extend(_flatten_matches(v))
    elif isinstance(payload, list):
        for item in payload:
            out.extend(_flatten_matches(item))
    return out


def _parse_start(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _registry():
    from betdash.normalize.registry import EntityRegistry

    return EntityRegistry.default() if hasattr(EntityRegistry, "default") else EntityRegistry({})


@odds_app.command("convert")
def odds_convert_cmd(
    american: float | None = typer.Option(None, "--american", help="American odds."),
    decimal: float | None = typer.Option(None, "--decimal", help="Decimal odds."),
    fractional: str | None = typer.Option(None, "--fractional", help="Fractional odds, e.g. 5/2."),
) -> None:
    """Convert odds formats."""
    try:
        if american is not None:
            dec = american_to_decimal(american)
        elif decimal is not None:
            dec = decimal
        elif fractional is not None:
            dec = fractional_to_decimal(fractional)
        else:
            raise ValueError("pass one of --american, --decimal or --fractional")
        if dec is None or dec <= 1.0:
            raise ValueError("odds must be > 1.0")
        payload = {
            "decimal": round(dec, 6),
            "american": decimal_to_american(dec),
            "fractional": decimal_to_fractional(dec),
        }
    except ValueError as exc:
        typer.echo(json.dumps({"error": str(exc)}, ensure_ascii=False))
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps(payload, ensure_ascii=False))


@odds_app.command("ev")
def odds_ev_cmd(
    odds: float = typer.Option(..., "--odds", help="Decimal odds."),
    probability: float = typer.Option(..., "--probability", help="Model probability."),
    stake: float = typer.Option(1.0, "--stake", help="Stake for currency EV."),
) -> None:
    """Expected value and break-even probability."""
    try:
        payload = {
            "odds": odds,
            "probability": probability,
            "stake": stake,
            "expected_value": round(expected_value(odds, probability, stake), 6),
            "breakeven_probability": round(breakeven_probability(odds), 6),
            "implied_probability": round(implied_probability(odds), 6),
        }
    except ValueError as exc:
        typer.echo(json.dumps({"error": str(exc)}, ensure_ascii=False))
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps(payload, ensure_ascii=False))


@odds_app.command("parlay")
def odds_parlay_cmd(
    odds: list[float] = typer.Option(..., "--odds", help="Decimal leg (repeatable)."),
) -> None:
    """Multiply decimal legs into one parlay price."""
    try:
        payload = {"legs": odds, "decimal": round(parlay_decimal(odds), 6)}
        payload["american"] = decimal_to_american(payload["decimal"])
    except ValueError as exc:
        typer.echo(json.dumps({"error": str(exc)}, ensure_ascii=False))
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps(payload, ensure_ascii=False))


@odds_app.command("arb")
def odds_arb_cmd(
    match: str | None = typer.Option(None, "--match", metavar="ID", help="Flashscore match id."),
    live_only: bool = typer.Option(True, "--live-only/--all", help="Only live bets."),
) -> None:
    """Cross-book best prices and arbitrage checks from Flashscore odds."""
    try:
        client = _flashscore_client()
        payload = client.match_odds(match) if match else client.live_matches("tennis")
        report = quote_report(normalize_odds(payload), live_only=live_only)
        report = {"quote_count": len(normalize_odds(payload)), **report}
    except (FlashscoreError, ValueError) as exc:
        typer.echo(json.dumps({"error": str(exc)}, ensure_ascii=False))
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(report, indent=2, default=str, ensure_ascii=False))


@app.command("mcp")
def mcp_cmd() -> None:
    """Run read-only MCP server (stdio) for local agents.

    Exposes status/health/signals/predictions/snapshots/events as tools.
    Requires the optional `mcp` extra: `pip install -e . --extra mcp`
    """
    try:
        from betdash.mcp_server import main as mcp_main
    except Exception as exc:
        typer.echo(json.dumps({"ok": False, "error": str(exc)}, default=str))
        raise typer.Exit(code=1) from exc
    mcp_main()


@app.command("api")
def api_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="API host."),
    port: int = typer.Option(8000, "--port", help="API port."),
    db_path: str | None = typer.Option(
        None, "--db-path", help="Path to SQLite database (default: configured)."
    ),
) -> None:
    """Run the read-only FastAPI research API on HTTP."""
    if db_path:
        import os

        os.environ["DB_PATH"] = db_path
    try:
        import uvicorn
    except ImportError as exc:
        typer.echo(
            json.dumps(
                {"ok": False, "error": f"uvicorn not installed: {exc}"},
                default=str,
            )
        )
        raise typer.Exit(code=1)
    uvicorn.run("betdash.app.api:app", host=host, port=port, log_level="info")


@app.command("bet")
def bet_cmd(
    prediction_id: str,
    stake: float,
    odds: float,
    bookmaker: str | None = None,
    notes: str | None = None,
    risk_override: bool = typer.Option(
        False, "--risk-override", help="Override non-fatal risk blocks."
    ),
) -> None:
    b = BetJournal(_repo()).place(
        prediction_id, stake, odds, bookmaker, notes, risk_override=risk_override
    )
    typer.echo(f"placed {b['bet_id']} stake={stake} odds={odds} bankroll={b['bankroll_after']:.2f}")


@app.command("settle")
def settle_cmd(
    bet_id: str, won: bool = typer.Option(..., "--won/--lost"), notes: str | None = None
) -> None:
    b = BetJournal(_repo()).settle(bet_id, won, notes)
    typer.echo(
        f"settled {bet_id} result={'win' if won else 'loss'} pnl={b['pnl']:.2f} bankroll={b['bankroll_after']:.2f}"
    )


@app.command("pending")
def pending_cmd() -> None:
    typer.echo(json.dumps(BetJournal(_repo()).open_positions(), indent=2, default=str))


@app.command("report")
def report_cmd() -> None:
    typer.echo(json.dumps(BetJournal(_repo()).report(), indent=2, default=str))


@app.command("set-bankroll")
def set_bankroll_cmd(amount: float) -> None:
    BetJournal(_repo()).set_bankroll(amount)
    typer.echo(f"bankroll set to {amount:.2f}")


def main(argv: list[str] | None = None) -> int:
    given = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--doctor", action="store_true")
    parser.add_argument("--tray", action="store_true")
    parser.add_argument("--install-autostart", action="store_true")
    parser.add_argument("--remove-autostart", action="store_true")
    parser.add_argument("--autostart-status", action="store_true")
    parser.add_argument("--install-service", action="store_true")
    parser.add_argument("--remove-service", action="store_true")
    parser.add_argument("--service-status", action="store_true")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--install-worker", action="store_true")
    parser.add_argument("--remove-worker", action="store_true")
    parser.add_argument("--maintenance", action="store_true")
    parser.add_argument("--maintenance-report", action="store_true")
    parser.add_argument("--backup", nargs="?", const="__default__", default=None)
    parser.add_argument("--prune-snapshots", action="store_true")
    parser.add_argument("--keep-days", type=int, default=90)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-start-now", action="store_true")
    parser.add_argument("--no-enable-now", action="store_true")
    parser.add_argument("--no-autostart-dashboard", action="store_true")
    parser.add_argument("--ingest-tennis")
    parser.add_argument("--create-missing-events", action="store_true")
    args, remaining = parser.parse_known_args(given)
    action_flags = [
        args.check,
        args.doctor,
        args.tray,
        args.install_autostart,
        args.remove_autostart,
        args.autostart_status,
        args.install_service,
        args.remove_service,
        args.service_status,
        args.worker,
        args.install_worker,
        args.remove_worker,
        args.maintenance,
        args.maintenance_report,
        args.backup is not None,
        args.prune_snapshots,
        bool(args.ingest_tennis),
    ]
    if remaining and any(action_flags):
        parser.error(f"unrecognized arguments: {' '.join(remaining)}")
    if args.keep_days <= 0:
        parser.error("--keep-days must be > 0")

    if args.check:
        check_cmd()
        return 0
    if args.doctor:
        doctor_cmd()
        return 0
    if args.tray:
        tray_cmd(no_autostart_dashboard=args.no_autostart_dashboard)
        return 0
    if args.install_autostart:
        install_autostart_cmd(start_now=not args.no_start_now)
        return 0
    if args.remove_autostart:
        remove_autostart_cmd()
        return 0
    if args.autostart_status:
        autostart_status_cmd()
        return 0
    if args.install_service:
        install_service_cmd(enable_now=not args.no_enable_now)
        return 0
    if args.remove_service:
        remove_service_cmd()
        return 0
    if args.service_status:
        service_status_cmd()
        return 0
    if args.worker:
        worker_cmd()
        return 0
    if args.install_worker:
        install_worker_cmd()
        return 0
    if args.remove_worker:
        remove_worker_cmd()
        return 0
    if args.maintenance:
        return 1 if _maintenance_failed(run_maintenance()) else 0
    if args.maintenance_report:
        maintenance_report_cmd()
        return 0
    if args.backup is not None:
        backup_cmd(None if args.backup == "__default__" else args.backup)
        return 0
    if args.prune_snapshots:
        prune_snapshots_cmd(keep_days=args.keep_days, dry_run=args.dry_run)
        return 0
    if args.ingest_tennis:
        from betdash.results.ingest import ingest_tennis_results_report

        settings = Settings()
        repo = Repository(settings.db_path)
        report = ingest_tennis_results_report(
            args.ingest_tennis, repo, create_missing_events=bool(args.create_missing_events)
        )
        payload = report.as_dict()
        payload["db_path"] = settings.db_path
        payload["create_missing_events"] = bool(args.create_missing_events)
        print(json.dumps(payload, default=str, ensure_ascii=False, indent=2))
        return 0
    if remaining:
        # Hand typer the original argv. parse_known_args already consumed options
        # that belong to a subcommand (e.g. --keep-days, --dry-run), so passing
        # only ``remaining`` would silently run the command with defaults.
        app(args=given)
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
