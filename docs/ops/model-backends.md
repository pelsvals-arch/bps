# Model backends

The trainer picks a backend from `available_backends()` (`logreg`, `hist_gb`,
plus `xgboost`/`lightgbm`/`tabpfn_v2` when their dependencies are installed).
`MODEL_BACKEND=auto` compares them on chronological out-of-fold predictions;
an explicit value pins the backend. `ENABLE_TABPFN_V2` gates TabPFN v2 and
`TABPFN_V2_MODEL_PATH` points at its weights.

## Honest validation rules

- The time holdout is the newest `HOLDOUT_DAYS` (default 60) of resolved rows
  (`analytics/holdout.py:time_holdout`).
- Calibration is fitted on pre-holdout rows only; per market group, with
  identity below `CALIBRATION_MIN_SAMPLES` (default 100).
- Backend selection (`compare_backends` / `collect_backend_oof` in the trainer)
  receives only pre-holdout rows.
- Holdout rows are used only to report metrics, segments and bootstrap CIs.
  After validation the production model is refitted on all rows.

Reports:

```bash
.venv/bin/python scripts/holdout_report.py --days 60          # table
.venv/bin/python scripts/holdout_report.py --days 60 --json   # JSON
.venv/bin/python scripts/ab_backends.py --days 60             # backend A/B
.venv/bin/python scripts/ab_backends.py --days 60 --json
```

Both scripts read `processed_rows` from the trainer checkpoint
(`data/checkpoints/trainer_checkpoint.json` by default).

Latest holdout report (2026-12-07, 68-day window, model `hist_gb`): n=1074,
log-loss 0.7546, Brier 0.2684, accuracy 0.5736, ECE 0.3226; no two-book market
coverage. Segment log-loss: clay 0.7374 (n=533), hard 0.7712 (n=422), grass
0.6955 (n=45), unknown 0.7893 (n=64), carpet 1.0160 (n=10). The high ECE means
calibration on recent rows deserves review.

## TabPFN v2

Default: **disabled** (`ENABLE_TABPFN_V2=false`).

Enable it only when `scripts/ab_backends.py` shows the holdout 95% CI for its
delta log-loss (baseline − tabpfn) excluding zero in its favour
(`ci_lo > 0`). A CI that includes zero, or that favours the baseline, keeps it
disabled. The trainer records the current decision in the `tabpfn_v2_decision`
metric.

Current decision: **keep disabled**. Run on 2026-12-07 against the trainer
checkpoint with a 68-day window (the default 60 yielded no holdout rows): no
`tabpfn_v2` holdout predictions were produced on this host, so there is no CI
that excludes zero in its favour. The remaining A/B (1074 of 1200 rows):

| backend    | n    | log-loss | Brier  | Δlog-loss vs hist_gb | 95% CI             |
|------------|------|----------|--------|----------------------|--------------------|
| blend_top2 | 1074 | 0.7903   | 0.2893 | -0.0357              | [-0.0605, -0.0075] |
| hist_gb    | 1074 | 0.7546   | 0.2684 | 0 (baseline)         | -                  |
| logreg     | 1074 | 1.4629   | 0.3809 | -0.7083              | [-0.8339, -0.5872] |

The blend's CI excludes zero but in the wrong direction (it is worse), so it
is not adopted. No holdout row had two-book market coverage, so the market
delta is still not computable. Re-run `scripts/ab_backends.py --days <N>` on a
host where TabPFN can load and update this section with the resulting CI
before flipping `ENABLE_TABPFN_V2`.

## Backend blend

`blend_top_two` adds an equal-weight blend of the two best backends (by OOF
log-loss on their common rows) as a candidate. The trainer may select
`blend_top2`; predictions average the component probabilities. The blend is
only adopted when the holdout A/B favours it over the best single backend.

Current decision: blend is **not adopted**. In the latest A/B it was worse
than `hist_gb` (0.7903 vs 0.7546, Δ -0.0357, 95% CI [-0.0605, -0.0075]).
