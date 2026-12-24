# Changelog

## Unreleased

### Added
- Read-only FastAPI research API (`src/betdash/app/api.py`) with `/health`, `/status`, `/adapters`, `/predictions`, `/signals`, `/runs`, `/metrics`; CLI `python -m betdash.app api` (uses `--db-path`/`DB_PATH`).
- Read-only Polymarket tennis reference adapter (`polymarket`, CLOB API) wired into dashboard default adapters.
- Hot-contour cheap OOF metrics (bounded pre-result Elo/Glicko) and top feature-importance summary in trainer light metrics.
- Paper-trading/live-odds analytics improvements from comparable open-source study (`docs/research/similar-projects-complexity-2026-12.md`): `paper_trade.summarize()` now resamples whole matches for ROI/hit-rate bootstrap CIs (falling back to signal-level when matches are unique), reports `bootstrap_unit` and compounded fractional-Kelly `kelly_compounded` (bankroll path, drawdown, bust guard), and an `is_sane_book` overround guard (`0.98..1.25` implied sum) drops stale/corrupt two-way quotes in consensus, live value signals, live-forecast market priors, and `scripts/paper_trade.py` while leaving raw quote parsing intact.
- SQLite audit/repair tooling: read-only `db-audit`, `rebuild-db` (FK-enforced snapshot from a read-only source, `schema_rebuild.sql`; production now runs this FK schema with `predictions -> model_runs`, `prediction_outcomes -> predictions`, `score_distributions -> model_runs`), `prune-artifacts`, and `--source` on maintenance commands for safe snapshot work. `PREDICTION_ARTIFACT_KEEP_DAYS` (default 90) separates settled outcome/score-distribution retention from `PREDICTION_KEEP_DAYS` (21). `backup --keep N` prunes older timestamped backups. Canonical-event dedup is now a reusable `betdash.db.canonical_dedup` module with a `dedup-events` CLI command and runs in the worker's daily maintenance (`DEDUP_AUTO_APPLY`, default true).
- Line-market settlement: `total_games` and `game_handicap` predictions are now scored from completed final scores (pushes/retirements/walkovers/match tiebreaks stay unsettled), so 5,700+ previously unmeasured predictions gain Brier/log-loss/CLV history. `set_handicap` stays unsettled until its bookmaker line scale is confirmed.
- `forecast_quality_report()` reports calibration per market (`by_market`) while keeping headline model/market comparison winner-only; the dashboard shows a by-market table and no longer mixes line probabilities into the winner Brier/hit rate. It also excludes old neutral fallback predictions (0.5/no market context) from scored quality metrics and reports their count separately. It now also reports a `closing` benchmark against de-vigged closing lines (`log_loss_model`, `log_loss_market`, `brier_model`, `brier_market`, `delta_log_loss`, `beats_closing_log_loss`) from stored `predictions.closing_odds`, skipping incomplete/implausible closing pairs.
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
- Worker RSS logging and systemd memory limits (`MemoryHigh=3700M`, `MemoryMax=4G`, `MemorySwapMax=1G`).
- Local odds math module and CLI (`betdash odds convert|ev|parlay|arb`) plus informational live cross-book best-price/arbitrage checks from the Flashscore sidecar.
- Maintenance runs append a compact model-selection record to `data/checkpoints/model_trials.jsonl` (backend, blend, selection reason, comparison scores, gate verdict, runtime and peak RSS) so model-selection attempts are kept as a history instead of being overwritten each night.

