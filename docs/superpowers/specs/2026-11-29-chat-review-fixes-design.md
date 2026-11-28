# Chat-review fixes design

**Goal:** close the confirmed P0/P1 defects found by Qwen and DeepSeek: a contaminated match-winner prior, dead `suggested_stake`, and misleading settled-prediction ROI/hit-rate.

## Why

External reviewers confirmed that `_generate_predictions` mixes all snapshot markets when computing the match-winner market prior, while alpha was trained on a clean match-winner prior. `_build_metrics` computes stakes from a key that is never written, so `suggested_stake` is always zero. Settled metrics count both sides of every match and duplicate rows from repeated runs, so flat ROI and hit rate are not a strategy result.

## Approaches

1. **Fix in place (chosen).** Isolate market/line groups in `consensus_prob`, filter winner snapshots in `_generate_predictions`, derive stakes from OOF rows, and deduplicate settled predictions to one latest row per event/market/outcome with an explicit “not a strategy” label. Smallest change with the highest honesty gain.
2. **Rebuild a separate pricing/validation pipeline.** Rejected: no labelled line-market history or closing lines to fit a defensible per-market alpha, and it would delay the confirmed P0/P1 fixes.
3. **Document-only warning.** Rejected: user asked to start work on the defects; a warning does not fix corrupted priors or dead stake metrics.

## Decisions

- Keep `consensus_prob(snapshots, outcome)` signature; group internally by `(market, line_key, outcome)` and de-vig only within one `(market, line)` group.
- Filter `snaps` to `match_winner` before calling `_market_p1_from_snapshots`.
- Compute `suggested_stake` from OOF rows joined by `offered_odds`/`market_coverage`, not from `processed_rows['p1_prob']`.
- Deduplicate settled rows by latest `prediction_id` per `(event_uid, market, outcome)`; expose `n_events`, `n_rows`, `coverage_settled`, `clv_sample_count`; keep ROI/hit rate explicitly descriptive, not a strategy.
- Leave P2 items deferred: per-line alpha validation, set index/period, walk-forward no-op, ±handicap key, Markov naming/first-server, repository DDL cache, retention, degenerate atoms.

## Constraints

- Python `>=3.12,<3.13`; full pytest suite must stay green.
- TDD with RED→GREEN for every task.
- No schema, adapter, `FEATURES_VERSION`, dependency or GitHub changes.
- Commit with contextual-commits action lines; do not amend earlier commits.

## Non-goals

- No new betting strategy or staking recommendation.
- No per-market alpha fitting without OOF validation data.
- No GitHub push/PR.
