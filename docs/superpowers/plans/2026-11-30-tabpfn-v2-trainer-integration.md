# TabPFN v2 Trainer Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an opt-in TabPFN v2 experiment backend to the BetDash trainer while preserving the existing CatBoost/LogReg fallback and downstream walk-forward/calibration behavior.

**Architecture:** Extend the trainer model metadata and prediction path with a `tabpfn_v2` backend selected by an opt-in setting, while reusing existing feature collection, walk-forward, OOF metrics, isotonic calibration, and market blending. Keep the production default unchanged.

**Tech Stack:** Python 3.12+, scikit-learn-compatible TabPFN v2 API via `tabpfn` 10.3.0, optional PyTorch/ROCm runtime.

**Spec:** `docs/superpowers/specs/2026-11-30-tabpfn-v2-trainer-integration-design.md`

## Global Constraints

- Python `>=3.12,<3.15`.
- Default behavior must remain unchanged; TabPFN v2 is opt-in via `enable_tabpfn_v2: bool = False`.
- Existing fallback behavior must remain: CatBoost/LogReg are used when TabPFN v2 is disabled or fails.
- Existing feature conversion must remain numeric-only; no silent feature redesign in this plan.
- Existing OOF metrics, isotonic calibration, market blend, and stake logic must continue consuming the same model interfaces.
- Score markets (`total_points`, `total_games`, handicap) must not be changed in this plan.
- Local smoke evidence: torch 2.13.0+rocm10.0.0, HIP 7.15.26333, `cuda_available=True`, AMD Radeon RX 6800 XT, TabPFN v2 accuracy 0.85 with explicit model path.

## Review Focus

- Opt-in default and fallback behavior.
- Model metadata type `tabpfn_v2` and prediction shape.
- OOF/walk-forward integration.
- Calibration/blend/stake flow.
- Optional dependency/device/model-path handling.

---

### Task 1: Add opt-in TabPFN v2 settings and optional dependency metadata

**Files:**
- Modify: `src/betdash/config.py:31-38`
- Modify: `pyproject.toml:31-40`
- Test: `tests/test_config.py:4-32`

**Interfaces:**
- Consumes: existing `Settings` and project optional dependency layout.
- Produces: `enable_tabpfn_v2: bool = False` and `tabpfn_v2_model_path: str | None = None`, plus optional `tabpfn` extra.

- [ ] **Step 1: Write the failing tests**

Add tests for TabPFN v2 defaults and overrides in `tests/test_config.py`.

```python
def test_settings_tabpfn_v2_defaults():
    settings = Settings()
    assert settings.enable_tabpfn_v2 is False
    assert settings.tabpfn_v2_model_path is None


def test_settings_tabpfn_v2_can_be_overridden():
    settings = Settings(enable_tabpfn_v2=True, tabpfn_v2_model_path="/tmp/model.ckpt")
    assert settings.enable_tabpfn_v2 is True
    assert settings.tabpfn_v2_model_path == "/tmp/model.ckpt"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_config.py -v`

Expected: FAIL because `enable_tabpfn_v2` and `tabpfn_v2_model_path` are absent.

- [ ] **Step 3: Implement settings and optional dependency**

In `src/betdash/config.py`, add:

```python
enable_tabpfn_v2: bool = False
tabpfn_v2_model_path: str | None = None
```

In `pyproject.toml`, add an optional dependency group consistent with the existing `catboost` extra, for example:

```toml
tabpfn = ["tabpfn>=10.3"]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_config.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/config.py pyproject.toml tests/test_config.py
git commit -m "feat: add opt-in tabpfn v2 settings"
```

### Task 2: Implement TabPFN v2 fit backend and fallback

**Files:**
- Modify: `src/betdash/models/trainer.py:476-508`
- Test: `tests/models/test_trainer.py`

**Interfaces:**
- Consumes: `rows: list[dict[str, Any]]`, `self.settings`.
- Produces: model dictionary with type `tabpfn_v2`, trained TabPFN model, and feature names.

