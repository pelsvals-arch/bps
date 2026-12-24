# BetDash Next — roadmap to real-time pre-match and in-play forecasting

Date: 2026-12-24
Scope: research-only implementation under `research/betdash-next/`. The repository root remains the control/baseline. No production DB writes, deployment, automated staking, or main-branch changes are in scope.

## 0. Current position

The isolated package already contains:
- strict canonical match CSV contract;
- read-only SQLite exporter with SHA-256 provenance, source-label diagnostics, duplicate-event exclusion, and outcome-independent player orientation;
- prequential overall Elo and shrinkage-based surface Elo;
- expanding chronological OOF folds and a final chronological holdout;
- L2 logistic regression with preprocessing fit inside training folds and a chronological train-only Platt calibration tail;
- probability metrics and paired date-cluster bootstrap;
- a Glicko-2 period-update primitive, not yet connected to the feature pipeline.

This is an offline historical experiment, not yet a current-match training or live-prediction system. The current exporter deliberately emits date-only timestamps, unknown surface, and no odds. The live package does not yet own a fixture collector, a persistent point-event stream, an in-play model, or a replay trainer. Existing root code has public SofaScore score-state retrieval, recent ESPN results, Tennis Explorer results, and bookmaker odds adapters, but BetDash Next is intentionally not coupled to them.

The previous export manifest showed that tour classification was unresolved for almost all rows (27,066 of 27,096 were OTHER). The newer exporter preserves raw source and league labels so a fresh export can diagnose this. A fresh immutable snapshot/export is required before real-data claims.

## 1. Target architecture

Keep two separate but connected prediction tasks:

1. **Pre-match probability**: P(player A wins match | information available before first serve).
2. **In-play probability**: P(player A wins match | pre-match information + score/events observed up to a specific live timestamp).

Do not train one model on a mixture of pre-match and live rows. They have different information sets, target-time semantics, calibration, and failure modes.

Suggested isolated package layout:

- `providers/`: fixtures, results, score-state, point timeline, player metadata, and odds adapters.
- `ingest/`: retries, rate limits, deduplication, event revisions, source health, and canonical identity.
- `storage/`: append-only provider event log and local research SQLite; never write to the production DB.
- `features/pre_match.py`: features frozen at a pre-match cutoff.
- `features/in_play.py`: score/server/point/stat state as of an event timestamp.
- `models/pre_match/`: Elo, surface Elo, Glicko-2, logistic and tree challengers.
- `models/in_play/`: exact score-state probability engine and, later, a learned correction model.
- `live/engine.py`: state reconstruction and prediction after each accepted event.
- `replay/`: deterministic historical event replay.
- `evaluation/`: chronological OOS metrics, calibration, latency, coverage, and segment reports.

Persist at least: provider, provider event ID, canonical match ID, player IDs, source event ID/revision, event time, observed-at time, ingestion time, raw-payload hash, match status, source coverage, and mapping confidence. Keep raw payloads and snapshots local and out of Git.

## 2. Milestones, dependencies, and acceptance gates

### M0 — Keep the research branch reproducible

- Keep `main` as control and all candidate code under this package.
- Verify the latest main/sandbox ancestry before every change; merge main into sandbox only after path-level conflict review and expected-SHA update.
- Make the isolated workflow required for candidate changes: Ruff, pytest, CLI smoke, type checks when added, and data-contract tests.
- Keep provider credentials in local environment files or the OS secret store; never in the repository.

Acceptance: clean isolated CI on the exact branch SHA; reproducible environment lock; no production-root imports from BetDash Next.

### M1 — Build a trustworthy historical training dataset

1. Create a separate immutable copy of the local production SQLite DB using SQLite's online backup mechanism (or a stopped-service filesystem copy). Never point experimental jobs at the live DB.
2. Record the database SHA-256, snapshot time, schema version, exporter commit, query/filter, row counts, date boundaries, source counts, duplicate/conflict exclusions, and CSV SHA-256 in a manifest.
3. Inspect the new source-label breakdown before changing classification rules. Do not infer ATP/WTA/Challenger/ITF from tournament names alone when the source labels conflict or are generic.
4. Extend the exporter only from verified schema fields: exact scheduled start time, surface, tournament ID, round, best-of, participant identities, and score/result. If a field is absent, preserve it as unknown and report missingness.
5. Join compatible historical match data (for example existing local Sackmann archives) only through audited canonical player and tournament mappings. Track source lineage per feature.
6. Keep match-level odds separately as timestamped snapshots. Attach a price only if both sides were observed before the true match start and the market/participant orientation is verified.

