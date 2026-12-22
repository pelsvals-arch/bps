# Changelog

## Unreleased

### Added
- Line-market settlement: `total_games` and `game_handicap` predictions are now scored from completed final scores (pushes/retirements/walkovers/match tiebreaks stay unsettled), so 5,700+ previously unmeasured predictions gain Brier/log-loss/CLV history. `set_handicap` stays unsettled until its bookmaker line scale is confirmed.
- `forecast_quality_report()` reports calibration per market (`by_market`) while keeping headline model/market comparison winner-only; the dashboard shows a by-market table and no longer mixes line probabilities into the winner Brier/hit rate. It also excludes old neutral fallback predictions (0.5/no market context) from scored quality metrics and reports their count separately.
- Unified CLI/legacy flags parity; `doctor` command; SQLite backup/maintenance commands.
- Trainer reuses settled cross-uid links (`prediction_result_links`) through `Repository.linked_result_actuals()`, so bookmaker-feed events that never got their own `results` row still contribute training labels and market priors instead of being dropped.
- `model_runs.metrics_json` records `blend_pairs` and `blend_alpha_source` (in addition to OOF/holdout/calibration metrics), and `scripts/model_runs_quality.py` shows them read-only.
- Tray autostart and 24/7 user systemd service management.
- CI quality gates: ruff check/format, pyright, pytest+coverage, pip-audit; pre-commit config.
- Snapshot freshness in `status`/`doctor`; adapter degraded/error observability.
- Root `README.md` and `docs/ops/quality-gates.md`; CI/Make lint+format cover `scripts/`.
- Read-only MCP server (`betdash mcp`) exposing status/health/signals/predictions/snapshots/events, plus local bookmaker API-discovery tooling (`scripts/browser_capture.py`, `scripts/har_summary.py`, `docs/ops/bookmaker-api-discovery.md`).
- Shared worker pid lock so the dashboard/tray and the worker service cannot run collectors/trainers twice.
- Scheduled snapshot retention in the worker (`SNAPSHOT_KEEP_DAYS`, default 90; `SNAPSHOT_PRUNE_INTERVAL_HOURS`, default 24) with `vacuum=False`.
- Worker RSS logging and systemd memory limits (`MemoryHigh=4G`, `MemoryMax=6G`, `MemorySwapMax=1G`).
- Local odds math module and CLI (`betdash odds convert|ev|parlay|arb`) plus informational live cross-book best-price/arbitrage checks from the Flashscore sidecar.

### Changed
- Trainer hot-path caps now come from `betdash.models.limits` (1200 / 120 / 64 / 600). The module re-exports them so tests can still monkeypatch `betdash.models.trainer`.
- Hot-path defaults tuned for 24/7 stability: `poll_seconds=120`, `prediction_refresh_budget_seconds=45`, tighter prediction/snapshot retention, and reduced trainer step/cache/pending limits (`MAX_NEW_ROWS_PER_STEP=120`, `MAX_PENDING_PREDICTION_UIDS=600`, `MAX_SCORE_CACHE_ENTRIES=64`, `MAX_PROCESSED_ROWS=1200`).
- Median consensus over per-book de-vig probabilities.
- Trainer now fits the market blend alpha from linked market-bearing rows instead of leaving it at `0.0` when the checkpoint has no directly resolved market rows.
- Calibration is fitted on pre-holdout rows and then guarded on the holdout: if it worsens holdout log-loss beyond the small tolerance (0.002, n>=50), the trainer drops the curve (identity) so production does not ship a calibration that hurts log-loss. `model_runs.metrics_json` reports `holdout_calibrated` and `calibration_guard`.
- Deterministic collector payload hash (sha256).
- Repository `status()`/read-only connection support for non-mutating checks.
- Winline adapter decodes the real public WebSocket protocol (step-16 dictionaries, step-3 pre-match records, tennis match-winner market 491, odds `u16/100`) with real captured fixtures instead of a synthetic frame format.
- Fonbet discovery sends browser headers (anti-bot HTML is triggered by the default httpx User-Agent) and degrades cleanly on non-JSON responses.
- Trainer steps are incremental: deterministic prediction ids, no-op short-circuit, per-event regeneration, at most 200 new rows per step with persisted backlog, bounded checkpoint rows, cached OOF prefix and score distributions.
- Trainer backlog candidates resolve their decision time lazily, so a bounded 200-row step no longer scans every historical event first.
- Snapshot freshness for training uses wall-clock age; handicap grouping keeps the p1-perspective line for both outcomes.
- Maintenance pruning waits and retries on a busy database, reports the actual rowcount and can skip `VACUUM` (`vacuum=False`).
- Backtest `hit_rate` is thresholded accuracy, matching the trainer's OOF hit rate.
- Backend-selection OOF uses the trainer's 4 h embargo.
- Sackmann feature extraction memoizes name/date parsing and indexes surface records in a single pass (about 2x faster per event).

### Fixed
- Tray deadlock (non-reentrant lock re-entry) on Start/Stop/Quit.
- Missing market prior stored as `None` instead of `0.0`, so it is no longer scored as a real 0% market.
- `snapshot_history(limit)` returns the newest rows instead of the oldest.
- `model_version` is attributed to the current run id.
- `resolve_tennis_market` is set-aware; set-to-set serve rotation respects games parity; Tennis Explorer super-tiebreak scores are no longer truncated.
- Collector health writes can no longer abort a poll; overlapping fetches are skipped per adapter.
- Prediction refresh clears stale rows via `replace_predictions(run_id, rows)`.
- Trainer/worker shutdown no longer blocks on a running training step.
- The worker unit sets `TimeoutStopSec=30` so the bounded shutdown can finish instead of being SIGKILLed.
- Tray AppIndicator backend/start-now behavior for KDE Wayland.
- Autostart/systemd path quoting for paths with spaces.
- Broad silent exception handlers replaced with logging in key paths.
- Winline/collector: "empty snapshot" (no market frames) is treated as degraded no-data, not an error-counter inflation; daily forecast hardened (repo path/canonical name, feature-coverage + market/neutral fallback).
