# Backtest Lab presentation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Backtest Lab show settled-prediction metrics, warnings and empty state honestly instead of a raw dictionary.

**Architecture:** Change only `StreamlitRuntime._render_backtest_lab`. It reads the already-computed `summary` from `backtest_lab()`, branches on `settled_count`, promotes `edge_warning` to `st.warning`, and renders key metrics via `st.metric` while preserving the table, chart and caption.

**Tech Stack:** Python 3.12, pytest, Streamlit renderer (faked in tests).

**Spec:** `docs/superpowers/specs/2026-11-28-backtest-lab-presentation-design.md`

## Global Constraints

- Work in `.worktrees/impl` on branch `impl`; do not amend earlier commits.
- Python `>=3.12,<3.13`; full pytest suite must stay green.
- TDD: failing test before implementation for every task.
- No schema, adapter, `FEATURES_VERSION`, dependency or metric-computation changes.
- No GitHub push or PR.
- Commit with contextual-commits action lines.

## Review Focus

- Empty settled set with a non-`None` report must show the info message — Task 1 test `test_render_empty_state_uses_settled_count`.
- Low-sample warning must be visible as a warning, not buried in a dict — Task 1 test `test_render_surfaces_edge_warning`.
- Metrics must be readable cards and the raw summary dict must not be printed — Task 1 test `test_render_shows_metric_cards`.
- The settled-prediction table and chart must still render when rows exist — Task 1 test `test_render_keeps_prediction_table`.
- The historical/no-betting caption must remain — Task 1 existing test `test_render_backtest_lab_labels_settled_predictions`.

---

### Task 1: Honest Backtest Lab rendering

**Files:**
- Modify: `src/betdash/app/dashboard.py:985-1028`
- Test: `tests/app/test_dashboard_backtest_lab.py`

**Interfaces:**
- Consumes: `StreamlitRuntime.backtest_lab() -> dict[str, Any]` with keys `report`, `summary`, `n_events`, `n_results`, `paper_only`.
- Produces: no new production interface; renderer behavior only.

- [ ] **Step 1: Write failing tests**

Add to `tests/app/test_dashboard_backtest_lab.py`:

```python
from types import SimpleNamespace


def _report(preds=None):
    return SimpleNamespace(predictions=preds or [], clv_sample_count=0)


def _data(summary, preds=None):
    return {
        "report": _report(preds),
        "summary": summary,
        "n_events": 0,
        "n_results": 0,
        "paper_only": True,
    }
```

Extend `_St` with `warnings`, `metrics`, `subheaders` lists and matching `warning`, `metric`, `subheader` methods. Add:

```python
def test_render_empty_state_uses_settled_count(monkeypatch):
    st = _St()
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = _Repo()
    monkeypatch.setattr(
        runtime,
        "backtest_lab",
        lambda: _data({"settled_count": 0, "roi": 0.0, "edge_warning": "too few"}),
    )
    runtime._render_backtest_lab(st, px=None)
    assert any("No settled predictions" in x for x in st.infos)


def test_render_surfaces_edge_warning(monkeypatch):
    st = _St()
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = _Repo()
    monkeypatch.setattr(
        runtime,
        "backtest_lab",
        lambda: _data({"settled_count": 2, "edge_warning": "Need 30 samples"}),
    )
    runtime._render_backtest_lab(st, px=None)
    assert "Need 30 samples" in st.warnings


def test_render_shows_metric_cards(monkeypatch):
    st = _St()
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = _Repo()
    summary = {
        "settled_count": 3,
        "roi": 0.25,
        "brier": 0.2,
        "clv": 0.1,
        "hit_rate": 0.5,
    }
    monkeypatch.setattr(runtime, "backtest_lab", lambda: _data(summary))
    runtime._render_backtest_lab(st, px=None)
    labels = [label for label, _ in st.metrics]
    assert "Settled predictions" in labels
    assert "ROI (flat stake)" in labels
    assert all(value != summary for value in st.writes)


def test_render_keeps_prediction_table(monkeypatch):
    st = _St()
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = _Repo()
    pred = SimpleNamespace(
        event_uid="e1",
        market="match_winner",
        outcome="p1",
        odds_decimal=2.0,
        model_prob=0.6,
        actual=1,
        clv=None,
    )
    monkeypatch.setattr(
        runtime,
        "backtest_lab",
        lambda: _data({"settled_count": 1}, preds=[pred]),
    )
    runtime._render_backtest_lab(st, px=None)
    assert len(st.writes) >= 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/app/test_dashboard_backtest_lab.py -q`
Expected: FAIL — assertions for the empty state, warning and metric cards do not match current output.

- [ ] **Step 3: Implement the renderer**

In `src/betdash/app/dashboard.py::_render_backtest_lab`:

- After `data = self.backtest_lab()`, set `summary = data.get("summary", {})`.
- If `summary.get("settled_count", 0) == 0`, call `st.info(...)` and return before any metric/table work.
- If `summary.get("edge_warning")`, call `st.warning(str(...))`.
- Replace `st.write(summary)` with `st.metric` calls for `settled_count`, `roi`, `brier`, `clv`, `hit_rate` when present; format `roi` and `hit_rate` as percentages and `brier`/`clv` to three decimals.
- Keep the existing `st.write` for counts, the table, CLV histogram and caption.

- [ ] **Step 4: Run tests to verify they pass**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/app/test_dashboard_backtest_lab.py -q`
Expected: PASS — 6 tests in the file.

- [ ] **Step 5: Full suite**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q`
Expected: PASS — 468 tests.

- [ ] **Step 6: Commit**

```bash
git add src/betdash/app/dashboard.py tests/app/test_dashboard_backtest_lab.py \
  docs/superpowers/specs/2026-11-28-backtest-lab-presentation-design.md \
  docs/superpowers/plans/2026-11-28-backtest-lab-presentation.md
git commit -m "fix(dashboard): present settled metrics honestly"
```
