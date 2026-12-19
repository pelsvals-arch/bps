# Advanced Model Backends Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Install useful optional boosting backends and provide evidence from real OOF metrics about which one helps BetDash.

**Architecture:** The backend registry gains LightGBM with conservative small-data parameters while CatBoost and XGBoost remain optional. Trainer selection becomes calibration-first with a minimum sample gate. A read-only CLI reports the `backend_comparison` already persisted in `model_runs.metrics_json`, so a real-data training step can be compared without adding a heavy runtime dependency.

**Tech Stack:** Python 3.12+, scikit-learn, optional catboost/xgboost/lightgbm, SQLite, Typer/pytest.

**Spec:** `docs/superpowers/specs/2026-11-30-advanced-model-backends-design.md`

## Global Constraints

- Keep `logreg` and `hist_gb` mandatory; CatBoost, XGBoost and LightGBM are optional only.
- Python >=3.12,<3.15.
- Optional extras: `catboost>=1.2`, `xgboost>=2.0`, `lightgbm>=4.0`.
- SQLite remains the source of truth; the benchmark command is read-only.
- Selection uses OOF probabilities only, never blended `model_prob`.
- Local tests: `pytest -o addopts="" -q -p no:cacheprovider`.

## Review Focus

- A missing optional booster must not break import or training — Task 1 test pins `available_backends()` with patched `find_spec`.
- LightGBM must use conservative small-data parameters — Task 1 test asserts `n_estimators`, `num_leaves`, `min_child_samples` and `verbose`.
- Noisy OOF with fewer than 30 samples must not select a booster — Task 2 test pins fallback to built-in backend.
- Equal log-loss must be broken by Brier, not by row count — Task 2 test pins the chosen backend.
- Benchmark must not mutate the database — Task 3 test asserts the repository is opened with `init=False`.

---

### Task 1: Optional boosting packages and LightGBM backend

**Files:**
- Modify: `pyproject.toml`
- Modify: `src/betdash/models/estimators.py`
- Test: `tests/models/test_estimators.py`

**Interfaces:**
- Consumes: existing `BackendName`, `available_backends()`, `fit_backend()`.
- Produces: `BackendName` includes `"lightgbm"`; `available_backends()` detects it only when importable; `fit_backend("lightgbm", X, y)` returns a LightGBM classifier.

- [ ] **Step 1: Write the failing tests**

Add to `tests/models/test_estimators.py`:

```python
def test_available_backends_includes_lightgbm_when_installed(monkeypatch):
    import betdash.models.estimators as estimators

    monkeypatch.setattr(estimators.importlib.util, "find_spec", lambda name: object())
    assert "lightgbm" in estimators.available_backends()


def test_lightgbm_uses_conservative_small_data_params():
    from betdash.models.estimators import fit_backend

    model = fit_backend("lightgbm", [[0.0], [1.0]], [0, 1])
    assert model.get_params()["n_estimators"] == 50
    assert model.get_params()["num_leaves"] == 7
    assert model.get_params()["min_child_samples"] == 20
    assert model.get_params()["verbose"] == -1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/models/test_estimators.py`
Expected: FAIL with `AssertionError`.

- [ ] **Step 3: Implement**

Add `lightgbm = ["lightgbm>=4.0"]` to optional extras in `pyproject.toml`. Extend `BackendName` and `available_backends()`. In `fit_backend`, add a `lightgbm` branch using `LGBMClassifier` with the four fixed parameters from the spec. Import lazily.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/models/test_estimators.py`
Expected: PASS.

- [ ] **Step 5: Install optional packages**

Run: `python3 -m pip install --user --break-system-packages 'catboost>=1.2' 'xgboost>=2.0' 'lightgbm>=4.0'`
Expected: all three importable via `python3 -c "import catboost, xgboost, lightgbm"`.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml src/betdash/models/estimators.py tests/models/test_estimators.py
git commit -m "feat: add lightgbm backend and optional extras"
```

---

### Task 2: Calibration-first backend selection

**Files:**
- Modify: `src/betdash/models/trainer.py`
- Test: `tests/models/test_backend_selection.py`

**Interfaces:**
- Consumes: `compare_backends(rows, names, window=5) -> dict[str, dict[str, float]]`.
- Produces: `_fit_model` auto selection uses finite log-loss, Brier tie-break, larger `n`, and a 30-sample gate.

