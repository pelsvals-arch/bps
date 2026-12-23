# ADR 0002: Reconcile only semantically identical duplicate match rows

- **Status:** Accepted for the isolated research exporter.
- **Date:** 2026-12-23
- **Supersedes:** ADR 0001 for groups that satisfy the strict reconciliation predicate.

## Context

The original exporter quarantined every repeated event identifier. This prevented a source-order-dependent target but also discarded identical copies from independent providers. Choosing the first provider or reconciling by winner alone is unsafe: records may differ in participant identity, event day, tour, best-of, or score.

## Decision

For every row in a duplicate group, independently validate participant identity, winner/loser mapping, date, and non-played markers. Reconcile only when every row is valid and all rows share the same:
- UTC calendar day;
- recognized tour (not OTHER);
- best-of value;
- canonical unordered participant pair;
- winner ID;
- non-empty score fingerprint after whitespace normalization.

Emit one match. Preserve the sorted contributing providers in the sources field, use source=multiple for multi-provider groups, and record the contributing source count. Merge raw league labels as audit-only provenance.

If any row is invalid, the tour is unresolved, a score is empty, or any signature differs, quarantine the entire group. No provider ranking or source-order precedence is permitted.

## Expected effect

Recover some exact cross-provider duplicates without double-counting matches or arbitrarily choosing a target. The actual coverage increase must be measured from a fresh immutable snapshot; it is not assumed.

## Risks and limitations

A repeated event identifier could theoretically be reused for two distinct matches having the same day, tour, players, winner, and score. A verified tournament/event key would reduce this residual risk. Score normalization is intentionally conservative: formatting differences not removed by whitespace normalization cause quarantine rather than speculative merging.

## Validation and rollback

Synthetic tests must cover identical copies, conflicting winners, same winner with different scores, and a valid row paired with an invalid identity. The exporter remains read-only and must preserve the database fingerprint invariant.

Rollback by reverting ADR 0002, EXP-008, the exporter change, and its tests together. No source data is altered.
