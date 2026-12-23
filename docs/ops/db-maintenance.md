# SQLite maintenance and remediation

Runbook for keeping `data/betdash.sqlite` healthy. Everything below is safe to
dry-run first; destructive steps require an explicit flag.

Make shortcuts: `make db-audit`, `make db-backup` (keeps 7), `make repair-db-dry`.

## 1. Read-only health audit

```bash
uv run python -m betdash.app.cli db-audit --source data/betdash.sqlite
```

Reports:

- `integrity_check`, `foreign_key_violations`, `journal_mode`
- row counts for the main tables
- `timestamp_drift` — timestamp columns not ending in `+00:00`
- `orphans` — broken references and inconsistent settled rows
- `redundant_indexes`
- `hotspots` — largest tables/indexes by bytes (`dbstat`)

`db-audit` never mutates the DB.

## 2. Consistent backup

```bash
uv run python -m betdash.app.cli backup
uv run python -m betdash.app.cli backup --keep 5   # prune older timestamped backups
# or
sqlite3 data/betdash.sqlite ".backup 'data/backups/betdash.$(date +%Y%m%d-%H%M%S).sqlite'"
```

The SQLite backup API handles WAL correctly. `--keep N` retains the newest `N`
timestamped backups (default: keep all). Keep the backup until the audit is
clean and the worker has run at least one poll + trainer step.

## 3. In-place repair (dry-run first)

```bash
# report only
uv run python -m betdash.app.cli repair-db --source data/betdash.sqlite

# apply
uv run python -m betdash.app.cli repair-db --apply --source data/betdash.sqlite
```

Steps and flags:

- `normalize_timestamps` — rewrites mixed `Z` / space-separated / offset
  timestamps to UTC `+00:00` (idempotent).
- `cleanup_orphans` — deletes orphan `prediction_outcomes`,
  `prediction_result_links`, `score_distributions`, `event_observations`,
  clears/backfills `settled_at`, nulls missing `model_run_id`, clears
  `settled_missing_outcome`. Risky classes (`odds_snapshots.missing_event_ref`,
  `events.missing_canonical`) are reported only.
- `--keep-snapshots-days` (default 60) and `--keep-artifacts-days` (default 90)
  control pruning.

Stop `betdash-worker.service`/`betdash.service` for large applies to avoid lock
contention; short applies are safe with WAL + `busy_timeout`.

## 4. Snapshot compaction and retention

```bash
uv run python -m betdash.app.cli compact-snapshots --source data/betdash.sqlite            # dry-run
uv run python -m betdash.app.cli compact-snapshots --apply --source data/betdash.sqlite   # apply
uv run python -m betdash.app.cli prune-artifacts --keep-days 90 --dry-run --source data/betdash.sqlite
uv run python -m betdash.app.cli prune-artifacts --keep-days 90 --apply --source data/betdash.sqlite
```

- `compact-snapshots` drops repeated unchanged prices and redundant snapshot
  indexes. It only drops the explicit unique index when the table still has a
  table-level `UNIQUE` autoindex.
- `prune-artifacts` bounds `prediction_outcomes`, `score_distributions`,
  `pipeline_runs`, `event_observations`. Settled outcomes power calibration/CLV,
  so the worker uses `PREDICTION_ARTIFACT_KEEP_DAYS` (90), not
  `PREDICTION_KEEP_DAYS` (21).
- `--vacuum` requires an idle DB (stop writers).

## 4b. Canonical event dedup (dry-run first)

```bash
uv run python scripts/dedup_canonical_events.py --db data/betdash.sqlite
uv run python scripts/dedup_canonical_events.py --db data/betdash.sqlite \
  --apply --confirm APPLY --backup data/backups/betdash.pre-dedup.sqlite
```

The worker also runs this during its daily maintenance when
`DEDUP_AUTO_APPLY=true` (default); set it to `false` to keep dedup a manual,
reviewed step. Merges canonical events that share participants and start hour: dependents
(`odds_snapshots`, `predictions`, `prediction_outcomes`, `results`,
`prediction_result_links`, `closing_lines`, `closing_lines_book`,
`event_source_map`, `event_observations`, `events`, `bets`,
`score_distributions`, `feature_values`, aliases) are remapped to the winner.
PK/UNIQUE collisions (duplicate `events`, results, score distributions, feature
values, observations, result links) keep the winner row and drop only the
duplicate loser row. Groups with conflicting result scores are reported and
skipped. Re-run the dry-run afterwards; it should report `mergeable_groups 0`.

## 5. FK-enforced rebuild (optional, offline)

Builds a fresh snapshot from a source DB without modifying the source:

```bash
uv run python -m betdash.app.cli rebuild-db /tmp/betdash-rebuilt.sqlite \
  --source data/backups/betdash.pre-repair.YYYYMMDD-HHMMSS.sqlite --overwrite
uv run python -m betdash.app.cli db-audit --source /tmp/betdash-rebuilt.sqlite
```

`rebuild-db` uses `src/betdash/db/schema_rebuild.sql` (conservative FKs:
`predictions.model_run_id -> model_runs`, `prediction_outcomes.prediction_id ->
predictions`, `score_distributions.model_run_id -> model_runs`). It normalizes
timestamps, copies unknown tables/indexes best-effort, sanitizes broken refs and
reports `sanitized`, `foreign_key_violations`, `integrity_check` and
`orphan_summary`.

Swapping the rebuilt file into production changes the write-path (FK
enforcement). As of 2026-12-21 production runs this FK-enforced schema; the core
write paths are covered by `tests/db/test_schema_rebuild_fk.py` (prediction
insert, score distribution, cascade delete, `_write_model_run` upsert). Keep the
pre-swap backup until the worker has completed a poll + trainer step without
FK errors.

## 6. Verification checklist

```bash
uv run python -m betdash.app.cli db-audit --source data/betdash.sqlite
uv run python -m betdash.app.cli check
```

Expected after repair: `integrity_check=ok`, `foreign_key_violations=0`,
`timestamp_drift={}`, all `orphans` zero, `redundant_indexes={}`. The worker log
(`data/logs/betdash-worker.log`) should show successful `Collector.poll_once` and
`Trainer.step` runs without DB errors.