### Changed
- Hourly WAL maintenance truncates the -wal file only after a PASSIVE checkpoint reports busy=0, so the file shrinks to the 8 MiB journal limit without blocking readers.
- Hot worker runs a PASSIVE WAL checkpoint hourly at minute 50. TRUNCATE remains only for idle VACUUM, so checkpointing does not block readers.
- Writable SQLite connections keep WAL and synchronous=NORMAL, and now set journal_size_limit to 8 MiB with wal_autocheckpoint=1000.
- SQLite repository connections cap the pager at 8 MiB (`cache_size=-8192`), disable mmap, and keep temporary tables on disk.
- Trainer hot-path caps now come from `betdash.models.limits` (1200 processed rows, 120 new rows per step, 64 score-cache entries, 600 pending prediction UIDs). Overflow drops the oldest score-cache entry instead of clearing the cache.
- Bookmaker HTTP adapters (`JsonFamilyAdapter`, `MarathonAdapter`, `PolymarketAdapter`) keep one persistent `httpx.Client` across polls instead of opening a fresh TLS connection every 2-minute poll, and replace it only after a transport error. `JsonFamilyAdapter` also remembers the last working line-host set, so repeat polls skip the `/urls.json` discovery handshake; a failed attempt clears the cache and rediscovers within the same poll. Motivated by the 2026-12-22 latency probe (`docs/research/2026-12-22-bookmaker-access-latency.md`): TLS handshakes, not payloads, dominate bookmaker latency and intermittently stall for every client.
- Blend-weight fitting now also uses settled results linked through `prediction_result_links` (`Repository.linked_result_actuals()` / `linked_result_rows()`). Before this, bookmaker-feed score distributions never joined results by uid, so the weight stayed at the 0.5 default even when settled matches were available; on the current database it now fits from 555 settled matches instead of 0.
- Consensus benchmark exposes `consensus_detail()` with the probability, the number of independent sources and the number of fresh bookmaker labels behind them; backtest signal rows store the book count as `book_count` next to `coverage_count`.
- Backend simulation comparison now streams one row at a time and keeps only scalar losses (`SimulationMarketsAccumulator`), instead of holding every row's score distributions in memory during maintenance.
- Consensus benchmark drops snapshots older than `CONSENSUS_MAX_AGE_HOURS` (24h) when callers pass a reference time (backtest signals, CLV close, training features), so books that stopped updating no longer set the fair price.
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
- Research API `--db-path` now maps to `DB_PATH` (the actual pydantic setting name), so custom DB paths are honored by the API/CLI.
- Python exception handlers normalized to `except (TypeError, ValueError):` form in affected modules (prevents incorrect Python 3 exception-binding behavior).
- `python -m betdash.app <subcommand>` no longer drops options that the legacy argparse wrapper also declares (`--keep-days`, `--dry-run`, `--no-start-now`, ...): the typer app now receives the original argv instead of the remainder, so `prune-snapshots --keep-days 60 --dry-run` really keeps 60 days and stays read-only instead of silently pruning with defaults.
- Maintenance no longer loads the whole `score_distributions` table while fitting the score-blend weight: only events with a settled result are scanned, rows are streamed one at a time, and candidate weights use scalar masses instead of building blended distributions. This removes the ~12 GB peak RSS and ~45 s scan that made maintenance hit the systemd memory limit.
- Outcome linking no longer holds SQLite's write lock while resolving player names: `link_prediction_results` now pre-filters candidate results by date and computes all pending links before writing in 500-row chunks, so the hourly `:35` backfill (previously ~4 minutes, with `database is locked` collector failures at 10:36–10:38) releases the lock between short commits.
- Hourly SQLite writers no longer starve the collector: `refresh_closing_lines`, `backfill_clv` and `backfill_prediction_outcomes` are staggered across minutes `:05`/`:20`/`:35` instead of sharing one trigger, `backfill_clv` rewrites only changed closing prices, and both CLV and outcome backfills commit in short chunks. This removes the recurring `database is locked` ingest failures seen when a single 16k–21k-row transaction held the write lock for minutes.
- SQLite schema-ensure no longer builds and immediately drops the ~223 MB explicit unique snapshot index on every process start; it only creates it when the table lacks a `UNIQUE` autoindex.
- `Trainer._write_model_run` uses an upsert instead of `INSERT OR REPLACE`, so re-writing a run no longer cascade-deletes its score distributions under FK enforcement.
- New `predictions`/`results` rows write explicit `created_at` with `+00:00`, so timestamp drift no longer returns after the worker's trainer/results steps.
- `cleanup_orphans`/`rebuild_db` now clear settled predictions that have no outcome row, backfill `settled_at` from outcomes, and drop orphan `event_observations`; the canonical-event dedup remaps `event_aliases` and resolves PK/UNIQUE collisions for duplicate `events`, `results`, `score_distributions`, `feature_values`, `event_observations` and `prediction_result_links` instead of skipping the whole group.
- MCP server supports both SDK 1.x (`FastMCP`) and 2.x (`MCPServer`), so `pip install -e '.[mcp]'` is no longer silently broken on mcp 2.x.
- Test SQLite connections in maintenance tests use the closing helper, removing `ResourceWarning: unclosed database` on GC.
- Non-project tools that pinned older transitive dependencies (`tabpfn-client`, `browser-use`, `browser-harness`) were moved to `~/.venvs/betdash-tools`, so `uv run pip check` reports no broken requirements for the project venv.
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
