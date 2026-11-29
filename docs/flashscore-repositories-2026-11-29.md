# Flashscore repositories research (2026-11-29)

Reviewed four public Flashscore-related repositories to see what could improve Bet Dashboard without breaking its constraints: local-only, no paid keys, append-only snapshots, no bet execution, no public server.

## 1. omkarcloud/flashscore-scraper
- URL: https://github.com/omkarcloud/flashscore-scraper
- Type: self-hosted MIT Python scraper/service (bottle, curl_cffi, marshmallow-style data flow around Flashscore endpoints).
- Adopted: **idea only** - median consensus across bookmakers as a robust no-vig benchmark.
- Rejected: direct integration. It relies on fragile Flashscore internals such as `x-fsign`, adds service/runtime dependencies (curl_cffi, bottle, marshmallow), and introduces ToS/maintenance risk. Existing six bookmaker adapters already provide pre-match odds coverage.

## 2. minmaxerdev/flashscore-scraper-api
- URL: https://github.com/minmaxerdev/flashscore-scraper-api
- Type: Apify Actor/docs schema for Flashscore odds data.
- Adopted: **median no-vig consensus concept** as a benchmark robustness improvement.
- Rejected: paid Apify API dependency, external execution, and schema coupling. The project must remain usable without paid keys.

## 3. clearfetch/flashscore-tennis-scraper
- URL: https://github.com/clearfetch/flashscore-tennis-scraper
- Type: Apify Actor focused on tennis details/stats.
- Adopted: **nothing**.
- Rejected: paid Apify dependency and overlap with local capabilities. Needed tennis features (H2H/surface/rank/form/Elo context) already exist in `src/betdash/models/features.py`; it provides no pre-match bookmaker odds path that fits the current adapter contract.

## 4. structlabs-hq/flashscore-tennis-stats-api-n8n-mcp
- URL: https://github.com/structlabs-hq/flashscore-tennis-stats-api-n8n-mcp
- Type: n8n/MCP configuration wrapper around a paid Apify Actor.
- Adopted: **nothing**.
- Rejected: paid Apify dependency, external orchestration (n8n/MCP), and no direct fit for local append-only odds snapshots or the existing collector/repository architecture.

## Decision

Implement only the low-risk algorithmic improvement: use median aggregation for per-bookmaker de-vigged consensus probabilities in `src/betdash/markets/consensus.py`. Do not add Flashscore network adapters, Apify integrations, or new runtime dependencies.
