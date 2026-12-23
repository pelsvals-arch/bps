# ADR 0001: Exclude ambiguous duplicate event identifiers

- **Status:** Superseded by ADR 0002; the original all-duplicates quarantine remains the fallback for uncertain groups.
- **Date:** 2026-12-23

## Context

The read-only SQLite exporter can receive multiple `results` rows with the same `event_uid` from different providers. Choosing the first row makes the target depend on source sort order, not on a documented reconciliation policy. Conflicting winners can silently contaminate training labels.

## Decision

Exclude all rows for any `event_uid` appearing more than once in the export query and increment `duplicate_event_uid_ambiguous` for every excluded row. Do not infer provider precedence or collapse duplicates until source-specific trust and match-reconciliation rules are documented and tested.

## Consequences

- Positive: no arbitrary source wins by lexical ordering; all excluded observations remain visible in the manifest.
- Negative: conservative loss of coverage, including duplicates that may be identical and harmless.
- No production database is changed; export remains read-only.

## Validation

A synthetic regression test uses two providers with opposite winner labels and asserts that neither record is exported. Candidate CI must pass before this change is considered validated. This is a label-integrity safeguard, not evidence of improved forecast accuracy.

## Rollback

Revert the exporter guard and its regression test together. Do not alter source SQLite or generated datasets.
