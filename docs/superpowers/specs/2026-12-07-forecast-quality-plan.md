# Forecast quality plan (2026-12-07)

Approved by the user with "делай все пункты" after the 7-point proposal.
Decisions below are my calls; correct one and I adjust.

## 1. Closing line and CLV

Problem: `canonical_events.market_close_at` is never populated in production
and `refresh_closing_lines`/`backfill_clv` are not scheduled, so CLV is always 0.

Changes:
- `Repository.close_markets_for_started_events(now)`: for events with
  `start_at <= now` and `market_close_at IS NULL`, set it to the latest
  pre-start `observed_at` from `odds_snapshots` (set once, never overwritten).
- Call it from the collector after a successful batch save (cheap, indexed).
- Worker: hourly jobs for `refresh_closing_lines(settings, repo)` and
  `backfill_clv(repo)`; both idempotent, `max_instances=1`.
- Dashboard: CLV column per market and a summary card; CLI `clv-report --days N`.

Tests: close set once from pre-start snapshots (not from a post-start one);
future events untouched; CLV backfilled for a settled prediction; report buckets.

Files: db/repository.py, ingest/collector.py, app/worker.py, backtest/closing.py,
backtest/clv.py, app/dashboard.py, app/cli.py, tests/*.

## 2. Honest validation

Problem: the backend is chosen on OOF and reported on the same OOF.

Changes:
- `analytics/holdout.py`:
  - `time_holdout(rows, days=settings.holdout_days)`: the newest `days` of
    resolved rows are never used for fit/calibration/backend selection.
  - `evaluate_holdout(...)`: log-loss, Brier, accuracy, n, market log-loss,
    delta vs market.
  - `bootstrap_delta_ci(..., n=1000, seed=7)`: percentile CI for delta log-loss
    and Brier.
  - `segment_report(...)`: favorite/underdog (market p>=0.5), coverage <2 vs >=2,
    surface, odds buckets (<=1.5, 1.5-2.5, >2.5).
- Script `scripts/holdout_report.py` prints a table and JSON
  (`--days`, `--json`); wired into the CLI later if item 1's owner has room.
- Backend selection (`compare_backends`) must receive only pre-holdout rows.

Tests: synthetic rows with a known edge; CI covers 0 for a null model; segments.

Files: analytics/holdout.py (new), analytics/oof_performance.py,
scripts/holdout_report.py, models/trainer.py (pass holdout split), tests.

## 3. Per-market calibration

Problem: one isotonic calibration is shared across all markets.

Changes:
- Calibration keyed by market group: match_winner, total_games, game_handicap,
  total_points, set_handicap; identity when n < `calibration_min_samples`.
- Old checkpoint format (single breakpoint list) migrates to match_winner.
- Metrics: ECE, reliability bins (10), per-group sample counts; predictions
  expose the group used and its sample count.
- Confidence is reduced when market coverage < 2 (no market prior).

Tests: migration, small-n identity, per-group monotonicity, ECE of a perfect
and a miscalibrated set.

Files: models/trainer.py, analytics/*, tests.

## 4. Features

Add as-of decision time (no leakage): rest_days, matches_7d, matches_14d,
win_streak, loss_streak, best_of, rank_delta_30d (when rank history exists),
indoor/surface-speed when tournament metadata provides it (skip and document
otherwise), travel/timezone only if venue data exists.

Leakage test: for an event at T, build features against a repository copy
truncated to <= T and against the full one; they must be equal.

Files: models/features.py, tests/models/test_features_leakage.py.

## 5. TabPFN v2 and backend blend

- A/B on the item-2 holdout: per backend log-loss/Brier with CI.
- Enable tabpfn_v2 only if the holdout CI excludes 0 in its favor; otherwise
  keep it off and record why.
- Add an equal-weight blend of the top two backends as a candidate and pick by
  holdout.
- Document results in docs/ops/model-backends.md.

Files: models/estimators.py, scripts/ab_backends.py (new),
docs/ops/model-backends.md.

## 6. Betting and risk

- Fractional Kelly (`kelly_fraction`, default 0.25) on the lower confidence
  bound of the model probability, not the point estimate.
- Edge after de-vig; skip if edge < `min_edge` (3%).
- Exposure caps: `max_event_exposure`, `max_daily_exposure`; reject with reason.
- `bet report` adds ROI, CLV, hit rate, max drawdown.

Files: bets/journal.py, app/cli.py (report only), config.py, tests.

## 7. Infrastructure

- Adapter degradation alert: after `alert_degraded_polls` consecutive degraded
  polls, log a warning and append a JSON line to `data/alerts.jsonl`; POST to
  `alert_webhook_url` when set (best effort, never raises).
- Calibration drift: weekly job compares recent ECE with the stored one and
  alerts above 0.05.
- VACUUM: weekly job at 04:00 local with `vacuum=True`; skip if the DB is busy.
- CI: `slow` pytest marker; a separate optional CI job runs `-m slow`.

Files: app/worker.py, .github/workflows/ci.yml, pyproject.toml, tests.
