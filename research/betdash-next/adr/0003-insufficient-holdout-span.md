# ADR 0003: Fail explicitly when the requested holdout exceeds dataset history

- **Status:** Accepted for the isolated research candidate.
- **Date:** 2026-12-23

## Context

The CLI default requests a 180-day final holdout. An available legacy export spans only 82 dates. With that input, the holdout window begins before the dataset and consumes every row, so there is no independent training history and no valid OOF or holdout prediction.

## Decision

When holdout_start <= first_observed_date, return an explicit insufficient_dataset_span split status, dataset start/end and unique date count, requested min-train/test/holdout/embargo settings, and a specific holdout status. Return no predictions. Surface these details in CLI output. Never automatically reduce the holdout duration.

## Consequences

The user must explicitly choose and record a shorter holdout window when the dataset supports it. This preserves the independence of the final holdout and prevents silent metric omissions.

## Validation and rollback

A synthetic regression test covers a 12-date dataset with a 30-day holdout. Roll back the walk-forward, CLI, test, protocol and experiment-ledger changes together. No model or production data changes.
