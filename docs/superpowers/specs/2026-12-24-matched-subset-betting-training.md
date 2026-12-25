# Matched-subset pre-match betting-training gate

## Intent

Turn the existing forecast diagnostics into a disciplined, temporal pre-match betting-training gate for `match_winner` predictions. The gate must answer whether the selected model has demonstrable edge on a **matched settled subset** against a sane market baseline, not whether it merely has good historical calibration.

## Scope

- Pre-match tennis match-winner only.
- Read-only local SQLite plus existing backfill/linking pipeline.
- No real bets, staking execution, paid APIs, or external data sources.
- NO_GO remains the default. GO_CANDIDATE is a research gate, not a financial recommendation.

## Matched-subset definition

A row enters the betting-training subset only when all of the following hold:

1. `market == match_winner`.
2. Exactly one resolved `p1/p2` outcome pair exists for the event and settlement date.
3. Prediction has a valid `model_prob` in `(0,1)` and valid finite `odds_decimal` for both sides.
4. Both sides resolve against the same prediction/result link with positive confidence.
5. The market pair has `market_coverage >= 2` and passes `is_sane_book` for the two odds.
6. The prediction observed before event start and before or at the closing timestamp.
7. The result is unambiguous and settled.

Rows failing these checks are excluded with a named reason. The report must expose counts for excluded and included rows.

## Temporal methodology

- Temporal `train/holdout` split only; never random split.
- Holdout is chronological and no later than 60 days by default.
- Match-clustered bootstrap: resample complete `event_uid` clusters; never resample p1/p2 rows independently.
- 4-hour embargo around match clusters in OOF generation where applicable.
- Minimum holdout is 500 settled matched outcomes or 1000 matched side-pairs, whichever product contract chooses. Because market pair rows include p1/p2, the initial implementation uses 500 distinct matches and 1000 side-pairs as separate floors.
- Minimum cluster count 100 matches.

## Gate criteria

GO_CANDIDATE only if all criteria pass:

1. Distinct matched matches >= 500.
2. Side-pairs >= 1000.
3. Market baseline coverage >= 2 books and market baseline is sane.
4. Model log-loss is lower than market log-loss on the matched holdout.
5. 95% match-clustered bootstrap interval for `market_log_loss - model_log_loss` has lower bound > 0.
6. Settled CLV average > 0 with at least 30 matched-winner observations.
7. No data-quality rejection: no ambiguous result link, no future leakage, no market-prior leakage.

Otherwise `NO_GO` with machine-readable reasons.

## Interfaces

Add a pure report function:

```python
def matched_subset_report(repo: Any, *, holdout_days: int = 60) -> dict[str, Any]: ...
```

It consumes existing repository predictions/results/links/snapshots and returns:

- `sample_type`: `matched_pre_match_holdout_not_oof`
- `matched_matches`
- `matched_pairs`
- `excluded_by_reason`
- `model`, `market`, `closing`
- `bootstrap_unit`, `bootstrap_samples`, `cluster_count`
- `gate`, `gate_reasons`

## Current evidence (2026-12-25)

Real 60-day report from the current local SQLite after fixing result-name resolution and
running `link_prediction_results` (links 588 → 945):

- `gate`: `NO_GO`
- matched matches: 219
- matched pairs: 438
- excluded: 4613 `no_result_link`, 274 low coverage, 167 not pre-match, 152 invalid odds/probability, 12 no result, 7 ambiguous links
- model log-loss: 0.706094
- market log-loss: 0.527867
- bootstrap delta log-loss (market − model): mean −0.178689, CI [−0.253349, −0.104642]
- settled CLV: n=432, avg=-0.019136

Linking is near saturation: ~4858 remaining unlinked events have no surname overlap with
results within ±1 day, so more result coverage (not looser name matching) is needed to grow
the matched subset. On the matched holdout, blending `model_prob` toward `market_prob`
monotonically lowers log-loss and pure market is best, i.e. the current model adds no
incremental edge. The gate does not pass and must not trigger deployment or staking.

## Non-goals

- No Kelly stake execution.
- No real-money placement.
- No automatic model deployment.
- No paid APIs or web product.
- No claim from historical points if temporal/quality gates fail.

## Existing contracts preserved

- NO_GO edge gate remains explicit.
- Existing market sanity and match-clustered bootstrap contracts remain.
- Artifact format and public API remain unchanged.
- Legacy historical report remains available but is never a GO source without matched-subset evidence.
