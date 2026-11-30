# Advanced model backends design

Status: approved by user choice of approach 3 and explicit authorization to install helpful optional packages and run tests.

## Intent

The current trainer already compares logreg, sklearn HistGradientBoosting and optional CatBoost/XGBoost by chronological OOF log-loss. Research showed CatBoost is usually strongest on small categorical tabular data, XGBoost gives the most control, LightGBM is fastest but needs conservative settings on small data, and heavy tabular transformers/AutoGluon are not practical or licence-safe as runtime defaults for this local, personal, non-commercial project.

The goal of this phase is to make the useful boosters available without making the project depend on them, and to produce evidence from the real database about which backend actually helps. No betting execution, account automation or public server is introduced.

## Goals

1. Install CatBoost, XGBoost and LightGBM as optional local packages; keep logreg and HistGradientBoosting as mandatory no-dependency baselines.
2. Add LightGBM to the backend registry with conservative small-data parameters.
3. Make automatic backend selection require a minimum OOF sample count and rank by log-loss with Brier as tie-break.
4. Add a read-only CLI benchmark that prints backend comparison (n, Brier, log-loss) from settled predictions in the project DB.
5. Run the full test suite and the benchmark against the real database, then record the observed result.

## Non-goals

- TabPFN, AutoGluon, PyTorch/JAX tabular transformers, TabNet and RealMLP as runtime backends. They are heavy, need GPU/hosted inference for large histories, or have non-commercial model weights.
- True incremental/warm-start training; the verified TabNet implementation does not provide a reliable public API for it.
- New mandatory runtime dependencies or changes to append-only snapshot storage.
- Categorical-feature redesign in this phase; `surface_name` exists in features but is currently numeric-coded to zero. This is deferred until the benchmark shows a booster is worth the extra plumbing.
- Bet placement or live-trading behaviour.

## Constraints

- Python >=3.12,<3.15; local-only personal research tool.
- SQLite remains the source of truth; benchmark reads only.
- Optional extras only: `catboost>=1.2`, `xgboost>=2.0`, `lightgbm>=4.0`.
- No new mandatory dependency; the app must run when none of the optional boosters are installed.
- All tests follow RED→GREEN and use `pytest -o addopts="" -q -p no:cacheprovider` locally because pytest-cov is not installed in this environment.
- Selection uses OOF probabilities only, never blended `model_prob`.

## Decisions

- LightGBM parameters: `n_estimators=50`, `num_leaves=7`, `min_child_samples=20`, `learning_rate=0.05`, `verbose=-1`, `n_jobs=1`. Conservative settings avoid leaf-wise overfitting on small tennis folds.
- Minimum OOF sample threshold for auto selection: 30. Below it, prefer the built-in `hist_gb`/`logreg` baselines even if an optional booster has a lower noisy loss.
- Ranking key: finite `log_loss`, then `brier`, then larger `n`; this matches the project's calibration-first orientation.
- Benchmark command name: `benchmark-backends`; it reads settled prediction history through the existing repository, calls `compare_backends`, and prints a table.
- Research-only challengers stay outside the runtime registry; if later evidence justifies them, they belong in a separate offline benchmark script, not in `available_backends()`.

## Approaches considered

1. Product minimum only: add LightGBM, minimum samples, OOF ranking and benchmark. Chosen: directly answers which installed backend is useful with the least new surface area.
2. Research sandbox first: add RealMLP/TabPFN/TabNet/AutoGluon comparison. Rejected for now: heavy, licence-sensitive and not aligned with current data volume.
3. Full categorical redesign before evidence. Rejected: larger change with no proof that a booster beats the calibrated baseline yet.
