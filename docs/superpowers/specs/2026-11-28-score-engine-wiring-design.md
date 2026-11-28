# Score-engine wiring into predictions — design

## Intent

BetDash v1.0 already builds and stores empirical, Markov and blended set-score
distributions per event, but `_market_probs` still prices line-based tennis
markets from de-vigged bookmaker odds plus the heuristic
`(p1_prob - 0.5) * 0.15`. The score engine therefore has no effect on the
published predictions. Wire the existing blend distribution into those
predictions so the stored research model actually drives the output.

## Goals

- Use the blended score distribution for markets resolvable from set-score
  atoms: `total_games` (alias `total_points`), `game_handicap` (alias `spread`),
  `set_handicap`, `set_game_handicap`.
- Keep `match_winner` on its current model/market blend path — it already uses
  the calibrated `p1_prob` and de-vigged market probability.
- Remove the arbitrary `0.15` edge heuristic from handicap pricing.
- Preserve current behaviour when no score distribution is available.

## Non-goals

- No retraining, no new model, and no change to `FEATURES_VERSION`.
- No new markets and no changes to bookmaker adapters or DB schema.
- No claimed ROI/CLV improvement: closing lines are still absent.

## Constraints

- Work in the existing `.worktrees/impl` worktree on branch `impl` (at `v1.0`).
- Python 3.12, existing pytest suite must stay fully green.
- TDD: write failing tests before implementation.
- Commit with contextual-commits action lines; do not amend the v1.0 release
  commit — this is post-release work.

## Approaches

1. **Wire the existing blend distribution (chosen).** Add a pure helper in
   `tennis/markets.py` that resolves requested outcomes from a distribution,
   drops `push`, and renormalizes. Feed the blend distribution from
   `build_score_distribution_rows` into `_market_probs` and blend each score
   probability with the de-vigged market probability using the already fitted
   `alpha`. Small, testable, no new data.
2. **Train a separate line-market model.** Would need labelled lines/history
   per market and a new feature pipeline; not justified for a research tool
   with no closing lines.
3. **Keep the heuristic.** Zero risk, but leaves the documented limitation
   intact and wastes the score engine.

## Design

- `market_probabilities_for_outcomes(distribution, market, line, outcomes)`:
  calls `market_probabilities`, keeps only keys present in `outcomes`,
  renormalizes their mass, and returns `{}` if there is no usable mass.
- `_market_probs(..., score_distribution=None)`: for line-based markets, when
  `score_distribution` yields usable probabilities, blend them with de-vigged
  market probabilities via `apply_blend(p_score, p_market, alpha)` and
  renormalize. If market probabilities are incomplete or absent, use the score
  probabilities alone. If the score distribution is unusable, keep the
  existing market-implied fallback (without the old heuristic edge for
  handicaps).
- `_generate_predictions`: capture the `blend` row from
  `_score_distribution_rows` and pass its distribution to `_market_probs`.
- Update `docs/RELEASE-1.0.md` to remove the "wiring is not part of this
  release" limitation and describe the new behaviour in a post-release note.

## What is left to the builder

Implement via `writing-plans`, then execute task-by-task with TDD and a fresh
whole-branch review before finishing.
