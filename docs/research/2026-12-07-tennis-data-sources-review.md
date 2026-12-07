# Tennis data sources review (2026-12-07)

Scope: evaluate three links for BetDash usefulness under project constraints
(local-only, pre-match tennis, no paid APIs, no automated staking, no fragile
external runtime dependency; append-only SQLite is source of truth).

## Reviewed

1. https://live-tennis-api.com/?lang=ru
2. https://freewebapi.com/sports-apis/tennis-api/
3. https://api-sport.ru/tennis-api/

## Decision

**Do not integrate any of these as runtime/data dependencies.** No code, config,
or dependency changes required.

## Why

- **live-tennis-api.com**: commercial JSON API (API key + credits; 100 free then
  paid, "from $0.001/request"). Endpoints seen on landing/docs: `/api/v2/matches`
  (schedule/live score/sets/players/tournament/surface), `/api/v2/match/details`
  (court/broadcast/round/sets), `/api/v2/match/form` (last 5 player matches).
  Not compatible with "no paid APIs"; not bookmaker odds source.
- **freewebapi.com Tennis API page**: catalog page for RapidAPI
  `fluis.lacasse/api/tennisapi1` (free tier via RapidAPI, key/limits/ToS
  uncertainty; some endpoints marked deprecated). Claims schedules/rankings/H2H/
  point-by-point/stats and odds endpoints (`EventOdds`/`EventSchedulesOdds`),
  but it is an external wrapped source, not suitable for local runtime.
- **api-sport.ru/tennis-api**: commercial aggregator (account/tariffs, free
  limited + paid; REST/WebSocket). Claims tennis results/odds/rankings/set-game
  stats/live/archive. External paid/accounted service with unclear data
  provenance/licensing for our use; conflicts with local/no-paid-API constraints.

## Useful ideas to reuse (without these services)

Use only as a field checklist for local feature engineering/backlog:

- Match context: surface/court, tournament/round, schedule/start time.
- Player form: recent N matches (W/L, opponent, round, score).
- H2H: prior meetings (surface-aware where possible).
- Rankings/rating context (only from compatible/local sources).
- Set-level stats when available locally: aces, double faults, games/sets.

## Compatible BetDash sources / next steps

- Keep bookmaker odds on existing direct adapters (`JsonFamilyAdapter`,
  `MarathonAdapter`, `WinlineAdapter`) + append-only SQLite snapshots.
- Prefer existing/local-compatible data paths (Sackmann/ESPN scripts and
  `src/betdash/live/*`) for results/history features.
- Any new external inspection remains one-time local discovery only
  (see `docs/ops/bookmaker-api-discovery.md`), never paid runtime API.