- [ ] **Step 1: Write the failing test**

Add a trainer test that enables `enable_tabpfn_v2` and asserts `_fit_model` returns a `tabpfn_v2` model dictionary using a fake TabPFN classifier.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/models/test_trainer.py -v`

Expected: FAIL because `_fit_model` has no `tabpfn_v2` branch.

- [ ] **Step 3: Implement TabPFN v2 fit branch**

In `_fit_model`, before the existing CatBoost branch, handle the opt-in TabPFN v2 path. Use the TabPFN v2 API established by the smoke test, pass the configured model path when available, and preserve fallback to LogReg on failure or when disabled.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/models/test_trainer.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/trainer.py tests/models/test_trainer.py
git commit -m "feat: add tabpfn v2 trainer backend"
```

### Task 3: Implement TabPFN v2 prediction and probability handling

**Files:**
- Modify: `src/betdash/models/trainer.py:510-527`
- Test: `tests/models/test_trainer.py`

**Interfaces:**
- Consumes: model dictionary with type `tabpfn_v2`.
- Produces: float probability from TabPFN v2 `predict_proba`, clamped to valid probability range.

- [ ] **Step 1: Write the failing test**

Add a prediction test using a fake `tabpfn_v2` model whose `predict_proba` returns `[[0.2, 0.8]]`; assert the returned probability is `0.8`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/models/test_trainer.py -v`

Expected: FAIL because `_predict_with_model` currently ignores `tabpfn_v2`.

- [ ] **Step 3: Implement prediction branch**

Extend `_predict_with_model` to handle model type `tabpfn_v2` through its `predict_proba` interface, applying the same probability clamping as existing models.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/models/test_trainer.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/trainer.py tests/models/test_trainer.py
git commit -m "feat: predict with tabpfn v2 backend"
```

### Task 4: Add integration coverage and final verification

**Files:**
- Test: `tests/models/test_trainer.py`
- Test: `tests/tennis/test_oof_performance.py`

**Interfaces:**
- Consumes: `_fit_model` and `_predict_with_model` integration.
- Produces: verified OOF metrics/calibration flow through the opt-in backend.

- [ ] **Step 1: Add integration coverage**

Add or extend tests showing that an opt-in TabPFN v2 backend flows through the existing walk-forward/OOF path and that existing calibration/market logic remains compatible.

- [ ] **Step 2: Run targeted tests**

Run:

```bash
pytest tests/models/test_trainer.py tests/tennis/test_oof_performance.py tests/test_config.py -v
```

- [ ] **Step 3: Run final checks**

Run:

```bash
pytest
ruff check .
pyright
git diff --check
```

- [ ] **Step 4: Commit**

```bash
git add tests/models/test_trainer.py tests/tennis/test_oof_performance.py
git commit -m "test: cover tabpfn v2 trainer integration"
```

## Final Verification

- Targeted trainer/config/OOF tests pass.
- Full test suite passes.
- Lint and type checks pass.
- No score-market behavior changes.

## Self-Review Checklist

- [ ] Spec coverage: every design requirement maps to a task.
- [ ] Step scan: each step is one actionable unit.
- [ ] Type consistency: model metadata names and signatures align.
- [ ] Review focus: fallback, prediction shape, OOF, calibration, blend, and dependency paths are covered.
- [ ] Proportion: plan remains a plan rather than an implementation transcript.

---

**Plan complete and saved to `docs/superpowers/plans/2026-11-30-tabpfn-v2-trainer-integration.md`. Please review the plan. Which execution approach would you prefer?**

- **Subagent-driven** — a fresh subagent implements each task and a fresh reviewer checks it before the next one starts, then a whole-branch review at the end.
- **Native** — I implement every task myself in this session, then one fresh reviewer on the most capable model checks the whole branch.

**For this plan I recommend subagent-driven, because the tasks touch settings, backend fit, backend prediction, and integration while preserving fallback semantics.**

Does the plan capture what you want, and which approach should we use?