Acceptance:
- tour/surface/time coverage reported by source and season;
- no fabricated timestamp, tournament ID, or player mapping;
- player-1/player-2 target classes both present;
- ambiguous duplicate IDs and conflicting results quarantined;
- exact snapshot/CSV hashes in the manifest;
- an independently rerunnable export from the same snapshot yields identical data rows and equivalent manifest content (apart from generated-at time).

Stop gate: if exact start time, tour, or surface is unavailable, do not claim a surface-aware or odds-matched pre-match evaluation for those rows. Date-only data can support conservative daily rating batches, not point-in-time market matching.

### M2 — Current fixtures and completed-match ingestion

Build a BetDash Next collector independent of root worker internals.

- Fetch today's and future fixtures with stable source IDs, scheduled start, tournament/round, participants, format, surface, and status.
- Refresh completed results and post-match corrections separately from fixture polling.
- Use source adapters with explicit terms/availability notes, per-source rate limits, retry/backoff, last-success timestamp, freshness, and row-level provenance.
- Reconcile source IDs to canonical players/events through explicit alias tables and confidence rules. Never fuzzy-match a player into a live event without a reviewable threshold and conflict policy.
- Preserve reschedules, walkovers, retirements, abandoned matches, corrections, and provider revisions as events; do not silently overwrite them.
- Start with existing accessible public feeds for a non-guaranteed prototype, but label their coverage and legal/operational risk. The root SofaScore integration is score-state only; existing ESPN/Tennis Explorer code is for completed results, and the Tennis Explorer collector currently queries ATP/WTA only.
- Keep direct bookmaker adapters as the separate odds stream; bookmaker odds are not a substitute for a match-state feed.

Acceptance:
- a daily fixture list and result updates are persisted locally;
- stable IDs and canonical mappings survive provider corrections;
- health report exposes coverage, latency, stale feeds, duplicate rate, and unresolved identities;
- an unavailable/stale source cannot be represented as an empty-but-healthy feed.

### M3 — Real pre-match model and nightly update

First get a valid historical benchmark. Do not add high-capacity models before this baseline is trustworthy.

Candidate ladder:
1. global Elo;
2. shrinkage surface Elo;
3. Glicko-2 with a documented rating period and simultaneous pre-period opponent snapshots;
4. regularized logistic regression;
5. HistGradientBoosting and CatBoost/XGBoost only if the local dependency/runtime smoke and artifact round-trip pass;
6. bookmaker no-vig probability as a separate matched-coverage baseline, not as a required model feature.

Features may include only information known before match start: overall/surface rating and uncertainty, recent results, opponent strength, activity/rest, tournament/tour/format, and serve/return statistics from prior completed matches. Rank, surface, and stats require historical “as-of” versions; current rankings or post-match stats must never be backfilled into earlier rows.

Training cadence:
- update rating states after newly completed, identity-verified matches;
- refit the learned pre-match model on a scheduled cadence (initially nightly or weekly, selected by data volume and drift);
- publish immutable versioned artifacts and a feature-schema hash;
- keep the previous known-good model available for rollback.

Validation:
- expanding/rolling time folds and an untouched latest-period holdout;
- all candidates use the exact same eligible matches and information cutoff;
- preprocessing and calibration fit inside training dates only;
- report log loss, Brier, calibration intercept/slope, reliability/ECE, AUC, accuracy, n, coverage, fold dates and paired match/date-cluster bootstrap intervals;
- segments: ATP, WTA, Challenger, ITF, surface, favorite/underdog, and data completeness;
- CLV/settlement remain separate from probability-quality metrics.

Acceptance: real-data reproducibility and independent OOS evidence. No candidate replaces the control because it wins one fold or a synthetic benchmark.

