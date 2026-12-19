# Validation protocol

A candidate may be proposed for integration only after the following checks have been completed and the evidence is reproducible.

## 1. Freeze the control

- Record the exact baseline commit and relevant configuration.
- Record dataset source, extraction time, row counts, date range and a stable fingerprint.
- Freeze the feature-generation and target definitions.
- Preserve a runnable baseline evaluation command and its output.
- Compare candidate and control on the exact same eligible matches and information cut-off.

## 2. Prevent leakage

- All features must be available at the prediction timestamp.
- Use chronological rolling/expanding folds; never random-split time-dependent match data.
- Keep a final untouched holdout. Do not use it to choose features, thresholds, models or calibration.
- Check duplicate events, repeated player appearances, tournament/time boundaries, target leakage and post-match/closing data accidentally included in pre-match features.
- Fit preprocessing, imputation, feature selection and calibration using training data only.
- Any joins must be point-in-time correct and tested with deliberately adversarial examples.

## 3. Compare against meaningful controls

At minimum, where data coverage permits, compare:
- a simple Elo/Glicko-style baseline (with surface-aware variant where justified);
- regularized logistic regression;
- the current BetDash baseline;
- a market-implied probability baseline on the exact same observations and at a clearly defined timestamp.

Report both the full model-eligible cohort and matched-coverage subsets. Never compare scores from different match sets as if they were directly comparable.

## 4. Metrics and uncertainty

Primary probability metrics:
- Log loss;
- Brier score;
- calibration intercept and slope;
- reliability table/plot and ECE (with binning details).

Secondary diagnostics:
- AUC and accuracy;
- segment performance by tour (ATP/WTA/Challenger/ITF), surface, tournament level, player-strength gap and data coverage;
- bootstrap confidence intervals clustered by event/match as appropriate.

Always report the sample count, date range, coverage, fold boundaries and positive-class definition. Treat small segments and multiple comparisons cautiously.

## 5. Betting/operational outcomes are separate gates

Evaluate CLV, settlement/no_result, odds timestamp/quality, execution availability, stake eligibility and drawdown separately from probability quality. Explain disagreements between probability metrics and betting outcomes; do not use CLV as a substitute for proper probability evaluation.

## 6. Reproducibility and software checks

Before a result can be called validated:
- unit and contract tests pass;
- temporal/leakage tests pass;
- integration tests cover data → features → prediction → calibration;
- deterministic rerun or documented tolerance is demonstrated;
- lint/type checks pass;
- supported CI checks pass;
- migration/rollback and operational resource costs are documented where applicable.

Record the exact command, environment, commit, duration and outcome. Clearly label checks that could not be run.

## 7. Integration decision

A candidate is eligible for user review only when:
1. the baseline is reproducible;
2. all correctness/leakage checks pass;
3. candidate performance improves on relevant out-of-sample folds without unacceptable degradation in calibration or key segments;
4. uncertainty is reported and the final holdout remains untouched until the design is locked;
5. the candidate can be run end-to-end on a separate copy of the user's data/environment;
6. a staged migration, rollback path and expected resource requirements are documented.

No automatic merge, production-data mutation or deployment. The user confirms integration after reviewing the working evidence.
