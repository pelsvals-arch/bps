# Evidence-first validation protocol

1. Freeze the root production commit, candidate commit, input dataset SHA-256, extraction query, date range, feature definitions and target orientation.
2. Build all features point-in-time. Every match on one UTC calendar day must use a shared pre-day state unless exact chronological start times and event availability are both trusted.
3. Use rolling/expanding chronological validation; keep the final holdout untouched during model/feature selection. Fit all preprocessing and calibration within training folds. In the final holdout, model parameters and calibration stay frozen; prequential Elo state may update from completed earlier UTC-day holdout batches only, matching a live sequential deployment. No same-day holdout outcome may affect another match on that day.
4. Compare Elo, surface Elo, regularised logistic regression, the root BetDash model and market probability only on identical eligible rows and timestamps. Report full cohort and matched-market cohort separately.
5. Primary metrics: log loss and Brier. Diagnostics: calibration intercept/slope, reliability/ECE, AUC and accuracy. Always report n, coverage, date range, fold boundaries and uncertainty.
6. Segment by ATP/WTA/Challenger/ITF, surface and material data-coverage bands; do not make strong claims from tiny samples or multiple uncorrected segment searches.
7. Evaluate CLV, settlement/no_result, odds timing and actual bet availability separately from probability quality.
8. Require passing contract, leakage, temporal, integration, lint and CI checks; record exact commands and outputs.
9. Only propose integration after reproducible real-data improvement on independent out-of-sample observations without unacceptable calibration/segment regression, plus a migration and rollback plan.
10. No production DB writes, destructive migrations, merge to main or deploy. User reviews and explicitly confirms any integration.

11. Preflight the requested date span before fitting. If the final holdout window starts on or before the first observed date, return status insufficient_dataset_span with the observed date range and requested split settings. Never silently shorten the holdout; choose a shorter window only through an explicit, documented experiment design before inspecting its results.