### M4 — First live MVP: score-state probability without pretending to have point-by-point data

Build an exact tennis scoring/Markov engine that takes:
- pre-match player win probability and estimated serve/return point strength;
- best-of format and tournament-specific final-set/tiebreak rules;
- set score, current games, current points, server if reliably available, and match status.

The engine computes the conditional match-win probability from the current score. Validate every state transition: ordinary games, advantage/deuce, tiebreaks, set transitions, best-of-three/five, final-set exceptions, retirement/abandonment handling.

For the first no-new-provider MVP, use score-state updates from a source that is allowed and stable enough for personal use. Existing SofaScore retrieval can provide scores/current point fields, but its current adapter does not provide a durable point event timeline or guaranteed server/player-point event history. Therefore:
- display it as **score-state live estimate**;
- refresh at the source's permitted cadence;
- show source age and stale status;
- never label it “point-by-point model”;
- suppress or freeze probabilities when the score is stale, incomplete, or contradictory.

Acceptance: deterministic state replay tests, known-probability fixtures, correct tiebreak/format cases, and a complete prediction audit trail.

### M5 — Point-by-point feed and archive

A real point-by-point model needs a reliable event stream with at least: point ID, event timestamp, server, point winner, current game/set score, match status, and correction/revision handling. Player statistics are useful only when timestamped as-of each update.

Provider options and constraints:
- The current repository has a public SofaScore score endpoint, not a guaranteed point timeline. Verify access policy and permitted cadence before relying on it.
- Sportradar documents live summaries, live timelines, delta timelines, point events, and optional live probabilities. It requires authentication, and its coverage is tier-dependent: ATP/Challenger have stronger point-by-point coverage; WTA coverage varies by competition/round; the published ITF tier is limited to data through 2024. It is not a complete current ITF solution and should not be adopted without checking the actual competition coverage matrix and commercial terms.
- Jeff Sackmann's Match Charting Project is an open, user-submitted point/shot dataset of roughly 5,000 charted matches. It is useful for research/feature discovery but is not representative enough to be the sole source for broad ATP/WTA/Challenger/ITF in-play training.
- If the no-paid-API constraint remains, use score-state MVP first and collect permitted live observations over time; do not promise complete point-level coverage. Keep a provider-neutral interface so a licensed feed can be added later.

Storage rules:
- append every point event and provider correction; use provider event IDs for idempotent upsert while retaining revisions;
- preserve both event time and observed-at time;
- periodically reconcile the local state against the provider's full match timeline;
- never delete earlier events when a provider corrects a score;
- archive closed matches and re-pull later for corrections.

Acceptance: point event coverage/latency by tour, tournament, round and match; gap/revision metrics; no duplicate point counting; deterministic reconstruction of the score after replay.

### M6 — Train a separate in-play model from replayed historical states

Two-layer design:

1. **Mathematical baseline:** exact scoring-state probability, seeded by pre-match ratings and serve/return priors. Update serve/return estimates with in-match observations using shrinkage so a handful of points cannot overwhelm historical skill.
2. **Learned correction:** only after enough archived point-by-point matches exist, train a small regularized logistic/gradient-boosted model on point-time snapshots. Features include pre-match prior, score state, server, break/set/match point, tiebreak, serve/return observations up to the snapshot, and elapsed time. No future point or final-match statistic may enter the feature row.

Training/validation requirements:
- label is the eventual match winner, but features are reconstructed only from events observed at or before the prediction timestamp;
- split by whole match ID and chronological match start, never random point rows;
- keep every snapshot from one match in exactly one split;
- use match-clustered bootstrap and equalized/controlled per-match weighting so long matches do not dominate;
- fit calibration on an older chronological match subset only;
- measure log loss/Brier and calibration by score state, set/game phase, server, tour, surface, and coverage;
- report both snapshot-level metrics and match-level aggregated uncertainty;
- compare against the exact mathematical baseline and, where valid, a timestamp-matched live market probability.

Acceptance: a new model must outperform the exact scoring baseline on an untouched chronological match holdout with uncertainty intervals, while preserving calibration across important score states. If it does not, keep the mathematical baseline.

