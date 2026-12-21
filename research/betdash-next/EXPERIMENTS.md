# Experiment ledger

## EXP-001 — Prequential Elo + regularised logistic regression

**Status:** isolated candidate code and synthetic tests implemented; remote CI pending; real-data benchmark not yet run.

**Hypothesis:** stable pre-match rating differences, surface-specific ratings with shrinkage, recent activity/form and rest context may provide a useful probabilistic baseline; an L2 logistic layer may learn corrections without the variance of a high-capacity model.

**Control models:** overall Elo, shrinkage surface Elo. Market baseline is scored only on exact OOF/holdout rows that have valid two-sided pre-match odds.

**Validation:** expanding chronological folds, final untouched chronological holdout, optional embargo, train-only preprocessing, same-UTC-day features computed before any outcomes from that day are applied, paired date-cluster bootstrap for log-loss differences.

**Synthetic smoke:** validates execution and temporal contracts only. It is not evidence that the candidate predicts real tennis better.

**Next:** export a read-only historical database snapshot; inspect identity mapping and coverage manifest; benchmark the candidate against the repository-root model and market on the same eligible observations; investigate differences by ATP/WTA/Challenger/ITF, surface and coverage.


## Engineering checkpoint — 2026-12-19

- Candidate commit before syncing the branch with `main`: `0dbe473a352271ecd1eb921d2447c053eaae60e7`.
- Isolated GitHub Actions workflow: passed (Ruff, pytest, CLI help).
- Coverage includes same-day leakage, multiple same-day Elo updates, chronological OOF/final holdout separation, probability metrics, date-only market prohibition, and read-only SQLite export/name mapping/non-played result exclusion.
- This is software correctness evidence only. No real historical dataset has been evaluated and no predictive-performance improvement is claimed.
- The research branch was then fast-forward-integrated with the latest `main` via a merge commit; `main` itself was not modified. Re-run CI on the merge head before relying on the synchronized branch.


## EXP-002 — Train-only chronological Platt calibration

**Status:** implementation and synthetic regression test pass in isolated GitHub Actions; real-data calibration impact is unknown.

- The base logistic model is fitted on the earlier 80% of unique training dates.
- A Platt logistic calibrator is fitted only on raw probabilities from the later 20% training-date tail, when at least 30 calibration rows and both classes are present.
- If the chronological calibration tail is too small or single-class, the model uses its raw probability and records `identity_fallback`.
- Test/holdout labels are never used to fit the calibrator.
- Raw and calibrated probabilities, plus the calibration method, are preserved in prediction output.
- This design trades some base-model training volume for an honest calibration sample. It must be evaluated against the uncalibrated model on real rolling folds; it is not assumed to improve Brier/log loss.

## EXP-003 — Stateful prequential Elo temporal guard

**Status:** implementation and regression tests committed; isolated CI pending.

- A PrequentialElo instance now rejects a transform call whose first UTC day is not strictly later than the last processed UTC day.
- This prevents a caller from splitting one UTC day's matches across multiple calls and accidentally allowing the first chunk's outcomes to affect the second chunk's features.
- It also rejects out-of-order incremental input before mutating player state.
- Batch processing remains unchanged: all matches on a UTC day receive features from the same pre-day state, then their updates are applied together.
- This is a defensive API contract, not evidence of improved forecast quality.

