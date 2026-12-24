# Model backends

The trainer picks a backend from `available_backends()` (`logreg`, `hist_gb`,
plus optional backends that pass readiness checks). `available_backends(smoke=True)`
requires a tiny fit+predict smoke test for `xgboost`/`lightgbm`/`catboost`: package
presence (`find_spec`) alone no longer counts as readiness, because native CUDA/
ROCm libraries can fail at load or fit time. `backend_probe_report()` returns the
reason for each refusal; `available_backends(smoke=False)` lists importable
optional backends for explicit research use (`MODEL_BACKEND=tabpfn`,
`scripts/ab_backends.py`). TabPFN is never smoke-fitted in unattended selection.

`MODEL_BACKEND=auto` compares only `AUTO_BACKEND_CANDIDATES = (logreg, hist_gb,
catboost)` on chronological out-of-fold predictions; LightGBM stays excluded
until CVE-2026-92786 is fixed upstream and a ROCm/Python 3.14 proof passes, and
XGBoost/TabPFN remain research-only challengers validated via holdout A/B. An
explicit `MODEL_BACKEND` is not restricted by this policy. `ENABLE_TABPFN` gates
TabPFN, `TABPFN_MODEL_VERSION` defaults to `v3.5-fast`, and `TABPFN_MODEL_PATH`
points at local weights (the worker service loads the ROCm libraries for it).

Quarantine details (2026-12-24): `lightgbm` is no longer a declared extra (it
remains only as a transitive tabpfn dependency in the lockfile), has no entry
in `backend_tuning.DEFAULT_GRIDS`, and fails the readiness smoke in the ROCm
environment (`librccl.so.1`). The `xgboost` extra is pinned to `>=3.5.0`
(the local ROCm environment uses the `amd-xgboost` fork, installed manually).
`skops` is a runtime dependency used for sklearn artifact serialization.

Tree defaults are regularized (XGBoost `n_estimators=100`, learning rate 0.05,
subsample/colsample, min child weight and L2; LightGBM subsampling/colsample
and L2), and CatBoost is part of the tuning whitelist/grid.

## Failure contract and artifact integrity

- CUDA→CPU retry in `fit_backend` only happens on device/CUDA/ROCm/librccl/NCCL
  errors; hyperparameter or data errors propagate immediately.
- `collect_backend_oof`, `collect_backend_holdout` and `compare_backends` accept
  `errors: dict[str, str] | None` and record a short reason on fit/predict
  failure instead of silently continuing; partial predictions for that backend
  are dropped.
- `Trainer._fit_model` stores `backend_selection.fit_errors` and
  `backend_selection.fallback_reason`. Failed backends are excluded from scoring
  and `blend_top_two`; if every candidate fails, `model_backend` is `None` (not
  a false `logreg` claim).
- `Trainer._predict_with_model` raises `BackendPredictionError` for unknown,
  empty or broken models instead of substituting `0.5`. OOF/diagnostic callers
  log ERROR and skip affected rows; prediction generation logs ERROR and
  switches the event to the Elo/Glicko fallback with `error` in the reason and
  `model=None` (so no market blend is applied to the fallback estimate).
- Model artifacts use `ARTIFACT_FORMAT=3`: a signed ZIP container with a JSON
  manifest and per-component native payloads — skops for sklearn
  (`logreg`/`hist_gb`, restricted to `sklearn.*` trusted types on load),
  CatBoost `.cbm`, XGBoost JSON booster, JSON for `constant`. `tabpfn` and
  `lightgbm` components (torch-backed / quarantined) fall back to a
  component-level pickle inside the signed container. The sidecar carries
  `schema_version`, `features_version`, `backend_versions` and HMAC-SHA256
  (`signature_hmac`) over canonical sidecar + payload. Loading refuses a
  missing/wrong key, tampered payload, unknown `backend_type`, or mismatched
  installed backend versions. Legacy format-1 (unsigned pickle) and format-2
  (signed pickle at the legacy checkpoint key location) artifacts remain
  loadable and are upgraded on the next save.
- Signing-key resolution: `BETDASH_ARTIFACT_HMAC_KEY` (value) →
  `BETDASH_ARTIFACT_KEY_FILE` (path) → per-user data path
  `$XDG_DATA_HOME/betdash/artifact-hmac.key` (created 0600, parent 0700) →
  legacy `checkpoint_dir/.artifact_hmac.key` (read-only fallback, never
  created). Keeping the key outside `checkpoint_dir` means an attacker who
  can rewrite the artifact and sidecar still cannot re-sign them.
