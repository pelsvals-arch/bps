# Chat review follow-up design

**Goal:** close the honesty gaps found in the Qwen/DeepSeek review of `e0f4d4d`.

## Intent

The settled-prediction report and Backtest Lab still invite a reader to treat all-sides, row-based numbers as model performance. Line markets without a line are stored as 0.5/0.5. The legacy stake fallback uses a key production never writes.

## Approach

1. Keep `settled_prediction_report` but make its semantics honest:
   - dedup recency uses `observed_at`, then `settled_at`, then `prediction_id`;
   - `coverage_settled` divides by events that have predictions;
   - missing odds exclude a row only from flat-stake ROI, not from Brier/hit-rate/CLV.
2. Rename the Backtest Lab cards: “All-sides P&L (descriptive)” and “Paired-outcome rate”.
3. Skip line markets with `line is None` in `_generate_predictions`.
4. Verify all production `_build_metrics` calls pass `oof_rows`; keep the legacy fallback only for direct tests/callers.
5. Document the pure-market handicap fallback when score distribution is unavailable.

## Rejected

- A pick-rule or real staking strategy: no validated rule or closing-line evidence; out of scope.
- Per-line coverage/devig/alpha validation: needs OOF work; deferred explicitly.
- Changing `consensus_prob` public signature: already deferred by the previous plan.

## Constraints

- Python `>=3.12,<3.13`, full pytest green, TDD, contextual commits.
- No schema, adapter, `FEATURES_VERSION`, dependency, or GitHub changes.

## Non-goals

No new model, retraining, per-market alpha, set-period data, push-mass pricing, or betting advice.
