# Incremental Trainer Optimization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop `Trainer.step()` from refitting and re-running backend comparison when no new settled rows exist, and throttle the expensive comparison on later runs.

**Architecture:** Add a preferred-backend path to `_fit_model()` so training can reuse the previously selected backend without comparison. In `Trainer.step()`, reuse `self._model` in the no-new-rows branch, and gate comparison on a run-count interval.

**Tech Stack:** Python 3.12–3.14, scikit-learn backends, pytest, ruff, pyright, SQLite.

**Spec:** `docs/superpowers/specs/2026-12-05-trainer-incremental-training-design.md`

## Global Constraints

- Keep all existing metric, feature, and simulation semantics unchanged.
- No new dependencies.
- `BACKEND_COMPARISON_RUN_INTERVAL` is exactly `10`.
- `logreg` remains the fallback when the preferred backend cannot be fitted.
- All commands run from the repository root with the existing `.venv`.

## Review Focus

- A restart with no new rows and `self._model is None` must still fit a model instead of returning `None`.
- A preferred backend that raises must fall back to `logreg`.
- `model_backend != "auto"` must continue to ignore comparison and preferred-backend selection.
- Empty `processed_rows` must return `None` without raising.
- TabPFN, when enabled and no preferred backend is supplied, keeps its existing precedence.

---

### Task 1: Preferred backend without comparison

**Files:**
- Modify: `src/betdash/models/trainer.py:542-668`
- Test: `tests/models/test_trainer.py` (append after `test_trainer_fit_model_ignores_tabpfn_when_disabled`)

**Interfaces:**
- Consumes: `fit_backend(name, X, y, model_path=None)`, `collect_backend_oof(rows, names, window=5)`.
- Produces: `Trainer._fit_model(rows, *, skip_comparison: bool = False, preferred_backend: str | None = None) -> Any`.

- [ ] **Step 1: Write the failing preferred-backend test**

Append to `tests/models/test_trainer.py`:

```python
def test_fit_model_skips_comparison_and_uses_preferred_backend(tmp_path, monkeypatch):
    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="auto"),
    )
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6}},
        {"actual": 1, "features": {"elo_p1": 0.4}},
    ]
    calls: list[str] = []

    def fail_comparison(*args, **kwargs):
        raise AssertionError("collect_backend_oof must not run")

    def fake_fit(name, X, y, **kwargs):
        calls.append(name)
        return "fake-model"

    monkeypatch.setattr("betdash.models.trainer.collect_backend_oof", fail_comparison)
    monkeypatch.setattr("betdash.models.trainer.fit_backend", fake_fit)

    model = trainer._fit_model(
        rows, skip_comparison=True, preferred_backend="hist_gb"
    )

    assert model == {
        "type": "hist_gb",
        "model": "fake-model",
        "features": ["elo_p1"],
    }
    assert calls == ["hist_gb"]
    assert trainer._state["model_backend"] == "hist_gb"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `.venv/bin/python -m pytest tests/models/test_trainer.py::test_fit_model_skips_comparison_and_uses_preferred_backend -q`

Expected: FAIL with `TypeError: Trainer._fit_model() got an unexpected keyword argument 'preferred_backend'`.

- [ ] **Step 3: Implement the preferred-backend path**

In `src/betdash/models/trainer.py`:

1. Change the existing signature (which already has `skip_comparison`) to add `preferred_backend`:

```python
def _fit_model(
    self,
    rows: list[dict[str, Any]],
    *,
    skip_comparison: bool = False,
    preferred_backend: str | None = None,
) -> Any:
```

2. In the `elif requested == "auto":` branch, start with the preferred backend when present:

```python
elif requested == "auto":
    if preferred_backend:
        candidates = [preferred_backend]
    else:
        candidates = ["tabpfn_v2"] if self.settings.enable_tabpfn_v2 else ["logreg"]
    if "logreg" not in candidates:
        candidates.append("logreg")
```

3. In the candidate loop, always record the fitted backend, but only replace comparison data when comparison actually ran:

```python
backend_type = str(model.get("type")) if isinstance(model, dict) else name
self._state["model_backend"] = backend_type
if not skip_comparison:
    self._state["backend_comparison"] = comparison
```

4. At the end of the method, record the fallback backend:

```python
self._state["model_backend"] = "logreg"
if not skip_comparison:
    self._state["backend_comparison"] = comparison
