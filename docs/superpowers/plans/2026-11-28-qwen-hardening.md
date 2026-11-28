# Qwen Hardening Implementation Plan

> **For agentic workers:** use executing-plans or subagent-driven-development task-by-task.

**Goal:** close actionable Qwen correctness and honesty findings.

**Architecture:** shared score-side helper, adapter market gating, batched score-distribution persistence, honest dashboard/analytics labels, feature version bump.

**Tech Stack:** Python 3.12, pytest, SQLite, Streamlit.

**Spec:** `docs/superpowers/specs/2026-11-28-qwen-hardening-design.md`

## Global Constraints
- Worktree `.worktrees/impl`, branch `impl`.
- TDD: production changes require failing tests first.
- Full `pytest` suite stays green; unrelated dirty files untouched.

## Review Focus
- Comment reaches every score-side decision — Task 1.
- Draw/no-bet markets do not pollute `match_winner` — Task 2.
- Score distributions batch and obey retention — Task 3.
- Hit-rate label is honest — Task 4.
- Blend/stake use real probabilities — Task 5.
- Changed features force retraining — Task 6.

---

### Task 1: Score comment helper
- RED: trainer/engine/features use shared helper with result comment; empty/tied scores consistent.
- GREEN: add `tennis.winner_side_with_source_fallback(score, comment)` and use it.
- Full suite; commit `fix: use score comments across decision paths`.

### Task 2: Marathon draw markets
- RED: `MTCH_DC`/`MTCH_DNB` are not `match_winner`.
- GREEN: map/skip them as non-two-way markets.
- Full suite; commit `fix: exclude Marathon draw markets from match winner`.

### Task 3: Score distribution batching
- RED: `save_score_distributions(repo, rows)` and retention cap exist; trainer calls it once.
- GREEN: batch insert/upsert and prune oldest rows per event.
- Full suite; commit `perf: batch score distribution writes`.

### Task 4: Honest hit rate
- RED: dashboard label/caption explains paired-outcome hit rate.
- GREEN: replace bare `Hit rate` with paired-outcome wording.
- Full suite; commit `fix: clarify hit rate reporting`.

### Task 5: Blend and stake honesty
- RED: market pairs require real market probability; stake uses model probability when no prior.
- GREEN: gate synthetic pairs and stake source.
- Full suite; commit `fix: use honest blend and stake inputs`.

### Task 6: Feature version and verification
- RED: `FEATURES_VERSION` bumped.
- GREEN: bump version; full suite, health check, final review.
