# Stronger Model (Track B) — Design

**Date:** 2026-12-14
**Status:** approved in principle by the standing instruction «A>B>C делай все поочереди»;
implementation follows the plan in `docs/superpowers/plans/2026-12-14-stronger-model.md`.

## Intent

Track A made measurement honest. Track B turns that measurement into better decisions:
which backend ships, how probabilities are calibrated per market, and where the model
still loses. The goal is not more model families; it is removing choices that are made
on noise.

Current evidence:

- Maintenance comparison on 2026-12-13 showed `hist_gb` OOF log-loss 0.7454 versus
  `logreg` 1.6977 on n=189, yet `BETDASH_MODEL_BACKEND=logreg` forces logreg and the
  candidate comparison is skipped entirely for an explicit backend.
- With `model_backend=auto` and no 60-day time holdout, backend selection calls
  `collect_backend_oof(..., window=5)` with no warm-up and `MIN_BACKEND_SAMPLES=30`.
  Fold 1 trains on one row, so the comparison is dominated by noise and cannot see
  the same warm-up gate the shipped OOF uses (`MIN_OOF_TRAIN_ROWS=500`).
- The calibration module has Platt, isotonic, shrunk isotonic and an expanding-fold
  method comparison (`compare_calibration_methods`), but the trainer always ships
  plain isotonic and never reads that evidence.
- Holdout quality is pooled across markets, so a good match-winner model can hide a
  bad total-games model.

## Goals

1. Select the production backend from warm-up-respecting walk-forward OOF, with a
   minimum sample count and a margin over logreg; record why the choice was made.
2. Choose per-market calibration method from pre-holdout OOF expanding folds, only
   when the comparison is clear; otherwise keep isotonic.
3. Report holdout quality per market, so regressions in `total_games` or handicaps are
   visible.
4. Keep the hot worker cheap: expensive method comparison runs only in the heavy
   maintenance contour.

## Non-goals

- New features or new model families (Sackmann serve/return features already exist).
- Changing market simulation engines.
- Promotions/CLV strategy (track C).

## Decisions

- **Backend selection:** same warm-up as the shipped OOF: `DEFAULT_TEST_WINDOW=25`,
  `MIN_OOF_TRAIN_ROWS=500`; require `MIN_BACKEND_SELECTION_SAMPLES=200` OOF rows per
  backend; switch away from logreg only when the best candidate's OOF log-loss is at
  least `BACKEND_SELECTION_MARGIN=0.02` better. Otherwise keep logreg as the simpler,
  more stable model. Record `backend_selection` in checkpoint state and metrics.
- **Calibration:** in `heavy_work` only, call `compare_calibration_methods` per market
  group on the same pre-holdout OOF pairs used for fitting. If `clear` is true, fit that
  group with the winning method; otherwise isotonic. Record `calibration_methods` and
  `calibration_selection`. The existing holdout guard still has the final say.
- **Holdout by market:** group `perf_holdout` by market and evaluate each group with the
  existing `evaluate_holdout`; expose `holdout_by_market`.

## Acceptance

- Backend selection tests cover: best candidate wins by margin; sub-margin keeps
  logreg; insufficient samples keep logreg; `min_train_rows` flows into
  `collect_backend_oof`.
- Calibration tests cover: `method_by_group` selects Platt for one group without
  changing another; heavy maintenance records a clear winner, while hot mode does not
  run the comparison.
- Holdout metrics expose one entry per market present in the holdout.
- Full `ruff check src tests` and pytest gate pass.