return None
```

5. In the TabPFN branch, set `model_backend` even when comparison is skipped, but only reset `backend_comparison` when comparison ran:

```python
self._state["model_backend"] = "tabpfn_v2"
if not skip_comparison:
    self._state["backend_comparison"] = {}
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `.venv/bin/python -m pytest tests/models/test_trainer.py::test_fit_model_skips_comparison_and_uses_preferred_backend -q`

Expected: PASS.

- [ ] **Step 5: Add and run the fallback test**

Append to `tests/models/test_trainer.py`:

```python
def test_fit_model_falls_back_to_logreg_when_preferred_backend_fails(tmp_path, monkeypatch):
    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="auto"),
    )
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6}},
        {"actual": 1, "features": {"elo_p1": 0.4}},
    ]

    def fake_fit(name, X, y, **kwargs):
        if name == "hist_gb":
            raise RuntimeError("backend unavailable")
        return "fake-logreg"

    monkeypatch.setattr("betdash.models.trainer.fit_backend", fake_fit)

    model = trainer._fit_model(
        rows, skip_comparison=True, preferred_backend="hist_gb"
    )

    assert model is not None
    assert model["type"] == "logreg"
    assert trainer._state["model_backend"] == "logreg"
```

Add the empty-history guard test:

```python
def test_fit_model_returns_none_for_empty_rows(tmp_path):
    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="auto"),
    )

    assert trainer._fit_model([]) is None
```

Run: `.venv/bin/python -m pytest tests/models/test_trainer.py::test_fit_model_falls_back_to_logreg_when_preferred_backend_fails tests/models/test_trainer.py::test_fit_model_returns_none_for_empty_rows -q`

Expected: 2 passed.

- [ ] **Step 6: Commit**

```bash
git add src/betdash/models/trainer.py tests/models/test_trainer.py
git commit -m "perf(trainer): reuse selected backend when comparison is skipped" \
  -m "decision(trainer): prefer the previously selected backend and fall back to logreg" \
  -m "constraint(trainer): keep comparison and metric semantics unchanged"
```

---

### Task 2: Reuse the model on no-op steps and throttle comparison

**Files:**
- Modify: `src/betdash/models/trainer.py:91-97`, `src/betdash/models/trainer.py:1542-1740`
- Test: `tests/models/test_trainer.py` (helper near `_seed_repo`, tests after the Task 1 tests)

**Interfaces:**
- Consumes: `Trainer._fit_model(rows, *, skip_comparison, preferred_backend)` from Task 1.
- Produces: `Trainer._should_compare_backends(runs: int, selected_backend: str | None) -> bool`; `Trainer.step()` reuses `self._model` when `new_rows` is empty.

- [ ] **Step 1: Add the test helper and failing tests**

At the top of `tests/models/test_trainer.py`, change the datetime import to include `timedelta`:

```python
from datetime import datetime, timedelta, timezone
```

Add this helper after `_seed_repo`:

```python
def _add_result_event(repo, uid="e2", p1="p3", p2="p4"):
    start = START + timedelta(days=1)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid=uid,
            sport="tennis",
            league="ATP",
            participant_ids=(p1, p2),
            start_at=start,
            mapping_confidence=0.99,
        )
    )
    repo.save_result(
        uid,
        ResultRow(
            participant_a=p1,
            participant_b=p2,
            date="2026-01-11",
            score="2-0",
            league="ATP",
        ),
    )
```

Append the tests:

```python
def test_step_reuses_model_when_no_new_rows(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    trainer.step()
    assert trainer._model is not None

    monkeypatch.setattr(
        trainer,
        "_fit_model",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("_fit_model must not run when a model exists and no rows arrived")
        ),
    )

    trainer.step()


def test_step_fits_when_model_is_not_loaded_after_restart(tmp_path):
    repo = _seed_repo(tmp_path)
    first = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    first.step()

    restarted = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    assert restarted._model is None

    restarted.step()

    assert restarted._model is not None


def test_should_compare_backends_cadence(tmp_path):
    trainer = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    assert trainer._should_compare_backends(0, None) is True
    assert trainer._should_compare_backends(1, "logreg") is False
    assert trainer._should_compare_backends(10, "logreg") is True


def test_step_skips_comparison_between_intervals(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    trainer = Trainer(
        repo,
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="logreg"),
    )
    trainer.step()
    _add_result_event(repo)

    seen: dict[str, object] = {}
    original = trainer._fit_model

    def spy(rows, **kwargs):
        seen.update(kwargs)
        return original(rows, **kwargs)

    monkeypatch.setattr(trainer, "_fit_model", spy)
    trainer.step()

    assert seen["skip_comparison"] is True
    assert seen["preferred_backend"] == "logreg"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/models/test_trainer.py::test_step_reuses_model_when_no_new_rows tests/models/test_trainer.py::test_step_fits_when_model_is_not_loaded_after_restart tests/models/test_trainer.py::test_should_compare_backends_cadence tests/models/test_trainer.py::test_step_skips_comparison_between_intervals -q`

