# Canonical match CSV contract

One row represents one completed match. IDs must be stable canonical participant identifiers, never display-name guesses.

## Required columns

| Column | Meaning |
|---|---|
| `match_id` | Stable, unique event/match ID |
| `match_start_at` | ISO-8601 timestamp with timezone, or YYYY-MM-DD when `time_precision=date` |
| `tour` | ATP, WTA, Challenger, or ITF |
| `surface` | hard, clay, grass, carpet, or unknown |
| `best_of` | 3 or 5 |
| `player_1_id`, `player_2_id` | Stable IDs; must differ. Exporter assigns slots by sorting IDs, never by match outcome |
| `winner_id` | Exactly one of the two participant IDs; independent of player slot ordering |

Optional `time_precision` is `exact` (default) or `date`. Date-only rows are represented internally at UTC midnight solely as a day key; they are not treated as exact match start times. All matches on a UTC date are one prediction batch, and that date's outcomes update player state only from the following UTC date. Date-only rows cannot include odds. Do not invent match start times.

Optional `tournament_id` may be included for audit/grouping only when the source provides a verified tournament identifier. Never copy `match_id` into `tournament_id`.

The SQLite exporter also retains optional provenance columns `source`, `result_league`, and `canonical_league`. These are source labels for auditing classification; they are not model features. The manifest includes raw league-label counts by source. Empty or unrecognized labels must remain visible and must not be guessed into a tour. Tour resolution checks both result and canonical labels; conflicting explicit tour labels remain OTHER for review. Tournament names can contribute to best-of inference only when the tour is independently resolved as ATP.

## Optional market columns

All three columns must be present in the header together, and each populated row must provide all three values:
- `odds_p1`: decimal odds for player 1, finite and greater than 1.
- `odds_p2`: decimal odds for player 2, finite and greater than 1.
- `odds_observed_at`: timezone-aware ISO-8601 timestamp strictly before exact match start.

Market probability for player 1 is the two-way de-vig probability:
`(1/odds_p1) / ((1/odds_p1) + (1/odds_p2))`.

## Export provenance

The read-only exporter accepts an immutable BetDash SQLite snapshot and exports unambiguous rows from all result sources by default. An optional `--source` substring filter can restrict the export; the manifest records the effective filter, candidate source counts and accepted/exported source counts. Duplicate `event_uid` rows are not emitted twice. In the current BetDash ingestion contract, `participant_a` is the winner and `participant_b` is the loser (confirmed in both tennis-data ingestion and ESPN result storage). The exporter maps these names to canonical IDs using Unicode-aware case/diacritic normalization, then sorts the two IDs to assign player slots independently of the winner; `winner_id` carries the target. It reads results and participant mappings in one read-only SQLite transaction, verifies that the source file hash did not change during export, and records:
- SHA-256 of the database snapshot and output CSV;
- export timestamp, row count, skipped-row reasons, tour counts and player-1/player-2 target counts;
- timestamp precision, inferred best-of limitations, missing surface and lack of market odds.

Never silently coerce ambiguous player names, missing results or unsupported outcomes into labels. Never commit production databases, raw data, credentials or private artifacts.
