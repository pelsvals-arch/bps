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

## TabPFN v2

Default: **disabled** (`ENABLE_TABPFN_V2=false`).

Enable it only when `scripts/ab_backends.py` shows the holdout 95% CI for its
delta log-loss (baseline − tabpfn) excluding zero in its favour
(`ci_lo > 0`). A CI that includes zero, or that favours the baseline, keeps it
disabled. The trainer records the current decision in the `tabpfn_v2_decision`
metric.

Current decision: **keep disabled**. Run on 2026-12-07 against the 200-row
trainer checkpoint (rows 2026-09-26..2026-10-02, so a 68-day window was used
instead of the default 60 to obtain a holdout): TabPFN v2 was not evaluated
(`--no-tabpfn`, to avoid loading its weights on this host), so there is no CI
that excludes zero in its favour. The remaining A/B:

| backend   | n  | log-loss | Brier  | Δlog-loss vs hist_gb | 95% CI          |
|-----------|----|----------|--------|----------------------|-----------------|
| blend_top2| 78 | 0.7288   | 0.2573 | +0.0071              | [-0.0517, 0.0738] |
| hist_gb   | 78 | 0.7359   | 0.2558 | 0 (baseline)         | -               |
| logreg    | 78 | 0.8101   | 0.2817 | -0.0742              | [-0.2114, 0.0618] |

All holdout rows had market coverage below two books, so the market delta was
not computable. Re-run `scripts/ab_backends.py --days <N>` (without
`--no-tabpfn` on a host where TabPFN can load) and update this section with
the resulting CI before flipping `ENABLE_TABPFN_V2`.

## Backend blend

`blend_top_two` adds an equal-weight blend of the two best backends (by OOF
log-loss on their common rows) as a candidate. The trainer may select
`blend_top2`; predictions average the component probabilities. The blend is
only adopted when the holdout A/B favours it over the best single backend.

Current decision: blend stays a candidate only. In the A/B above it had the
best point estimate (0.7288 vs 0.7359) but its CI includes zero, so there is
no clear holdout evidence to adopt it by default.
