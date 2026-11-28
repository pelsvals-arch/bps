# Settled prediction report design

**Goal:** replace the dashboard's dummy constant-model backtest with a report built from predictions that have already been settled and stored locally.

## Why

The dashboard's Backtest Lab currently runs `BacktestEngine` with a local `_Const` model that always predicts `0.5`. It labels the result "placeholder/demo". Meanwhile the project already settles match-winner predictions into `prediction_outcomes` (`actual`, `brier`, `log_loss`, `clv`) and already has honest metric functions in `backtest.metrics`. Those results are not shown. A user reading the dashboard today sees a simulated number instead of the predictions the project actually made.

## Goals

- Compute ROI, Brier, log loss, hit rate, CLV and drawdown from settled `prediction_outcomes` rows using the existing `backtest.metrics.all`.
- Make the dashboard show that report and label it correctly: historical settled predictions, not an out-of-sample backtest and not betting advice.
- Keep the `paper_only` disclaimer and the existing `n_events` / `n_results` counts.
- Expose explicit sample counts and the existing `MIN_EDGE_SAMPLES = 30` guard so `roi() == 0.0` on empty data cannot be mistaken for a measured result.

## Non-goals / anti-goals

- No new model training, walk-forward rerun, or dummy model.
- No schema, adapter, or `FEATURES_VERSION` change.
- No new dependency and no lock file (the local `.venv` is 3.14 while the project pins `<3.13`, so freezing it would be misleading).
- No betting execution, stake recommendation, or claim of profitability.
- No GitHub push or PR in this round.

## Approaches considered

1. **Use stored settled predictions (chosen).** Join `prediction_outcomes` to `predictions` and `canonical_events`, build `PredictionRecord` objects, and pass a `BacktestReport` to the existing metrics. Smallest honest change; reuses tested metric code. Limitation: these are historical settled predictions, not a fresh OOF backtest — the UI must say so.
2. **Run a fresh walk-forward backtest with the real trainer.** More faithful to model development, but expensive, needs a checkpoint and feature version, and would report a hypothetical model rather than the predictions actually generated. Rejected.
3. **Keep the dummy model but relabel it.** Cheap but still misleading: the numbers are not the project's predictions. Rejected.

## Decisions

- New pure module `src/betdash/analytics/settled_metrics.py` exposing `settled_prediction_report(repo: Any) -> dict[str, Any]`.
- Select rows with a usable `odds_decimal` and parseable `observed_at` / `event_start_at`; skip unusable rows rather than invent values. `league` falls back to `"unknown"`.
- Build `BacktestReport(predictions=records, clv_sample_count=count_of_non_null_clv, signals=[])` and return `backtest.metrics.all(report)` augmented with `report` (the `BacktestReport` itself), `settled_count`, `source="settled_predictions_not_oof"`, and a human-readable `note`.
- `Dashboard.backtest_lab()` calls the new module-level function; `_render_backtest_lab` shows the summary metrics and the historical/not-OOF note, keeping the no-execution disclaimer.

## Constraints

- Python `>=3.12,<3.13`; full pytest suite must stay green.
- TDD: every task starts with a failing test.
- Commit with contextual-commits action lines.
- Work only in `.worktrees/impl`; do not touch the GitHub remote.
