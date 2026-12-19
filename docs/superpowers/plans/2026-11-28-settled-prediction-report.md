# Settled Prediction Report Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the dashboard's dummy backtest with honest metrics from settled stored predictions.

**Architecture:** A new analytics module reads `prediction_outcomes`, joins the minimal `predictions`/`canonical_events` columns, builds `PredictionRecord` objects and reuses `backtest.metrics.all`. The dashboard calls that module and renders its summary with an explicit historical/not-OOF label.

**Tech Stack:** Python 3.12, pytest, existing SQLite/Streamlit project.

**Spec:** `docs/superpowers/specs/2026-11-28-settled-prediction-report-design.md`

## Global Constraints

- Work in `.worktrees/impl` on branch `impl`; do not push, create a PR, or otherwise update GitHub.
- Python `>=3.12,<3.13`; full pytest suite must stay green.
- TDD: failing test before implementation for every task.
- No schema, adapter, or `FEATURES_VERSION` changes; no new dependency or lock file.
- Reuse `backtest.metrics.all` and its `MIN_EDGE_SAMPLES = 30` guard; do not reimplement metrics.
- Commit with contextual-commits action lines.

## Review Focus

- Missing or non-finite `odds_decimal`: must be skipped, not turned into a `-1` flat-stake loss — Task 1 test `test_missing_odds_are_skipped`.
- Empty database: must return zero samples with `edge_report_allowed=False` and an `edge_warning`, not crash — Task 1 test `test_empty_database_returns_guarded_report`.
- Small samples: a single settled row must not be presented as reliable edge — Task 1 test `test_small_sample_guard_is_exposed`.
- Missing CLV: `clv` must be `0.0` and `clv_sample_count` must count only non-null CLV rows — Task 1 test `test_known_metrics_come_from_settled_rows`.
- Dashboard must use real settled predictions and say so — Task 2 tests `test_backtest_lab_uses_settled_report` and `test_render_backtest_lab_labels_settled_predictions`.

---

### Task 1: Settled prediction report module

**Files:**
- Create: `src/betdash/analytics/settled_metrics.py`
- Test: `tests/analytics/test_settled_metrics.py`

**Interfaces:**
- Consumes: `Repository.connection()`; `PredictionRecord`, `BacktestReport` from `betdash.backtest.engine`; `all` and `MIN_EDGE_SAMPLES` from `betdash.backtest.metrics`.
- Produces: `settled_prediction_report(repo: Any) -> dict[str, Any]` returning the `metrics.all` dict plus `report` (a `BacktestReport`), `settled_count`, `source="settled_predictions_not_oof"`, and `note`.

- [ ] **Step 1: Write failing tests**

Create `tests/analytics/test_settled_metrics.py` with a helper that seeds one canonical event and settled rows directly with `sqlite3.connect`, following `tests/analytics/test_prediction_outcomes.py`. Predicates to pin:

```python
from betdash.analytics.settled_metrics import settled_prediction_report


def test_empty_database_returns_guarded_report(tmp_path):
    repo = Repository(str(tmp_path / "empty.db"))
    report = settled_prediction_report(repo)
    assert report["settled_count"] == 0
    assert report["roi"] == 0.0
    assert report["edge_report_allowed"] is False
    assert "edge_warning" in report
    assert report["source"] == "settled_predictions_not_oof"
    assert report["report"].predictions == []


def test_known_metrics_come_from_settled_rows(tmp_path):
    # Three rows: (odds 2.0, p=0.5, actual=1, clv=0.1),
    # (odds 2.0, p=0.5, actual=0, clv=NULL), (odds 3.0, p=0.6, actual=1, clv=0.2).
    report = settled_prediction_report(repo)
    assert report["settled_count"] == 3
    assert report["roi"] == pytest.approx(2 / 3)
    assert report["brier"] == pytest.approx((0.25 + 0.25 + 0.16) / 3)
    assert report["clv"] == pytest.approx(0.15)
    assert report["clv_sample_count"] == 2
    assert len(report["report"].predictions) == 3


def test_missing_odds_are_skipped(tmp_path):
    # One settled row with odds_decimal NULL in prediction_outcomes.
    assert settled_prediction_report(repo)["settled_count"] == 0


def test_small_sample_guard_is_exposed(tmp_path):
    # One settled row.
    report = settled_prediction_report(repo)
    assert report["sample_count"] == 1
    assert report["edge_report_allowed"] is False
    assert "edge_warning" in report
```

- [ ] **Step 2: Run test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/analytics/test_settled_metrics.py -q`
Expected: FAIL with `ModuleNotFoundError` for `betdash.analytics.settled_metrics`.

- [ ] **Step 3: Implement `settled_prediction_report(repo: Any) -> dict[str, Any]`**

In `src/betdash/analytics/settled_metrics.py`, query:

```sql
SELECT po.prediction_id, po.event_uid, po.market, po.outcome, po.model_prob,
       po.odds_decimal, po.actual, po.clv,
       p.observed_at, COALESCE(p.event_start_at, c.start_at) AS event_start_at,
       c.league
