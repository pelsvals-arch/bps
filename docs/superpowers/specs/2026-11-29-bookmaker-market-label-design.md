# Bookmaker Market Label Design

## Intent

Пользователь видит в Opportunity feed внутренние коды рынков (`match_winner`, `total_games`) и плейсхолдеры игроков. Нужно показывать конкретное предложение букмекера, которое оценивает модель: рынок, линию и исход.

## Findings

- Плейсхолдеры `Player 1A` originate only from the temporary seeded smoke DB; real `participant_ids` contain `name:` values and `_event_label` already normalizes them.
- Real DB stores `total_games` lines scaled by 100: `1250..11750`; no decimal `20..30` values. `2250` means `22.5`.
- `json_family._map_factor` passes factor params through unchanged; no normalization exists.
- Dashboard renders raw `market`, `line`, `pick_outcome` codes and uses them in chart labels.

## Approaches

1. Normalize hundredth-scaled `total_games` lines in `json_family._map_factor` and add a human-readable `offer` label to opportunity rows. Chosen: fixes both pricing and presentation at their sources.
2. Change only dashboard labels. Rejected: model would keep pricing `2250` as a broken line.
3. Store separate raw/normalized lines in schema. Rejected: schema change, adapters already have one canonical line field.

## Decisions

- In `_map_factor`, when canonical market is `total_games` and parsed line is `>= 100`, divide by `100`. Decimal source values remain unchanged.
- Add `offer` to opportunity feed rows, e.g. `Победа Игрок 1`, `Тотал игр больше 22.5`, `Фора Игрок 1 -2.5`.
- Keep existing raw `market`/`line` fields for machine use; use `offer` in the table and chart label.
- Unknown markets fall back to `market + line + outcome`, never to a blank label.

## Constraints

- Python `>=3.12,<3.13`.
- Full pytest suite green.
- No schema, adapter-interface, FEATURES_VERSION, dependency, or GitHub changes.
- TDD: every behavior gets a failing test first.
- Contextual commits.

## Non-goals

- No new strategy or staking.
- No changes to market coverage, alpha, push handling, or settlement rules.
- No rewriting historic snapshots.