- `doctor` counts stale adapters only among actively polled bookmakers
  (`ACTIVE_BOOKMAKERS` in `config.py`); decommissioned pari/bettery health
  rows (json_family dedup, a464a24) no longer warn forever.

## Cross-uid result links

Bookmaker-feed events often have no `results` row under their own
`event_uid`; the results feed uses a different canonical uid. The hourly
linker resolves those pairs and the trainer consumes the settled labels via
`Repository.linked_result_actuals()`. This keeps market-bearing rows in
training and lets `fit_blend_alpha` learn from real market pairs instead of
leaving the blend at `0.0`. Recent `model_runs.metrics_json` reports
`blend_pairs` and `blend_alpha_source` so the decision is auditable.

## Honest validation rules

- The time holdout is the newest `HOLDOUT_DAYS` (default 60) of resolved rows
  (`analytics/holdout.py:time_holdout`).
- Calibration is fitted on pre-holdout rows only; per market group, with
  identity below `CALIBRATION_MIN_SAMPLES` (default 100).
- The curve must also survive an honest check: it is applied to the holdout
  rows and dropped (calibration becomes identity) when it worsens holdout
  log-loss by more than `CALIBRATION_HOLDOUT_TOLERANCE` (0.002) with at least
  `CALIBRATION_HOLDOUT_MIN_ROWS` (50) rows. The decision is reported as
  `calibration_guard` and the calibrated holdout metrics as
  `holdout_calibrated` in `model_runs.metrics_json`.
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

Latest holdout report (2026-12-07, 68-day window, model `hist_gb`): n=1072,
log-loss 0.7732, Brier 0.2756, accuracy 0.5700, ECE 0.1831; no two-book market
coverage. Segment log-loss: clay 0.7468 (n=531), hard 0.7914 (n=422), grass
0.7972 (n=45), unknown 0.8012 (n=64), carpet 1.1227 (n=10).

## Calibration review (2026-12-07)

The earlier ECE 0.3226 was inflated by a binning bug in
`calibration_report`: the last bin used `p <= hi` as a fallback, so it also
matched every probability already counted in earlier bins and the ECE
denominator effectively saw the sample twice. Bins now partition the sample
(counts sum to n) and carry an `over`/`under` direction per bin.

Per market group (68-day holdout, model `hist_gb`):

| group | pre-holdout OOF | holdout raw | holdout calibrated |
|-------|-----------------|-------------|--------------------|
| match_winner | n=102, ECE 0.2463, log-loss 2.0057 | n=1072, ECE 0.1831, log-loss 0.7732 | n=1072, ECE 0.0909, log-loss 0.6951 |
| total_games / game_handicap / total_points / set_handicap | 0 rows | 0 rows | 0 rows (identity) |

Diagnosis: the only group with OOF rows is `match_winner`; the line-market
groups have no OOF pairs, so their calibration is identity by construction and
cannot explain the ECE. The pre-holdout OOF ECE (0.2463) is the same order as
the raw holdout ECE (0.1831), and the isotonic curve fitted on pre-holdout OOF
*improves* the holdout check (ECE 0.0909, Brier 0.2509 vs 0.2756). The cause is
genuine model miscalibration (over-confidence in the 0.4-1.0 bins, especially
0.6-0.9), not an overfit per-market isotonic curve.

Method choice was made on pre-holdout OOF only, with expanding time folds
(`compare_calibration_methods`). With the configured
`CALIBRATION_MIN_SAMPLES=100` there is a single 100-train/2-validation fold,
which is inconclusive. A relaxed diagnostic at 50 samples (6 folds) put
shrunk isotonic (0.25) first overall (log-loss 0.7439 vs isotonic 0.7565) but
it won fewer than half of the folds, so the evidence is not clear. Decision:
**keep isotonic calibration**. Platt scaling looked better on the holdout as
a check, but that is not selection evidence and was not adopted.

## TabPFN (current default: v3.5-fast)

TabPFN is a loaded, optional backend. The project keeps local weights in
`TABPFN_MODEL_PATH`; the 334 MB `v3.5-fast` safetensors file is usable on this
host with PyTorch/ROCm. The A/B script passes the configured weight path and
version to `collect_backend_holdout`, and starts TabPFN before native backends
so mixed A/B runs do not hit the AMD native-library load conflict.

