# Stronger Model (Track B) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make backend selection and per-market calibration data-driven, with recorded evidence.

**Architecture:** Warm-up-respecting walk-forward OOF chooses the backend and a
per-market calibration method; the hot worker keeps plain isotonic, the heavy
maintenance contour runs the method comparison. Holdout metrics become per-market.

**Tech Stack:** Python 3.14, scikit-learn, existing `betdash.models.trainer`,
`betdash.models.estimators`, `betdash.analytics.calibration`.

**Spec:** `docs/superpowers/specs/2026-12-14-stronger-model-design.md`

## Global Constraints

- No new dependencies.
- Hot worker path must not run calibration method comparison; gate on `Trainer.heavy_work`.
- Existing metrics keys stay; new keys are additive.
- Targeted tests run with `--no-cov`; full gate is `PYTHONPATH=src .venv/bin/python -m pytest -q`.
- Lint gate: `.venv/bin/ruff check src tests`.

## Review Focus

- A backend wins on a lucky small fold: pinned by the margin and minimum-sample tests.
- Hot worker slows down after adding comparison: pinned by the heavy-only test.
- A calibration group silently receives another group's method: pinned by the
  `method_by_group` isolation test.
- Empty holdout or single-class market crashes the per-market report: pinned by the
  holdout-by-market test with one market.

---

### Task 1: Backend OOF honors the warm-up gate

**Files:**
- Modify: `src/betdash/models/estimators.py` (`collect_backend_oof`)
- Test: `tests/models/test_estimators.py`

**Interfaces:**
- Produces: `collect_backend_oof(rows, names, window=5, embargo=timedelta(0), *, min_train_rows: int = 0) -> dict[str, list[tuple[float, int, dict[str, Any]]]]`

- [ ] **Step 1: Write the failing test**

```python
def test_collect_backend_oof_passes_min_train_rows_to_walk_forward(monkeypatch):
    calls = {}

    def fake_walk_forward(rows, window, embargo, row_time, **kwargs):
        calls.update(kwargs)
        return []

    monkeypatch.setattr(estimators, "walk_forward_windows", fake_walk_forward)

    estimators.collect_backend_oof([], ["logreg"], min_train_rows=500)

    assert calls == {"min_train_rows": 500}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/models/test_estimators.py::test_collect_backend_oof_passes_min_train_rows_to_walk_forward -q --no-cov`
Expected: FAIL with `TypeError: ... unexpected keyword argument 'min_train_rows'`

- [ ] **Step 3: Add the keyword and forward it**

In `collect_backend_oof`, add `*, min_train_rows: int = 0` after `embargo`, and pass
`min_train_rows=min_train_rows` to `walk_forward_windows`.

- [ ] **Step 4: Run test to verify it passes**

Run the command from Step 2. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/estimators.py tests/models/test_estimators.py
git commit -m "feat: let backend OOF honor the warm-up gate"
```

### Task 2: Select backend by margin over logreg

**Files:**
- Modify: `src/betdash/models/trainer.py`
- Test: `tests/models/test_backend_selection.py`

**Interfaces:**
- Produces constants: `MIN_BACKEND_SELECTION_SAMPLES = 200`, `BACKEND_SELECTION_MARGIN = 0.02`.
- Produces state/metric key `backend_selection`:
  `{"selected": str, "reason": str, "n": int, "log_loss": float | None, "margin": float | None}`.
- Consumes: `collect_backend_oof(..., min_train_rows=...)` from Task 1.

- [ ] **Step 1: Write the failing tests**

Add to `tests/models/test_backend_selection.py`:

```python
def _stub_selection(monkeypatch, by_backend):
    monkeypatch.setattr(
        "betdash.models.trainer.collect_backend_oof",
        lambda rows, names, window=5, embargo=None, **kwargs: by_backend,
    )
    monkeypatch.setattr(
        "betdash.models.trainer.compare_backends_by_simulation",
        lambda oof, **kwargs: {},
    )
    monkeypatch.setattr(
        "betdash.models.trainer.fit_backend",
        lambda name, X, y, **kwargs: {"type": name, "model": object()},
    )


