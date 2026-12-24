# Backend contract Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make backend readiness, fit/predict failures and model artifact integrity explicit and observable in BetDash.

**Architecture:** `estimators.py` owns the readiness probe, CUDA retry policy, `BackendPredictionError` and `fit_errors` collection; `trainer.py` owns the `auto` policy, `backend_selection` provenance and explicit call-site fallbacks; `model_artifact.py` owns HMAC signing and version checks.

**Tech Stack:** Python 3.14, scikit-learn, pytest, ruff, pyright.

**Spec:** `docs/superpowers/specs/2026-12-24-backend-contract.md`

## Global Constraints

- Python `>=3.14,<3.15`; no new runtime dependencies.
- Public API of CLI, read-only API and dashboard unchanged; NO_GO edge gate unchanged.
- Existing `data/checkpoints/trainer_model.pkl` (format 1) must remain loadable after upgrade.
- All changes follow TDD: failing test first, minimal code, verify green.
- Quality gates: `make lint`, `make format-check`, `make typecheck`, `make test`, `make audit`.

## Review Focus

- Existing unsigned format-1 artifact on upgrade → Task 4 legacy migration test.
- Explicit `MODEL_BACKEND=tabpfn`/`xgboost` research fit still works → Task 1 + Task 2 smoke/explicit tests.
- `predict_today` with a broken loaded model → Task 3 fallback test (no silent 0.5, no market blend on fallback).
- CUDA error vs non-device error retry policy → Task 1 device-only retry test.
- `auto` excludes LightGBM and TabPFN even when installed → Task 2 auto policy test.

---

### Task 1: Estimator readiness probe, error propagation and device-only retry

**Files:**
- Modify: `src/betdash/models/estimators.py`
- Test: `tests/models/test_estimators.py`

**Interfaces:**
- Produces:
  - `BackendPredictionError(RuntimeError)`
  - `AUTO_BACKEND_CANDIDATES: tuple[BackendName, ...] = ("logreg", "hist_gb", "catboost")`
  - `available_backends(*, smoke: bool = True) -> list[BackendName]`
  - `backend_probe_report() -> dict[str, dict[str, Any]]` with `available`, `smoke`, `reason`
  - `reset_backend_probe_cache() -> None`
  - `collect_backend_oof(..., errors: dict[str, str] | None = None)`
  - `collect_backend_holdout(..., errors: dict[str, str] | None = None)`
  - `compare_backends(..., errors: dict[str, str] | None = None)`
- `fit_backend` still checks `available_backends(smoke=False)` and keeps its signature.

- [x] **Step 1: Write failing tests** in `tests/models/test_estimators.py`:
  - `test_available_backends_requires_fit_smoke`: monkeypatch `find_spec("xgboost")` to return an object while `sys.modules["xgboost"]` is missing → `"xgboost" not in available_backends()` and `"xgboost" in backend_probe_report()` with non-empty `reason`.
  - `test_available_backends_accepts_backend_passing_smoke`: fake `xgboost` module with `XGBClassifier` whose `fit`/`predict_proba` work → `"xgboost" in available_backends()` and probe `smoke is True`.
  - `test_available_backends_smoke_false_lists_importable_research_backend`: fake `find_spec` for `tabpfn` → `"tabpfn" in available_backends(smoke=False)` and `"tabpfn" not in available_backends()`.
  - `test_predict_backend_rejects_nonfinite_probability`: fake estimator returning `[[float("nan"), 0.5]]` → `pytest.raises(BackendPredictionError)`.
  - `test_fit_backend_retries_xgboost_only_on_device_error`: fake `XGBClassifier` raising `RuntimeError("CUDA error: no kernel image")` on first fit with `device="cuda"`, succeeding after `device` popped → assert retry happened and second init had no `device`; separate fake raising `ValueError("bad hyperparameter")` → single attempt, error propagates.
  - `test_collect_backend_oof_records_fit_errors` and `test_collect_backend_holdout_records_fit_errors`: broken `fit_backend` with `errors={}` → `errors["logreg"]` contains `"boom"` and result is `{"logreg": []}`.