### M7 — Shadow live operation and user-facing forecast feed

- Run collectors and the prediction engine locally as separate services from the production BetDash worker.
- Start in shadow mode: write forecasts, but do not place bets or alter bankroll.
- Persist every prediction immutably with match ID, model version, feature hash, provider event watermark, event age, score snapshot, probability, and reason/status.
- Dashboard per match: pre-match probability, current live probability, score, last update, data source, feed age, model version, confidence/coverage warning, and probability change.
- Expose a no-prediction state for missing server, unresolved identity, stale score, unsupported tiebreak format, or contradictory feeds.
- Watch process health, reconnects, CPU/RAM, queue lag, database growth, and collector/API rate limits.

Operational defaults to test, not assume: schedule refresh every few minutes; live polling only at the source-permitted cadence; event-driven recalculation when a new point/score event arrives; slow down or stop after the match is closed. Do not poll every match independently when a permitted global live feed exists.

Acceptance: several weeks of shadow runs with stable feeds, no silent gaps, reproducible replay, and a prospective reliability report. Manual review precedes any candidate promotion.

## 3. Validation gates — what counts as “working”

Keep these statuses separate in every report:

- **Data-ready:** current fixtures and results are ingested with auditable identity and coverage.
- **Pre-match-ready:** real OOS probability report exists on a valid historical cohort.
- **Score-live-ready:** score-state probabilities update from a fresh live score feed and pass scoring-engine replay tests.
- **Point-live-ready:** point stream, server, event timestamps and corrections are captured with measured coverage.
- **In-play-trained:** separate in-play model has a real chronological match holdout result.
- **Shadow-stable:** prospective live predictions have been logged long enough to detect data/latency failures.

A green unit-test suite is not a model-performance result. A live dashboard is not proof of prediction accuracy. CLV, settlement, accuracy, log loss, Brier, calibration and feed reliability must be reported separately.

## 4. First execution order

1. Confirm the sandbox merge commit has green CI.
2. Generate a fresh immutable SQLite snapshot locally and export a new CSV/manifest with the current exporter.
3. Inspect the manifest's source/tour/identity counts before fitting any model. Resolve the largest coverage bottleneck first.
4. Extend the exporter from verified canonical event fields to recover exact scheduled time and surface where available.
5. Add fixture ingestion and a provider-health report.
6. Produce the first real pre-match OOF/holdout comparison on identical eligible matches.
7. Implement and replay-test score-state probability calculations.
8. Run score-live shadow mode.
9. Decide separately whether to purchase/authorize a point-by-point data feed; only then implement the provider-specific timeline adapter.
10. Accumulate point events, replay, train the separate in-play model, and validate it prospectively.

## 5. Local execution profile

CachyOS / Arch Linux, Ryzen 5 7500F, RX 6800 XT (gfx1030), 32 GB RAM is sufficient for local data ingestion, Elo/Glicko, logistic regression, HistGradientBoosting/CatBoost inference, score-state dynamic programming and a personal SQLite-backed service. These tasks are CPU/light-memory workloads; GPU/ROCm is not a prerequisite and should not be added until a measured training bottleneck justifies it. Only the provider feed itself necessarily uses the network; snapshots, features, training, artifacts and predictions can remain local.

Keep MatchVision AI separate. Do not add video/image inference to BetDash Next unless an ablation demonstrates measurable improvement to match-win probabilities and its data/licensing/compute costs are justified.

## 6. Current hard blockers

1. No fresh post-fix immutable database snapshot and manifest have been evaluated.
2. Existing SQLite export is date-only, unknown-surface and no-odds; it cannot support timestamped market matching or a complete live historical benchmark.
3. Tour classification and canonical identity coverage need diagnosis from the new raw-label provenance.
4. BetDash Next has no fixture/live provider pipeline of its own.
5. The current public live-score adapter is not a point-by-point archive and does not establish complete ATP/WTA/Challenger/ITF coverage.
6. A reliable point-by-point historical feed across the user's desired tours may require an authorized/licensed provider; no provider purchase is assumed by this roadmap.

No real-data improvement is claimed until these blockers are resolved and the stated OOS gates pass.
