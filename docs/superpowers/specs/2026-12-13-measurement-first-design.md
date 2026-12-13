# Measurement-First Quality Program (Track A) — Design

**Date:** 2026-12-13
**Status:** approved direction (`A > B > C`), track A being implemented
**Related:** `docs/superpowers/specs/2026-12-07-forecast-quality-plan.md`, `HANDOFF.md`

## Why

The dashboard already stores predictions, odds snapshots and a 163k-match
Sackmann corpus, but its headline numbers cannot currently be trusted:

- OOF log loss (0.81) is much worse than the time holdout (0.64). The first
  walk-forward fold trains on a single row, so early folds measure noise.
- The configured 60-day holdout is empty: the 2,000-row training window spans
  only ~14 days. Every maintenance run silently falls back to a 20 % slice and
  reports the fallback under a name that hides the real split.
- The market benchmark used as a model feature (`market_p1_consensus`) is
  built from the best price of each side, not from a de-vigged consensus. Best
  price is the *lowest* implied probability, so the feature and the market
  baseline are biased.
- Only 420 of 12,654 predictions have outcomes. 16,018 settlement attempts are
  skipped, and the skip reasons are not recorded. Handicap markets are not
  measured at all, while CHANGELOG claims game-handicap support.
- CLV is negative on both measured markets and is not treated as the primary
  KPI.

Track A makes every later claim measurable before any model work starts.

## Goals

1. Honest walk-forward evaluation: warm-up period, embargo, no near-empty
   training folds, and fold metadata that shows what was actually measured.
2. Holdout that describes itself: mode, span, start timestamp, effective days.
3. Market benchmark built from per-book de-vigged probabilities (median
   consensus), for both the model feature and the market baseline.
4. Settlement funnel that records skip reasons per market, so missing outcome
   coverage can be fixed deliberately.
5. Quality report exposes per-market coverage, Brier/log loss, calibration and
   CLV in one place; CLV is the headline edge KPI.
6. Tests pin all of the above, coverage gate stays at 100 %.

## Non-goals (track A)

- New model families, point-level simulation, serve/return features — that is
  track B.
- DB compaction, scheduler changes, pushing commits — that is track C.
- Changing the prediction schema or deleting existing data.

## Decisions

- **OOF warm-up = 500 training rows.** `walk_forward_windows` gains an explicit
  `min_train_rows` argument; `Trainer` passes `MIN_OOF_TRAIN_ROWS = 500`.
  Folds below the threshold are skipped, not trained on one row.
- **Holdout is labeled by construction.** When the row span is shorter than
  `holdout_days`, the 80/20 time-ordered slice is used and labeled
  `fraction_20pct_time_ordered`; metrics add `holdout_days_effective`,
  `holdout_span_days`, `holdout_start_at`. No random split.
- **Consensus feature is median of per-book de-vig.** `features.build_features`
  constructs `Snapshot`s for `match_winner` and calls
  `markets.consensus.consensus_prob`; when coverage is zero it falls back to
  the previous normalized best-price estimate so old rows keep a feature.
  `FEATURES_VERSION` becomes `baseline-v3`.
- **Settlement report is additive.** `backfill_prediction_outcomes` keeps
  `{settled, skipped}` and adds `skipped_by_reason` plus per-market totals.
  HTTP/CLI consumers of the old keys are unaffected.
- **CLV stays an observation, not a filter.** Negative CLV is reported
  honestly; it is not fixed by dropping rows.

## Architecture

- `src/betdash/models/trainer_helpers.py` — generic window generation.
- `src/betdash/models/trainer.py` — warm-up constant, holdout diagnostics,
  metrics serialization.
- `src/betdash/models/features.py` — consensus feature.
- `src/betdash/analytics/prediction_outcomes.py` — funnel reasons.
- `src/betdash/analytics/forecast_quality.py` — report surface.
- `tests/models/*`, `tests/analytics/*` — pinned behavior.

## Success criteria

- OOF and holdout are comparable after warm-up (remaining gap explained by
  regime, not by one-row folds).
- Every settled prediction has a named path; every skip has a reason.
- Market baseline uses the same de-vigged consensus the dashboard shows.
- `report` shows per-market n / Brier / log loss / ECE / CLV coverage.
- `ruff check`, full pytest, 100 % coverage pass.