- [ ] **Step 1: Write the failing tests**

Add to `tests/models/test_backend_selection.py`:

```python
def test_auto_backend_ignores_booster_below_minimum_samples(monkeypatch):
    # Build 10 deterministically labelled rows; monkeypatch compare_backends so a
    # booster has lower log_loss than built-ins but n=10.
    # Assert fitted["type"] in {"logreg", "hist_gb"}.


def test_auto_backend_breaks_log_loss_tie_with_brier(monkeypatch):
    # Two backends with identical log_loss=0.50 and n=30; catboost brier=0.20,
    # hist_gb brier=0.30. Assert fitted["type"] == "catboost".
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/models/test_backend_selection.py`
Expected: FAIL because the current ranking ignores the gate and Brier.

- [ ] **Step 3: Implement**

In `Trainer._fit_model`, filter candidates to scores with `n >= 30` and finite `log_loss`; sort by `(log_loss, brier, -n)`; always append `hist_gb` and `logreg` as fallbacks. Keep explicit backend requests unchanged.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/models/test_backend_selection.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/trainer.py tests/models/test_backend_selection.py
git commit -m "feat: select backends by calibrated OOF evidence"
```

---

### Task 3: Read-only backend benchmark command

**Files:**
- Modify: `src/betdash/db/repository.py`
- Modify: `src/betdash/app/cli.py`
- Test: `tests/app/test_benchmark_backends.py`

**Interfaces:**
- Consumes: `Repository.connection(ensure_schema=False, read_only=True)`, `model_runs.metrics_json`.
- Produces: `Repository.model_runs(limit: int = 1) -> list[dict[str, Any]]`; Typer command `benchmark-backends` prints JSON with `run_id`, `created_at`, `backend_comparison`.

- [ ] **Step 1: Write the failing test**

Create `tests/app/test_benchmark_backends.py`:

```python
def test_benchmark_backends_opens_repository_read_only(tmp_path, monkeypatch):
    from betdash.app import cli

    captured = {}

    class FakeRepo:
        def __init__(self, path, init=True):
            captured["init"] = init

        def model_runs(self, limit=1):
            return [
                {
                    "run_id": "r1",
                    "created_at": "now",
                    "metrics_json": '{"backend_comparison": {"hist_gb": {"n": 30, "brier": 0.2, "log_loss": 0.5}}}',
                }
            ]

    monkeypatch.setattr(cli, "Repository", FakeRepo)
    cli.benchmark_backends(limit=1)
    assert captured["init"] is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/app/test_benchmark_backends.py`
Expected: FAIL with `AttributeError: benchmark_backends`.

- [ ] **Step 3: Implement**

Add `Repository.model_runs(limit)` using a read-only connection and `json.loads(metrics_json)`. Add Typer command `benchmark-backends` that opens `Repository(settings.db_path, init=False)`, reads one run, and prints JSON with backend comparison.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/app/test_benchmark_backends.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/db/repository.py src/betdash/app/cli.py tests/app/test_benchmark_backends.py
git commit -m "feat: add read-only backend benchmark command"
```

---

### Task 4: Real-data evidence

**Files:**
- Create: `docs/research/2026-11-30-backend-benchmark.md`

**Interfaces:**
- Consumes: `Trainer.step()`, `benchmark-backends`.
- Produces: a short report with installed versions, full test result and observed backend comparison.

- [ ] **Step 1: Run training step on the real DB**

Run with the real checkout DB path:

```bash
PYTHONPATH=src python3 - <<'PY'
from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import Trainer
repo = Repository(Settings().db_path)
run = Trainer(repo, Settings()).step()
print(run.run_id)
PY
```

Expected: a run id; if no new rows, the trainer still refits and writes OOF metrics.

- [ ] **Step 2: Run benchmark**

Run: `PYTHONPATH=src python3 -m betdash.app benchmark-backends`
Expected: JSON with `backend_comparison`.

- [ ] **Step 3: Write report**

Record backend versions, rows per backend, Brier/log-loss and the selected backend. State clearly that this is research evidence on historical settled data, not a guarantee of future edge.

- [ ] **Step 4: Commit**

```bash
git add docs/research/2026-11-30-backend-benchmark.md
git commit -m "docs: record real-data backend benchmark"
```
