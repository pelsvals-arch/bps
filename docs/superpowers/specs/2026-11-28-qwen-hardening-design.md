# Qwen hardening design

**Status:** user said «делай все по улучшению проекта» after Qwen's full review.

## Intent

Close the actionable Qwen findings that affect correctness or honest reporting.

## Done

- Markov hold→point conversion (`d69a2f2`).

## Decisions

- Result comment must reach score parsing in trainer, engine and features through one helper.
- Marathon `MTCH_DC`/`MTCH_DNB` must not become two-way `match_winner`.
- Score-distribution saves must be batched and retention-limited.
- Dashboard label must describe hit rate honestly for paired outcomes.
- Blend pairs and suggested stake must use model probability unless a real market prior exists.
- `FEATURES_VERSION` must be bumped so changed features force retraining.

## Constraints

- Worktree `.worktrees/impl`, branch `impl`, TDD, full pytest green, unrelated dirty files untouched.
- Cosmetic/dead-feature P3 items are deferred.