- [x] **Step 2: Run `pytest tests/models/test_estimators.py -v` and confirm the new tests fail for the missing contract.**
- [x] **Step 3: Implement in `src/betdash/models/estimators.py`:**
  - Split `fit_backend` into availability guard `available_backends(smoke=False)` + private `_fit_backend_unchecked(...)`; `available_backends(smoke=True)` caches probe results keyed by `(name, bool(find_spec(name)))` and smoke-fits `_fit_backend_unchecked(name, _SMOKE_X, _SMOKE_Y, params={})` + `predict_backend`, skipping `tabpfn` in smoke mode. Add `backend_probe_report()` and `reset_backend_probe_cache()`.
  - Add `AUTO_BACKEND_CANDIDATES`; `predict_backend` raises `BackendPredictionError` for non-finite/out-of-range probability.
  - Restrict CUDA→CPU retry to `_is_device_error(exc)` (tokens: `cuda`, `gpu`, `device`, `librccl`, `rocm`, `nccl`, `no kernel image`) with `logger.warning`.
  - Add `errors: dict[str, str] | None = None` to `collect_backend_oof`, `collect_backend_holdout`, `compare_backends`; record `f"{type(exc).__name__}: {exc}"` on fit/predict failure and clear that backend's partial predictions. Update existing tests whose monkeypatched `available_backends` has no kwargs to accept `**kwargs`.
- [x] **Step 4: Run `pytest tests/models/test_estimators.py -v` → PASS.**
- [x] **Step 5: Commit** `estimators.py` + `test_estimators.py`.

### Task 2: Trainer auto policy and `backend_selection` provenance

**Files:**
- Modify: `src/betdash/models/trainer.py`
- Test: `tests/models/test_backend_selection.py`

**Interfaces:**
- Consumes: Task 1's `AUTO_BACKEND_CANDIDATES`, `collect_backend_oof(..., errors=...)`.
- Produces: `self._state["backend_selection"]` with keys `selected`, `reason`, `n`, `log_loss`, `margin`, `fallback_reason`, `fit_errors`; `self._state["model_backend"] is None` when every candidate fails.

- [x] **Step 1: Write failing tests** in `tests/models/test_backend_selection.py`:
  - `test_auto_backend_policy_excludes_lightgbm_and_tabpfn`: stub `collect_backend_oof` returning perfect `"lightgbm"` and `"tabpfn"` OOF alongside logreg/hist_gb → assert passed `names` subset of `{"logreg", "hist_gb", "catboost"}` and fitted type is not lightgbm/tabpfn. Update `test_auto_backend_selects_best_log_loss` to use `catboost` instead of `lightgbm`.
  - `test_backend_selection_records_fit_errors_and_excludes_failed_backend`: monkeypatch `collect_backend_oof` to write `errors["catboost"] = "RuntimeError: boom"` and return perfect catboost OOF + normal logreg → fitted type `logreg`, `selection["fit_errors"]["catboost"]`, `selection["fallback_reason"] is not None`.
  - `test_all_candidates_failed_does_not_claim_logreg`: monkeypatch `fit_backend` to always raise → `_fit_model(rows)` returns `None`, `trainer._state["model_backend"] is None`, `backend_selection["fallback_reason"] == "all_candidates_failed"`, and `"fit_errors"` is non-empty.
  - Update `_stub_selection`/`_stub_comparison` stubs to accept `errors=None`.
- [x] **Step 2: Run `pytest tests/models/test_backend_selection.py -v` → confirm new tests fail.**
- [x] **Step 3: Implement in `Trainer._fit_model`:**
  - `names = [name for name in available_backends() if name in AUTO_BACKEND_CANDIDATES]`.
  - `fit_errors: dict[str, str] = {}`; pass `errors=fit_errors` to `collect_backend_oof`; propagate real fit failures from the final candidate loop and blend components into `fit_errors`.
  - Exclude names in `fit_errors` from `blend_top_two` input, from `scored`, and from `ranked`/`candidates`.
  - Set `selection["fit_errors"] = dict(fit_errors)` and `selection["fallback_reason"]`: `None` on `best_oof`, otherwise the reason (`insufficient_samples`, `no_logreg_baseline`, `kept_logreg_margin`, `all_candidates_failed`); also record TabPFN failure reason on the `fallback_to_backend` path.
  - If no candidate succeeded, set `self._state["model_backend"] = None` instead of `"logreg"`.