Enable TabPFN only when `scripts/ab_backends.py` shows the holdout 95% CI for
its delta log-loss (baseline - tabpfn) excluding zero in TabPFN's favour
(`ci_lo > 0`). A CI that includes zero, or favours the baseline, keeps it
disabled.

Current 400-row 60-day holdout run (2026-12-23):

| backend    | n   | log-loss | Brier  | delta-log-loss mean vs logreg | 95% CI |
|------------|-----|----------|--------|-------------------------------|--------|
| tabpfn     | 400 | 0.5615   | 0.1921 | +0.0198                       | [-0.0070, 0.0456] |
| logreg     | 400 | 0.5813   | 0.1994 | 0 (baseline)                  | -      |
| catboost   | 400 | 0.5834   | 0.1985 | -0.0020                       | [-0.0240, 0.0227] |
| blend_top2 | 400 | 0.5754   | 0.1959 | +0.0059                       | [-0.0054, 0.0189] |

TabPFN has the best point estimates, but its bootstrap CI includes zero, so the
configured gate keeps it disabled. The current 24/7 default remains `auto`, and
TabPFN remains opt-in; no API token is needed after local license acceptance and
weight download. Re-run this A/B after SQLite remediation or material feature
changes. Update this section only if `ci_lo > 0` and the project edge/CLV gates
also pass.

## Backend blend

`blend_top_two` adds an equal-weight blend of the two best backends (by OOF
log-loss on their common rows) as a candidate. The trainer may select
`blend_top2`; predictions average the component probabilities. The blend is
only adopted when the holdout A/B favours it over the best single backend.

Current decision: blend is **not adopted**. In the latest A/B it was worse
than `hist_gb` (0.8063 vs 0.7732, Δ -0.0330, 95% CI [-0.0597, -0.0072]).

## Per-year backend scores

`backend_comparison_by_year` in run metrics re-scores each backend's OOF pairs
split by event year (`estimators.scores_by_year`). The dashboard renders it as
"Бэкенды по годам". Aggregate OOF can hide a regime shift: a backend may win
overall and lose the most recent season. Treat a backend whose latest year is
worse than its aggregate as unproven, and prefer the one that also wins
recently. This does not change selection logic — candidates are still chosen
on pre-holdout OOF log-loss.

## Backend hyperparameter tuning

The built-in tree defaults are regularized rather than tiny (XGBoost
`n_estimators=100`, LightGBM with subsampling/L2) so the worker loop stays
cheap while raw probabilities stay away from 0/1. The maintenance contour can
explore a bounded grid and persist the winner (CatBoost is included):

- `BACKEND_TUNING_ENABLED=1` turns it on (default off; only the heavy
  maintenance trainer runs it).
- `BACKEND_TUNING_ROWS_LIMIT` (default 1500) caps the tuning sample to the most
  recent selection rows.
- `BACKEND_TUNING_REFRESH_DAYS` (default 7) reuses a fresh config instead of
  retuning on every run.
- `BACKEND_TUNING_MIN_DAYS` (default 28) refuses to tune on a history shorter
  than that; tuning on a few days of events collapses walk-forward folds into
  near-neighbours and measures noise.
- The sample is spread evenly across the whole selection window
  (`Trainer._spread_sample`), not just the newest rows, so folds span the whole
  period.

Grid: `models/backend_tuning.py:DEFAULT_GRIDS` (three configs per tunable
backend: `hist_gb`, `xgboost`, `catboost`; lightgbm is quarantined, see above); at most 4 configs are evaluated per
run (`BACKEND_TUNING_MAX_CONFIGS`). Ranking is OOF log-loss with Brier as the
tie-break, and the report always includes the stock-defaults baseline. A config
is saved to `data/backend_tuning.json` only when it beats the baseline by at
least 0.0005 log-loss; otherwise the run records the reason and keeps defaults.
`fit_backend` reads the file (mtime-cached, whitelisted keys only) so every
later fit uses the tuned params. Force stock defaults in code with
`fit_backend(..., params={})`.

The run metrics expose the outcome as `backend_tuning` (backend, baseline,
best, improvement, `saved`, `reason`) and the dashboard prints a one-line
summary. The tuning sample never includes holdout rows.
