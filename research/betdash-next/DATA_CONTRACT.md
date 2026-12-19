# Canonical match CSV contract

One row represents one completed match. IDs must be stable canonical participant identifiers, never display-name guesses.

## Required columns

| Column | Meaning |
|---|---|
| `match_id` | Stable, unique event/match ID |
| `match_start_at` | ISO-8601 timestamp with timezone/UTC offset |
| `tour` | ATP, WTA, Challenger, or ITF |
| `surface` | hard, clay, grass, carpet, or unknown |
| `best_of` | 3 or 5 |
| `player_1_id`, `player_2_id` | Stable IDs; must differ |
| `winner_id` | Exactly one of the two participant IDs |

Optional `tournament_id` may be included for audit/grouping.

## Optional market columns

All three columns must be present in the header together, and each populated row must provide all three values:
- `odds_p1`: decimal odds for player 1, finite and greater than 1.
- `odds_p2`: decimal odds for player 2, finite and greater than 1.
- `odds_observed_at`: timezone-aware ISO-8601 timestamp strictly before match start.

Market probability for player 1 is the two-way de-vig probability:
`(1/odds_p1) / ((1/odds_p1) + (1/odds_p2))`.

A date-only historical result is not an exact match start time. Do not invent a start time or treat a tournament start date as a match start. For datasets with only date precision, use a separately declared date-batched experiment with no same-day odds; do not populate market columns unless exact pre-match timing can be demonstrated.

## Export provenance

Keep the SQLite snapshot immutable/read-only. Record:
- SHA-256 of the database snapshot and output CSV;
- query/source filter, export timestamp, row count and date range;
- player-ID mapping method and exclusions (unresolved identities, incomplete outcomes, retirements/walkovers, low mapping confidence);
- timestamp precision and odds coverage;
- tour/surface counts.

Never silently coerce ambiguous player names, missing results or unsupported outcomes into labels. Never commit production databases, raw data, credentials or private artifacts.