- [x] **Step 4: Run `pytest tests/models/test_backend_selection.py -v` → PASS.**
- [x] **Step 5: Commit** `trainer.py` + `test_backend_selection.py`.

### Task 3: Explicit `_predict_with_model` failures and call-site fallbacks

**Files:**
- Modify: `src/betdash/models/trainer.py`
- Test: `tests/models/test_trainer.py`, `tests/models/test_backend_selection.py` (or new `tests/models/test_backend_failures.py`)

**Interfaces:**
- Consumes: `BackendPredictionError` (Task 1).
- Produces: `_predict_with_model` raises `BackendPredictionError` on falsy/unknown/empty/broken model; `predict_today` degrades to Elo/Glicko with `reason_model={"type": "elo_glicko_fallback", "error": ...}` and `model=None`.

- [x] **Step 1: Write failing tests** in `tests/models/test_trainer.py`:
  - Rewrite `test_predict_with_model_handles_degenerate_models` → `test_predict_with_model_raises_on_degenerate_models`: empty `blend_top2`, `predict_backend` raising, unknown `type`, and `None` all raise `BackendPredictionError`.
  - Add `test_predict_with_model_supports_constant_and_blend`: constant returns `p`; two valid components average.
  - Add `test_predict_today_falls_back_on_model_error`: fitted trainer with a `model` whose `predict_backend` raises, one event and required snapshots/results, calls `predict_today` (or the narrow helper covering the fallback branch) → prediction is created, `reason` contains `"обученная модель недоступна"`, no `0.5` silent substitution and no exception. Prefer exercising the real `predict_today` path with minimal fixtures already used in `test_trainer.py`.
  - Add `test_walk_forward_oof_rows_skips_prediction_error`: broken model → OOF rows empty, no `0.5` entries cached.
- [x] **Step 2: Run targeted pytest → confirm tests fail for the old `0.5` behavior.**
- [x] **Step 3: Implement in `Trainer`:**
  - `_predict_with_model`: raise `BackendPredictionError` for `not model`, unknown `type`, empty `blend_top2`, missing `features`/`model`, failed `predict_backend`, non-finite result; keep `constant` and valid `blend_top2`, clamp only valid numeric output.
  - `_walk_forward_oof_rows`: catch `BackendPredictionError`, log `logger.error` once per fold/event and `continue` without appending/caching.
  - `_build_metrics` diagnostic loop: catch `BackendPredictionError`, log error and skip that row; if no diagnostic rows succeed, leave diagnostic metrics as `None`/NaN without crashing.
  - `predict_today`: catch `BackendPredictionError` around `_predict_with_model`, log error, set `model = None` locally and `reason_model = {"type": "elo_glicko_fallback", "error": str(exc)}`, then use the existing Elo/Glicko fallback block.
- [x] **Step 4: Run `pytest tests/models/test_trainer.py tests/models/test_backend_selection.py -v` → PASS.**
- [x] **Step 5: Commit** `trainer.py` + tests.

### Task 4: Signed model artifact with backend versions and legacy migration

**Files:**
- Modify: `src/betdash/models/model_artifact.py`
- Test: `tests/models/test_model_artifact.py`, `tests/models/test_trainer_artifact.py`

**Interfaces:**
- Consumes: Task 1's `AUTO_BACKEND_CANDIDATES` (for known backend types).
- Produces:
  - `ARTIFACT_FORMAT = 2`, `KNOWN_BACKEND_TYPES: frozenset[str]`
  - `ModelArtifact` gains `backend_versions: dict[str, str]` and `schema_version: int` (both defaulted)
  - `_artifact_hmac_key(checkpoint_dir: str | Path, *, create: bool) -> bytes | None`
  - `_artifact_signature(meta: Mapping[str, Any], payload: bytes, key: bytes) -> str`
  - sidecar fields `schema_version`, `backend_versions`, `signature_hmac`