Expected: `test_step_reuses_model_when_no_new_rows` fails because `_fit_model` still runs; `test_should_compare_backends_cadence` fails with `AttributeError`; the restart test may pass already because the old code refits, which is acceptable.

- [ ] **Step 3: Add the interval constant and helper**

In `src/betdash/models/trainer.py`, after `DEFAULT_TEST_WINDOW = 25`:

```python
BACKEND_COMPARISON_RUN_INTERVAL = 10
```

Add this method to `Trainer`, next to `_fit_model`:

```python
@staticmethod
def _should_compare_backends(runs: int, selected_backend: str | None) -> bool:
    return selected_backend is None or runs % BACKEND_COMPARISON_RUN_INTERVAL == 0
```

- [ ] **Step 4: Reuse the model in the no-new-rows branch**

In `Trainer.step()`, add `model_backend` to `state_snapshot`:

```python
"model_backend": self._state.get("model_backend"),
```

Replace the start of the `if not new_rows:` branch:

```python
model_next = self._model if self._model is not None else self._fit_model(processed_rows)
```

Leave the rest of the no-new-rows branch unchanged.

- [ ] **Step 5: Throttle comparison in the new-rows branch**

Immediately before the existing `model_next = self._fit_model(processed_rows)` call in the new-rows path, replace it with:

```python
selected_backend = str(state_snapshot.get("model_backend") or "") or None
should_compare = self._should_compare_backends(
    int(state_snapshot.get("runs") or 0), selected_backend
)
model_next = self._fit_model(
    processed_rows,
    skip_comparison=not should_compare,
    preferred_backend=selected_backend,
)
```

- [ ] **Step 6: Run the targeted tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/models/test_trainer.py::test_step_reuses_model_when_no_new_rows tests/models/test_trainer.py::test_step_fits_when_model_is_not_loaded_after_restart tests/models/test_trainer.py::test_should_compare_backends_cadence tests/models/test_trainer.py::test_step_skips_comparison_between_intervals -q`

Expected: 4 passed.

- [ ] **Step 7: Commit**

```bash
git add src/betdash/models/trainer.py tests/models/test_trainer.py
git commit -m "perf(trainer): avoid refitting on empty training steps" \
  -m "decision(trainer): compare backends at most once per 10 runs or when no backend is selected" \
  -m "learned(trainer): a reused model keeps the last comparison metrics without recomputing them"
```

---

### Task 3: Full verification

**Files:**
- Verify: `src/betdash/models/trainer.py`, `tests/models/test_trainer.py`
- Verify: `docs/superpowers/specs/2026-12-05-trainer-incremental-training-design.md`

- [ ] **Step 1: Run lint**

Run: `make lint`

Expected: `All checks passed!`

- [ ] **Step 2: Run typecheck**

Run: `make typecheck`

Expected: `0 errors, 0 warnings, 0 informations`.

- [ ] **Step 3: Run the full test suite**

Run: `make test`

Expected: all tests pass and coverage stays at or above the configured 60% threshold.

- [ ] **Step 4: Check the working tree**

Run: `git status --short`

Expected: only the design and plan files remain untracked or modified after the two commits.

- [ ] **Step 5: Record the result**

Report the exact test count, coverage percentage, and the two code commit hashes. Do not claim a speedup without a measured before/after number; the deterministic no-refit test is the required evidence for this change.

---

### Task 4: Commit the design and plan

**Files:**
- Add: `docs/superpowers/specs/2026-12-05-trainer-incremental-training-design.md`
- Add: `docs/superpowers/plans/2026-12-05-trainer-incremental-training.md`

- [ ] **Step 1: Verify both documents are present**

Run: `git status --short docs/superpowers`

Expected: both files listed as untracked (`??`).

- [ ] **Step 2: Commit the documents**

```bash
git add docs/superpowers/specs/2026-12-05-trainer-incremental-training-design.md \
  docs/superpowers/plans/2026-12-05-trainer-incremental-training.md
git commit -m "docs(trainer): record incremental training design and plan" \
  -m "intent(trainer): stop refitting and comparing backends on every no-op step" \
  -m "constraint(trainer): preserve existing metrics, features, and simulation semantics"
```

- [ ] **Step 3: Confirm a clean tree**

Run: `git status --short`

Expected: no output.