def test_auto_backend_selects_candidate_above_margin(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "margin.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]
    _stub_selection(
        monkeypatch,
        {
            "hist_gb": [(0.8, 1, {})] * 100 + [(0.2, 0, {})] * 100,
            "logreg": [(0.6, 1, {})] * 100 + [(0.4, 0, {})] * 100,
        },
    )

    fitted = trainer._fit_model(rows)

    assert fitted["type"] == "hist_gb"
    assert trainer._state["backend_selection"]["selected"] == "hist_gb"
    assert trainer._state["backend_selection"]["reason"] == "best_oof"


def test_auto_backend_keeps_logreg_below_margin(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "tight.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]
    _stub_selection(
        monkeypatch,
        {
            "hist_gb": [(0.55, 1, {})] * 100 + [(0.45, 0, {})] * 100,
            "logreg": [(0.56, 1, {})] * 100 + [(0.44, 0, {})] * 100,
        },
    )

    fitted = trainer._fit_model(rows)

    assert fitted["type"] == "logreg"
    assert trainer._state["backend_selection"]["reason"] == "kept_logreg_margin"


def test_auto_backend_keeps_logreg_below_selection_samples(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "few.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]
    _stub_selection(monkeypatch, {"hist_gb": [(0.9, 1, {})] * 50})

    fitted = trainer._fit_model(rows)

    assert fitted["type"] == "logreg"
    assert trainer._state["backend_selection"]["reason"] == "insufficient_samples"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/models/test_backend_selection.py -q --no-cov`
Expected: FAIL because `backend_selection` is missing.

- [ ] **Step 3: Implement selection**

In `_fit_model` auto branch:
1. Call `collect_backend_oof(selection_rows, names, window=DEFAULT_TEST_WINDOW, embargo=self.embargo, min_train_rows=MIN_OOF_TRAIN_ROWS)`.
2. Score only backends with `n >= MIN_BACKEND_SELECTION_SAMPLES`.
3. Compute `selection`:
   - no scored backend → `{"selected": "logreg", "reason": "insufficient_samples", ...}`
   - best is logreg → reason `"best_oof"`
   - logreg missing or non-finite → reason `"no_logreg_baseline"`, select best
   - `best_log_loss + BACKEND_SELECTION_MARGIN < logreg_log_loss` → reason `"best_oof"`
   - otherwise reason `"kept_logreg_margin"`, select logreg
4. Build `candidates` starting with the selected backend, then the remaining scored
   backends by log-loss, then ensure `"logreg"` is present.
5. Store `self._state["backend_selection"] = selection` when `record_state`.
6. Add `"backend_selection": self._state.get("backend_selection")` to metrics in both
   the light and heavy metric builders.
7. Update the existing stubs in `tests/models/test_backend_selection.py` and
   `tests/models/test_backend_simulation_comparison.py` to accept `**kwargs`, and raise
   the `test_auto_backend_selects_best_log_loss` stubs from 30 to 200 rows.

- [ ] **Step 4: Run the backend tests**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/models/test_backend_selection.py tests/models/test_backend_simulation_comparison.py -q --no-cov`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/trainer.py tests/models/test_backend_selection.py tests/models/test_backend_simulation_comparison.py
git commit -m "feat: select backends by warm-up OOF with a logreg margin"
```

### Task 3: Per-market calibration method selection

**Files:**
- Modify: `src/betdash/analytics/calibration.py` (`fit_market_calibration`)
- Modify: `src/betdash/models/trainer.py`
- Test: `tests/analytics/test_calibration.py`
- Test: `tests/models/test_calibration_selection.py` (create)

**Interfaces:**
- Produces: `fit_market_calibration(..., *, method: str = "isotonic", shrink: float = 0.5, method_by_group: Mapping[str, str] | None = None)`.
- Produces trainer helper: `_select_calibration_methods(pairs_by_group, min_samples) -> tuple[dict[str, str], dict[str, dict[str, Any]]]`.
- Produces metrics keys `calibration_methods` and `calibration_selection`.
- Consumes: `compare_calibration_methods` from `betdash.analytics.calibration`.

- [ ] **Step 1: Write the failing calibration test**

```python
def test_fit_market_calibration_uses_per_group_method():
    pairs = [(0.5 + 0.002 * i, i % 2) for i in range(200)]
    calibration = fit_market_calibration(
        {"match_winner": pairs, "total_games": pairs},
        min_samples=100,
        method_by_group={"match_winner": "platt"},
    )

    assert "platt" in calibration["match_winner"]
    assert "platt" not in calibration["total_games"]
    assert calibration["total_games"]["breakpoints"]
```

- [ ] **Step 2: Run it to verify it fails**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/analytics/test_calibration.py -q --no-cov`
Expected: FAIL with `TypeError: ... unexpected keyword argument 'method_by_group'`

- [ ] **Step 3: Implement `method_by_group`**

Resolve `group_method = (method_by_group or {}).get(group, method)`; map a bare
`isotonic_shrunk` to `isotonic_shrunk_<shrink>`; build the entry with the existing
`_spec_for_method(group_method, pairs, minimum)`; set `entry["n"] = len(pairs)`.

- [ ] **Step 4: Write the failing trainer test**

Create `tests/models/test_calibration_selection.py`:

```python
from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import Trainer

_ROWS = [
    {"features": {"elo_p1": 0.1}, "actual": 0, "market": "match_winner"},
    {"features": {"elo_p1": 0.9}, "actual": 1, "market": "match_winner"},
]


def test_heavy_maintenance_records_clear_calibration_method(monkeypatch, tmp_path):
    trainer = Trainer(
        Repository(str(tmp_path / "cal.sqlite")),
        Settings(model_backend="logreg"),
        heavy_work=True,
    )
    monkeypatch.setattr(
        "betdash.models.trainer.compare_calibration_methods",
        lambda pairs, min_samples=100: {
            "n": len(pairs),
            "best": "platt",
            "clear": True,
            "reason": "clear winner",
            "folds": [{}],
            "fold_wins": {"platt": 2},
            "methods": {},
        },
    )
    oof = [(0.4, 0, dict(_ROWS[0])), (0.7, 1, dict(_ROWS[1]))]

    metrics = trainer._build_metrics([dict(r) for r in _ROWS], [], {"folds": []}, oof_rows=oof)

    assert metrics["calibration_methods"]["match_winner"] == "platt"
    assert metrics["calibration_selection"]["match_winner"]["clear"] is True
```

Add a second test that a non-heavy trainer records `calibration_methods == {}` and
never calls the comparison (monkeypatch it to `pytest.fail`).

- [ ] **Step 5: Run it to verify it fails**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/models/test_calibration_selection.py -q --no-cov`
Expected: FAIL because `calibration_methods` is missing.

- [ ] **Step 6: Implement the trainer selection**

Add `_select_calibration_methods` as specified. In `_build_metrics`, after
`calibration_pairs` is built:
- `methods = {}` and `selection = {}` by default;
- if `self.heavy_work`, call `_select_calibration_methods(calibration_pairs, min_samples)`;
- pass `method_by_group=methods` to `fit_market_calibration`;
- add both keys to metrics.

- [ ] **Step 7: Run tests to verify they pass**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/analytics/test_calibration.py tests/models/test_calibration_selection.py -q --no-cov`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add src/betdash/analytics/calibration.py src/betdash/models/trainer.py tests/analytics/test_calibration.py tests/models/test_calibration_selection.py
git commit -m "feat: choose calibration method per market from OOF evidence"
```

### Task 4: Holdout quality per market

**Files:**
- Modify: `src/betdash/models/trainer.py`
- Test: `tests/models/test_trainer_holdout.py`

**Interfaces:**
- Produces metrics key `holdout_by_market: dict[str, dict[str, Any]]` using
  `evaluate_holdout` on each market's `perf_holdout` subset.

- [ ] **Step 1: Write the failing test**

```python
def test_holdout_metrics_are_reported_per_market(tmp_path):
    trainer = Trainer(
        Repository(str(tmp_path / "markets.sqlite")), Settings(model_backend="logreg")
    )
    rows = [
        {
            "features": {"elo_p1": 0.2},
            "actual": 0,
            "market": "match_winner",
            "event_start_at": "2026-01-01T10:00:00+00:00",
        },
        {
            "features": {"elo_p1": 0.8},
            "actual": 1,
            "market": "total_games",
            "event_start_at": "2026-01-02T10:00:00+00:00",
        },
    ]

    metrics = trainer._build_metrics(
        rows,
        rows,
        {"folds": []},
        oof_rows=[
            (0.2, 0, rows[0]),
            (0.8, 1, rows[1]),
        ],
    )

    assert set(metrics["holdout_by_market"]) == {"match_winner", "total_games"}
```

- [ ] **Step 2: Run it to verify it fails**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/models/test_trainer_holdout.py -q --no-cov`
Expected: FAIL with `KeyError: 'holdout_by_market'`.

- [ ] **Step 3: Implement**

Build:
```python
holdout_by_market = {
    market: evaluate_holdout([row for row in perf_holdout if row.get("market") == market])
    for market in sorted({str(row.get("market") or "match_winner") for row in perf_holdout})
}
```
Add `"holdout_by_market": holdout_by_market` next to `"holdout"` in metrics.

- [ ] **Step 4: Run the holdout tests**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/models/test_trainer_holdout.py -q --no-cov`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/trainer.py tests/models/test_trainer_holdout.py
git commit -m "feat: report holdout quality per market"
```

### Task 5: Full gate and maintenance evidence

- [ ] **Step 1: Run lint and the full suite**

```bash
.venv/bin/ruff check src tests
PYTHONPATH=src .venv/bin/python -m pytest -q
```

Expected: lint clean, pytest exit 0.

- [ ] **Step 2: Run heavy maintenance in auto mode**

Wait until the hot worker checkpoint has at least 2000 processed rows (it refills
200 rows per successful step), then:

```bash
BETDASH_MODEL_BACKEND=auto PYTHONPATH=src .venv/bin/python -m betdash.app --maintenance
```

Inspect `data/checkpoints/trainer_maintenance_report.json` for `backend_selection`,
`calibration_methods`, `calibration_selection`, `holdout_by_market`.

- [ ] **Step 3: Record results**

Add a short section to `HANDOFF.md` with the selected backend, margin, calibration
methods and per-market holdout log-loss; commit docs.