- [x] **Step 1: Write failing tests** in `tests/models/test_model_artifact.py`:
  - `test_save_writes_hmac_and_backend_versions`: after `save_model_artifact`, sidecar has `format == 2`, `schema_version`, `signature_hmac`, `backend_versions` including `sklearn`; `load_model_artifact` succeeds.
  - `test_load_rejects_tampered_payload_with_valid_digest`: rewrite sidecar `payload_sha256` to match tampered pickle bytes without valid `signature_hmac` → load returns `None`.
  - `test_load_rejects_signed_artifact_without_key`: copy signed artifact+sidecar into a new dir (no `.artifact_hmac.key`, no env key) → load returns `None`.
  - `test_load_accepts_env_hmac_key`: set `BETDASH_ARTIFACT_HMAC_KEY` and load signed artifact from a directory without key file → succeeds.
  - `test_load_accepts_legacy_unsigned_format_1`: write format-1 pickle + sidecar with `payload_sha256` → load succeeds.
  - `test_load_rejects_unknown_backend_type`: signed or legacy artifact with `backend_type="mystery"` → load returns `None`.
  - `test_load_rejects_backend_version_mismatch`: signed artifact with `backend_versions={"sklearn": "0.0.1"}` → load returns `None`.
  - Update `test_trainer_artifact.py` stub `backend_type` values to known types (`logreg`, `hist_gb`, `catboost`).
- [x] **Step 2: Run `pytest tests/models/test_model_artifact.py tests/models/test_trainer_artifact.py -v` → confirm new tests fail.**
- [x] **Step 3: Implement in `src/betdash/models/model_artifact.py`:**
  - Bump `ARTIFACT_FORMAT = 2`; add `KNOWN_BACKEND_TYPES` including `constant` and `blend_top2`; add defaulted dataclass fields `backend_versions: dict[str, str]` and `schema_version: int`.
  - `_artifact_hmac_key`: env `BETDASH_ARTIFACT_HMAC_KEY` (UTF-8 bytes) or `checkpoint_dir / ".artifact_hmac.key"` (0600, created only with `create=True`).
  - `_artifact_signature`: `hmac.new(key, b"betdash-model-artifact-v2\n" + canonical_json(meta_without_signature) + b"\n" + payload, hashlib.sha256).hexdigest()`.
  - `_write_model_artifact`: under `_artifact_lock`, get-or-create key, collect installed `backend_versions` for sklearn + artifact backend types, write canonical sidecar with HMAC, then payload bytes. Preserve concurrency semantics of `test_save_survives_concurrent_writer`.
  - `load_model_artifact`: if sidecar has `signature_hmac` or `format == 2`, require key and `compare_digest`; if legacy `format == 1` unsigned, require `payload_sha256` match; after unpickle validate `artifact.format in (1, 2)`, `artifact.backend_type in KNOWN_BACKEND_TYPES`, and `backend_versions` (when present) against current installed versions.
- [x] **Step 4: Run `pytest tests/models/test_model_artifact.py tests/models/test_trainer_artifact.py -v` → PASS.**
- [x] **Step 5: Commit** `model_artifact.py` + tests.

### Task 5: Docs, full gates and live readiness check

**Files:**
- Modify: `docs/ops/model-backends.md`
- Write: `.operator/specs/backend-contract.md` (only if spec needs a canonical brain home)

- [x] **Step 1: Update `docs/ops/model-backends.md`** describing readiness smoke, `AUTO_BACKEND_CANDIDATES`, `fit_errors`/`fallback_reason`, `BackendPredictionError` fallbacks, HMAC artifact format 2 and legacy migration, key trust boundary.
- [x] **Step 2: Run all gates:** `make lint`, `make format-check`, `make typecheck`, `make test`, `make audit`, `PYTHONPATH=src .venv/bin/python -m betdash.app doctor`; fix regressions.
- [x] **Step 3: Verify live probe** via `PYTHONPATH=src .venv/bin/python -c "from betdash.models.estimators import backend_probe_report; import json; print(json.dumps(backend_probe_report(), indent=2))"` without touching production artifact; confirm LightGBM/CUDA failures appear with reasons.
- [ ] **Step 4: Commit** docs and report status + remaining known limitations (no format migration to native formats, HMAC key boundary).

> Статус: реализация и проверки завершены (2026-12-24). Коммиты не создавались — изменения оставлены в рабочем дереве для ревью.
