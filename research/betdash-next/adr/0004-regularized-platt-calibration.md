# ADR 0004: Regularize time-tail Platt calibration

- **Status:** Accepted as a research candidate only.
- **Date:** 2026-12-23

## Context

The walk-forward pipeline fits Platt calibration on the latest 20% of each training fold. Its prior \`C=1e6\` is effectively unregularized. On the legacy diagnostic sample this produced an unstable first-fold calibration and poor aggregate OOF Log Loss.

## Decision

Set the Platt estimator to \`C=1.0\` through the named constant \`PLATT_REGULARIZATION_C\`. Keep the chronological calibration-tail split and its minimum row/class checks unchanged for this experiment. Do not tune on the previously inspected final holdout.

## Evidence and limitations

On 22,840 OOF predictions across 60 dates, the exploratory replay gave:
- raw logistic Log Loss 0.68444;
- Platt C=1e6 Log Loss 0.74451;
- Platt C=1.0 Log Loss 0.67911;
- Elo Log Loss 0.68251.

Paired date-bootstrap difference C=1.0 versus Elo was -0.00339 with 95% interval [-0.00757, +0.00071], which includes zero. The sample is date-only, overwhelmingly tour OTHER, has unknown surface, no market odds and name-based identities. Numeric results were reproduced outside the committed CLI runner. They are not sufficient to claim a model improvement.

## Validation

A synthetic unit test intercepts estimator construction and verifies the time-tail calibrator uses C=1.0. Isolated CI must pass. A fresh schema-1.2 snapshot and a new, untouched future holdout are required before promotion.

## Rollback

Restore the previous calibrator C setting and remove the regression test, EXP-010 entry and this ADR together. No production code or database is changed.