FROM prediction_outcomes po
JOIN predictions p ON p.prediction_id = po.prediction_id
LEFT JOIN canonical_events c ON c.event_uid = po.event_uid
ORDER BY po.event_uid, po.prediction_id
```

Skip rows whose odds are missing/non-finite or whose `observed_at` / `event_start_at` cannot be parsed with `datetime.fromisoformat`; parse ISO strings and treat naive values as UTC. Build `PredictionRecord` with `league=row["league"] or "unknown"`, count non-null CLV, build `BacktestReport(..., signals=[])`, then return `metrics_all(report)` augmented with `report` (that `BacktestReport`), `settled_count`, `source`, and a `note` stating these are historical settled predictions rather than an out-of-sample backtest.

- [ ] **Step 4: Run test to verify it passes**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/analytics/test_settled_metrics.py -q`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add src/betdash/analytics/settled_metrics.py tests/analytics/test_settled_metrics.py
git commit -m "feat(analytics): report metrics from settled predictions"
```

### Task 2: Dashboard uses the settled report

**Files:**
- Modify: `src/betdash/app/dashboard.py:597-632`, `src/betdash/app/dashboard.py:1007-1046`
- Test: `tests/app/test_dashboard_backtest_lab.py`

**Interfaces:**
- Consumes: `settled_prediction_report(repo: Any) -> dict[str, Any]` from Task 1; its `report` key is a `BacktestReport` and the remaining keys are metrics.
- Produces: `Dashboard.backtest_lab()` returns `{"report": BacktestReport | None, "summary": dict[str, Any], "n_events": int, "n_results": int, "paper_only": True}`.

- [ ] **Step 1: Write failing tests**

Create `tests/app/test_dashboard_backtest_lab.py` with a fake `st` that records `caption` and `write` calls (pattern from `tests/app/test_dashboard_forecast_quality.py`):

```python
from betdash.app import dashboard


def test_backtest_lab_uses_settled_report(monkeypatch):
    calls = []
    sentinel = {"report": object(), "roi": 0.25, "settled_count": 1}

    def fake(repo):
        calls.append(repo)
        return sentinel

    monkeypatch.setattr(dashboard, "settled_prediction_report", fake)
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = object()
    got = runtime.backtest_lab()
    assert calls == [runtime.repository]
    assert got["report"] is sentinel["report"]
    assert got["summary"] == {"roi": 0.25, "settled_count": 1}


def test_render_backtest_lab_labels_settled_predictions(monkeypatch):
    st = _St()
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = object()
    monkeypatch.setattr(
        runtime,
        "backtest_lab",
        lambda: {
            "report": None,
            "summary": {"settled_count": 0, "roi": 0.0, "source": "settled_predictions_not_oof"},
            "n_events": 0,
            "n_results": 0,
            "paper_only": True,
        },
    )
    runtime._render_backtest_lab(st, px=None)
    assert any("settled predictions" in c.lower() for c in st.captions)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/app/test_dashboard_backtest_lab.py -q`
Expected: FAIL because `dashboard.settled_prediction_report` does not exist and the caption does not mention settled predictions.

- [ ] **Step 3: Implement**

Import `settled_prediction_report` at module level in `src/betdash/app/dashboard.py` and remove the now-unused `from betdash.backtest.engine import BacktestEngine` import. Replace the `_Const` / `BacktestEngine` block in `backtest_lab()` with `result = settled_prediction_report(repo)`; keep `events` and `results` only for `n_events` / `n_results`, and return `report=result["report"]`, `summary={k: v for k, v in result.items() if k != "report"}`, and `paper_only=True`. In `_render_backtest_lab`, change the caption to say the numbers come from settled predictions, are historical rather than out-of-sample, and involve no betting execution; show `summary` via `st.write` before the existing prediction table.

- [ ] **Step 4: Run test to verify it passes**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/app/test_dashboard_backtest_lab.py -q`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add src/betdash/app/dashboard.py tests/app/test_dashboard_backtest_lab.py
git commit -m "feat(dashboard): show settled prediction metrics"
```

### Task 3: Release notes

**Files:**
- Modify: `docs/RELEASE-1.0.md:38-45`

**Interfaces:**
- Consumes: report fields from Task 1.

- [ ] **Step 1: Edit the Known limitations bullet**

Replace the sentence "Metrics are honest but narrow: OOF Brier/calibration are measured; ROI and CLV remain `n/a` without closing lines." with: "Metrics are honest but narrow: OOF Brier/calibration are measured; ROI and Brier are also reported from settled predictions when available, and CLV uses closing lines. These are descriptive historical results, not out-of-sample evidence or betting advice. Flat-stake ROI is skipped when decimal odds are missing." Leave the rest of the bullet (score-engine blending, `match_winner`, set 1 default) unchanged.

- [ ] **Step 2: Run verification**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q`
Expected: PASS with 464 tests (458 baseline + 4 + 2; the docs task adds no test).

- [ ] **Step 3: Commit**

```bash
git add docs/RELEASE-1.0.md
git commit -m "docs: describe settled prediction metrics"
```
