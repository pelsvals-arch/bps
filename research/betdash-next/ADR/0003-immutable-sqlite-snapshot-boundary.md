# ADR 0003 — Immutable SQLite snapshot boundary for research exports

- Status: proposed
- Date: 2026-12-25
- Scope: `research/betdash-next/` only
- Control baseline: repository root remains unchanged

## Context and root cause

The current `export_sqlite.py` opens its input with SQLite `mode=ro`, enables
`PRAGMA query_only`, reads in a transaction, and hashes the main database file
before and after export. These controls prevent writes through that connection,
but they do not prove that the supplied path is a separate research snapshot.

A read-only connection can still read a live production database. In WAL mode,
committed state may also depend on the `-wal` sidecar; hashing only the main
`.sqlite` file is not a complete fingerprint of the logical database snapshot.
A file hash before and after the query is therefore not a sufficient snapshot
identity or immutability guarantee.

## Hypothesis

A dedicated snapshot stage based on SQLite's Online Backup API, followed by
integrity validation and a stable snapshot fingerprint, will make research
exports reproducible without opening production SQLite from the experiment
pipeline.

## Decision

Add an isolated snapshot operation under BetDash Next. Its intended sequence:

1. Accept an explicitly configured production source path only as input to the
   snapshot operation; never pass that path to model/export commands.
2. Create a new destination using SQLite's Online Backup API. Do not copy only
   the main database file while a WAL database may be active.
3. Close both connections, then open the destination read-only and run
   `PRAGMA integrity_check`; require exactly `ok`.
4. Record SHA-256 of the completed standalone snapshot, byte size, snapshot
   creation time, SQLite version, schema fingerprint, and source/exporter
   provenance in a manifest. Do not include credentials or raw database data.
5. Exporter/model CLI accepts only the snapshot artifact path. It must not
   silently create, repair, migrate, checkpoint, or mutate the source.
6. Re-exporting the same snapshot with the same exporter version and parameters
   must produce identical data rows and CSV SHA-256. Generated-at metadata may
   differ and must be excluded from deterministic manifest comparison.
7. Keep snapshot, CSV, predictions, and model artifacts outside Git; commit only
   code, tests, schemas, and aggregate experiment metadata.

## Alternatives considered

- Hash the main DB file before and after export: rejected because WAL state may
  be external to that file and the source may still be production.
- Open the source with `immutable=1`: rejected as a general solution because
  it can ignore WAL state and is not a substitute for creating a consistent
  snapshot.
- Stop the production service and copy DB plus sidecars: acceptable emergency
  fallback only when a clean shutdown and SQLite-consistent copy are verified;
  Online Backup API is preferred for normal operation.

## Risks and mitigations

- Snapshot may be large and require temporary disk space: check free space and
  fail before starting if the configured reserve cannot be met.
- Backup can fail while source is busy: bounded retry with backoff; never fall
  back to reading the source directly.
- A snapshot may be internally consistent but semantically stale: record the
  snapshot timestamp and source freshness diagnostics.
- WAL sidecars may remain beside the destination: close connections cleanly,
  verify standalone readability, and record/reject unexpected sidecars.
- Hashing a snapshot proves byte identity, not correctness of source labels or
  event identity; retain the existing provenance and data-contract checks.

## Experiment design

Use a disposable SQLite fixture in WAL mode with committed rows present in WAL.
Create a snapshot while the source connection remains open, then verify:

- snapshot integrity is `ok`;
- the snapshot contains all committed rows visible at the backup boundary;
- later source writes do not alter the snapshot;
- snapshot hash remains unchanged after export;
- exporter opens only the snapshot read-only;
- two exports from the same snapshot have identical CSV bytes;
- failed backup, insufficient space, corrupt snapshot, and missing source fail
  closed without producing a valid-looking manifest.

No production database is required for these tests.

## Acceptance criteria

- Unit/integration tests cover WAL-backed backup, read-only export, integrity
  failure, backup failure, and deterministic re-export.
- A CLI smoke test demonstrates the explicit two-stage workflow:
  snapshot -> export -> experiment.
- Manifest contains snapshot SHA-256, schema fingerprint, timestamp, exporter
  version/commit, parameters, row counts, exclusions, and CSV SHA-256.
- No experiment command accepts or opens the configured production DB path.
- Isolated CI passes on the exact candidate commit.
- No model-performance improvement is claimed from this infrastructure change.

## Migration and rollback

Migration is additive: existing CSV contracts and model code remain unchanged.
Until the new snapshot command passes CI, existing exports are historical
research artifacts only and must not be used to claim reproducible production
snapshot provenance.

Rollback consists of reverting the isolated snapshot/export changes under
`research/betdash-next/`; root BetDash and production SQLite are unaffected.
