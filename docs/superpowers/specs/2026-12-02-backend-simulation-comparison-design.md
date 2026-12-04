# Backend Simulation Comparison Design

## Goal

Compare ML backends by full match simulation quality, not only match-winner Brier/log loss. Each backend must produce outcome variations for **winner, exact score, total, and handicap** markets.

## Approved decisions

- User chose option 1: condition a base score distribution on each backend's `p1_prob`.
- For **Bo3** use `exact_dp` and `markov` score engines; `empirical` and `blend` remain available as base templates where data exists.
- For **Bo5** use `markov`, `empirical`, and `blend`; skip `exact_dp` because Bo5 exact atom space is large.
- Evaluation runs on walk-forward OOF rows ("many tests"), not only a single holdout.

## Architecture

1. **OOF backend probabilities.** Reuse walk-forward backend comparison. For each backend, collect OOF `(p1_prob, actual, row)` including event context needed for score evaluation.
2. **Base score template.** Build or obtain a base score distribution for the event/match context. Default template comes from existing score pipeline (`empirical`, `markov`, `blend`); Bo3 may also use `exact_dp`.
3. **Backend-conditioned simulation.** For each backend probability, condition the base distribution with `condition_distribution_on_win_prob(distribution, p1_prob)`. This preserves score-shape information while making winner mass backend-specific.
4. **Market projection.** Use `tennis/markets.py` to derive probabilities for `match_winner`, `total_games`, `total_sets`, `game_handicap`, `set_handicap`, `set_game_handicap`, and exact-score log loss.
5. **Reporting.** Extend `backend_comparison` / model metrics with per-backend, per-score-engine simulation metrics: sample count/denominator, result Brier/log loss, score log loss, market metric summaries. No edge claim when denominator is below guard.

## Non-goals

- Changing the classifier contract to natively predict scorelines.
- Reparameterizing serve/return physics from classifier win probability (rejected: extra assumption).
- Making exact DP the default Bo5 storage provider.

## Testing

- Unit tests for conditioning + market projection per backend probability.
- Tests that backend comparison includes simulation metrics and denominators.
- Regression tests for existing markov/dp/market behavior.
