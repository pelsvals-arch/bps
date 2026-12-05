# Incremental Training Design

**Date:** 2026-12-05
**Status:** approved

## Intent

Training currently recomputes the full backend comparison and score simulation on
every `Trainer.step()`, even when no new settled rows have arrived. The goal is to
keep the model and its last comparison when there is nothing new to learn, and to
run the expensive comparison less often when rows do arrive.

## Goals

- A no-op `Trainer.step()` reuses the already fitted model instead of refitting.
- Backend comparison and simulation run at most once per
  `BACKEND_COMPARISON_RUN_INTERVAL` training runs, or when no backend has been
  selected yet.
- When comparison is skipped, the previously selected backend is trained directly;
  `logreg` remains the fallback.
- Existing metrics, formulas, feature extraction, database schema, and simulation
  code stay unchanged.

## Non-goals

- Batching feature queries or changing feature values.
- Persisting the fitted model across process restarts.
- Reducing simulation counts or changing score-distribution math.

## Design

`_fit_model()` gains a `preferred_backend` keyword. When `skip_comparison=True`
and `preferred_backend` is set, the candidate order starts with that backend and
then `logreg`. The selected backend is recorded in state even when comparison was
skipped, so the next run can reuse it.

`Trainer.step()` snapshots `model_backend` with the rest of the run state. In the
no-new-rows branch it uses `self._model` directly when it exists; it only fits when
the process has no model yet (for example, immediately after restart). In the
new-rows branch it calls `_fit_model(..., skip_comparison=not should_compare,
preferred_backend=selected_backend)`, where `should_compare` is true when no
backend is selected or `runs % BACKEND_COMPARISON_RUN_INTERVAL == 0`.

## Testing

- Unit test that `_fit_model(skip_comparison=True, preferred_backend="hist_gb")`
  never calls `collect_backend_oof`, fits `hist_gb`, and records it in state.
- Unit test that a second no-op `step()` does not call `_fit_model` when a model is
  already loaded.
- Unit test for the comparison cadence helper.
- Integration test that a new row between comparison intervals calls `_fit_model`
  with `skip_comparison=True` and the previously selected backend.
- Full `make lint`, `make typecheck`, and `make test`.
