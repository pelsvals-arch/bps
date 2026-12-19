# Experiment ledger

## EXP-001 — Prequential Elo + regularised logistic regression

**Status:** isolated candidate code and synthetic tests implemented; remote CI pending; real-data benchmark not yet run.

**Hypothesis:** stable pre-match rating differences, surface-specific ratings with shrinkage, recent activity/form and rest context may provide a useful probabilistic baseline; an L2 logistic layer may learn corrections without the variance of a high-capacity model.

**Control models:** overall Elo, shrinkage surface Elo. Market baseline is scored only on exact OOF/holdout rows that have valid two-sided pre-match odds.

**Validation:** expanding chronological folds, final untouched chronological holdout, optional embargo, train-only preprocessing, same-UTC-day features computed before any outcomes from that day are applied, paired date-cluster bootstrap for log-loss differences.

**Synthetic smoke:** validates execution and temporal contracts only. It is not evidence that the candidate predicts real tennis better.

**Next:** export a read-only historical database snapshot; inspect identity mapping and coverage manifest; benchmark the candidate against the repository-root model and market on the same eligible observations; investigate differences by ATP/WTA/Challenger/ITF, surface and coverage.
