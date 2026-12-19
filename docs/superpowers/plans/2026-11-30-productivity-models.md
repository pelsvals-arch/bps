# Productivity & Model Backends Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Сделать BetDash практичным: честный edge модели против девигированного рынка, честные OOF-метрики, риск-контроль в журнале, несколько модельных бэкендов и надёжный поток данных.

**Architecture:** Сначала вводим чистый примитив edge и сохраняем provenance вероятностей в `predictions`; затем подключаем его к CLI/UI и добавляем OOF-отчёт с holdout. Модельные бэкенды изолированы в реестре, а тренер выбирает лучший по OOF. Риск и ретраиadata добавляются как последние независимые слои. Всё остаётся локальным и paper-only.

**Tech Stack:** Python 3.12+, SQLite, SQLAlchemy-free repository, scikit-learn, Streamlit, pytest, ruff; optional `catboost`/`xgboost`.

**Spec:** `docs/superpowers/specs/2026-11-30-productivity-models-design.md`

## Global Constraints

- Python `>=3.12,<3.15`; mandatory зависимости не добавляются.
- `catboost>=1.2` и новый optional extra `xgboost>=2.0` не являются обязательными; тесты не требуют их установки.
- `odds_snapshots` остаётся append-only; исторические строки не перезаписываются.
- Новые колонки добавляются inline-миграциями в `Repository._ensure_*`, как в остальном проекте.
- Все тестовые команды в этом окружении запускаются с `-o addopts=""` (pytest-cov не установлен).
- Каждая метрика показывает знаменатель; при нехватке данных — `None`/`n/a`, а не молчаливое отсутствие.
- Edge считается только против девигированного рынка с покрытием ≥2; сырой `1/odds` не является benchmark.
- `model_prob` в `predictions` остаётся блендованным; чистый выход модели хранится в `raw_model_prob`.
- Risk `kill_switch` не обходится override; только `skipped` требует явного `risk_override=True`.
- Коммиты создаются на каждой задаче.

## Review Focus

- Рынок с покрытием <2 или устаревший снимок не должен показывать числовой edge — тест `test_low_coverage_has_no_numeric_edge` и `test_stale_snapshot_has_no_numeric_edge` в Task 1.
- Старая БД без новых колонок `predictions` должна мигрировать без потери строк — тест `test_prediction_provenance_migration_preserves_rows` в Task 2.
- Блендованный `model_prob` не должен выдаваться за чистый сигнал — тест `test_signals_use_raw_model_probability` в Task 3.
- Holdout не должен обучаться на оценочных строках — тест `test_calibration_holdout_is_chronological_and_disjoint` в Task 4.
- Пустая БД не должна навсегда блокировать журнал, но настоящий kill-switch должен блокировать — тесты `test_journal_place_blocks_unknown_health_until_override` и `test_journal_place_kill_switch_is_not_overridable` в Task 8.
- Winline не должен получать четыре соединения за один poll — тест `test_generic_retry_skips_adapters_with_own_retry` в Task 9.

---

### Task 1: Edge primitive

**Files:**
- Create: `src/betdash/analytics/edge.py`
- Test: `tests/analytics/test_edge.py`

**Interfaces:**
- Consumes: none.
- Produces: `EdgeResult` (frozen slots dataclass with fields `status`, `model_prob`, `market_prob`, `model_edge`, `max_odds`, `coverage`, `freshness_sec`), `model_edge(model_prob: float | None, implied_prob: float | None, market_prob: float | None, coverage: int, observed_at: datetime | None = None, *, now: datetime | None = None, max_age_sec: float = 21600.0, min_coverage: int = 2) -> EdgeResult`. `status` literal includes `ok`, `low_coverage`, `stale`, `no_market`, `no_model`.

- [ ] **Step 1: Write the failing test**

```python
def test_model_edge_uses_devigged_market_probability():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    result = model_edge(0.62, 0.50, 0.56, 2, now, now=now, max_age_sec=3600)
    assert result.status == "ok"
    assert result.model_edge == pytest.approx(0.06)
    assert result.market_prob == pytest.approx(0.56)
    assert result.max_odds == pytest.approx(2.0)
```

Also write `test_low_coverage_has_no_numeric_edge`, `test_stale_snapshot_has_no_numeric_edge`, `test_missing_market_prob_is_no_market`, `test_missing_model_prob_is_no_model`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/analytics/test_edge.py`
Expected: FAIL with `ModuleNotFoundError: No module named 'betdash.analytics.edge'`.

- [ ] **Step 3: Implement `edge.py`**

Implement a pure function. `max_odds` is `1.0 / implied_prob` when `implied_prob` is positive and finite, else `None`. Freshness is `(now - observed_at).total_seconds()`, `None` if `observed_at` is missing. Precedence: `no_model`, `no_market`, `low_coverage`, `stale`, `ok`. `model_edge = model_prob - market_prob` only for `ok`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/analytics/test_edge.py`
Expected: PASS (5 tests).

- [ ] **Step 5: Commit**

```bash
git add src/betdash/analytics/edge.py tests/analytics/test_edge.py
git commit -m "feat: add honest model-vs-market edge primitive"
```

---

### Task 2: Persist prediction provenance

**Files:**
- Modify: `src/betdash/db/schema.sql:98-117`
- Modify: `src/betdash/db/repository.py:959-1051`
- Test: `tests/db/test_prediction_provenance.py`

**Interfaces:**
- Consumes: Repository inline migration pattern; `save_predictions(rows: list[dict[str, Any]]) -> int`.
- Produces: `predictions` columns `raw_model_prob REAL`, `market_prob REAL`, `market_coverage INTEGER`, `market_observed_at TEXT`; `save_predictions` persists keys with the same names.

- [ ] **Step 1: Write the failing test**

```python
def test_prediction_provenance_roundtrip(tmp_path):
    repo = Repository(str(tmp_path / "p.sqlite"))
    assert (
        repo.save_predictions(
            [
                {
                    "model_run_id": "r1",
                    "event_uid": "e1",
                    "market": "match_winner",
                    "outcome": "p1",
                    "model_prob": 0.58,
                    "raw_model_prob": 0.62,
                    "market_prob": 0.56,
                    "market_coverage": 2,
                    "market_observed_at": "2026-01-01T10:00:00+00:00",
                    "odds_decimal": 2.0,
                    "observed_at": "2026-01-01T11:00:00+00:00",
                }
            ]
        )
        == 1
    )
    with repo.connection() as conn:
        row = conn.execute(
            "SELECT raw_model_prob, market_prob, market_coverage, market_observed_at "
            "FROM predictions WHERE model_run_id = 'r1'"
        ).fetchone()
    assert (row["raw_model_prob"], row["market_prob"], row["market_coverage"]) == (0.62, 0.56, 2)
    assert row["market_observed_at"] == "2026-01-01T10:00:00+00:00"
```

Also write `test_prediction_provenance_migration_preserves_rows`: build a DB with the pre-change `predictions` table and one row, call `Repository(path)`, then assert the row survives and the four columns exist.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/db/test_prediction_provenance.py`
Expected: FAIL with `no such column: raw_model_prob`.

- [ ] **Step 3: Implement migration and persistence**

Add the four columns to the `predictions` DDL, add ALTER statements to `Repository._ensure_prediction_columns`, and extend the `INSERT INTO predictions` tuple with the four values (`None` when a key is absent). Do not backfill legacy rows with guesses.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/db/test_prediction_provenance.py`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add src/betdash/db/schema.sql src/betdash/db/repository.py tests/db/test_prediction_provenance.py
git commit -m "feat: persist unblended and market provenance for predictions"
```

---

### Task 3: Integrate edge into trainer, CLI and dashboard

**Files:**
- Modify: `src/betdash/models/trainer.py:1012-1081`
- Modify: `src/betdash/bets/signals.py:11-56`
- Modify: `src/betdash/app/dashboard.py:312-492`
- Modify: `src/betdash/analytics/edge.py`
- Test: `tests/bets/test_signals.py`, `tests/app/test_dashboard_model_edge.py`

**Interfaces:**
- Consumes: `EdgeResult`, `model_edge`, the four new `predictions` columns from Task 2.
- Produces: `prediction_edge_lookup(repo: Repository) -> dict[tuple[str, str, float | None, str], EdgeResult]`; `list_signals` rows gain keys `edge_status`, `market_prob`, `market_coverage`, `freshness_sec`; opportunity-feed rows gain `model_edge_%`, `edge_status`, `model_prob`.

- [ ] **Step 1: Write the failing test**

```python
def test_signals_use_raw_model_probability(tmp_path):
    repo = _repo_with_provenance(tmp_path)
    signals = list_signals(repo)
    assert signals[0]["edge_pct"] == pytest.approx(6.0)
    assert signals[0]["edge_status"] == "ok"
    assert signals[0]["market_prob"] == pytest.approx(0.56)
```

Also write `test_opportunity_feed_prefers_model_edge_when_available` asserting that a feed row contains `model_edge_%` and `edge_status`, and that `edge_%` stays as the market-only benchmark.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/bets/test_signals.py tests/app/test_dashboard_model_edge.py`
Expected: FAIL with `KeyError: 'edge_status'` (or missing lookup function).

- [ ] **Step 3: Implement integration**

In trainer, compute `raw_probs = self._market_probs(..., alpha=0.0, ...)` before the blended call and add `raw_model_prob=raw_probs[outcome]`, `market_prob`/`market_coverage` from `consensus_prob(snaps_for_market_line, outcome)`, and `market_observed_at=decision_at` to each prediction dict. In `edge.py`, add `prediction_edge_lookup` that reads newest rows with non-NULL `raw_model_prob` and builds `EdgeResult` per `(event_uid, market, line, outcome)`. In `signals.py`, select the new columns, call `model_edge` with `now` from event time or current UTC, and filter only `status == "ok"` by `min_edge`. In `opportunity_feed`, merge the lookup into `outcomes_data` and add the new keys without removing market-only fields.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/bets/test_signals.py tests/app/test_dashboard_model_edge.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/analytics/edge.py src/betdash/models/trainer.py src/betdash/bets/signals.py src/betdash/app/dashboard.py tests/bets/test_signals.py tests/app/test_dashboard_model_edge.py
git commit -m "feat: surface model edge against de-vigged market"
```

---

### Task 4: OOF performance and calibration holdout

**Files:**
- Create: `src/betdash/analytics/oof_performance.py`
- Test: `tests/analytics/test_oof_performance.py`

**Interfaces:**
- Consumes: `fit_blend_alpha`, `fit_isotonic`, `predict_isotonic`, `calibration_report`, `apply_blend` from `analytics/calibration.py`; `walk_forward_windows` from `models/trainer_helpers.py` for backend comparison in Task 6.
- Produces: `split_oof_holdout(rows: Sequence[dict[str, Any]], holdout_frac: float = 0.2) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]`; `oof_performance_report(rows: Sequence[dict[str, Any]], data_version: str | None = None, model_version: str | None = None) -> dict[str, Any]`; `calibration_holdout_metrics(rows: Sequence[dict[str, Any]], holdout_frac: float = 0.2) -> dict[str, Any]`.

- [ ] **Step 1: Write the failing test**

```python
def test_oof_performance_report_reports_denominators_and_model_advantage():
    rows = [
        {
            "model_prob": 0.65,
            "market_prob": 0.55,
            "actual": 1,
            "odds": 2.0,
            "clv": 0.02,
            "coverage": 2,
            "event_uid": "e1",
            "market": "match_winner",
            "line": None,
            "observed_at": "2026-01-01T10:00:00+00:00",
        },
        {
            "model_prob": 0.35,
            "market_prob": 0.45,
            "actual": 0,
            "odds": 2.0,
            "clv": -0.01,
            "coverage": 2,
            "event_uid": "e2",
            "market": "match_winner",
            "line": None,
            "observed_at": "2026-01-02T10:00:00+00:00",
        },
    ]
    report = oof_performance_report(rows, "data-1", "model-1")
    assert report["denominator"] == 2
    assert report["delta_log_loss"] > 0
    assert report["data_version"] == "data-1"
    assert report["model_version"] == "model-1"
```

Also write `test_split_oof_holdout_is_chronological_and_disjoint`, `test_missing_closing_rows_exclude_clv_but_keep_roi`, and `test_calibration_holdout_is_chronological_and_disjoint` (train rows must be earlier than holdout rows; no object identity overlap).

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/analytics/test_oof_performance.py`
Expected: FAIL with `ModuleNotFoundError: No module named 'betdash.analytics.oof_performance'`.

- [ ] **Step 3: Implement the report**

Use `delta_log_loss = market_log_loss - model_log_loss` (positive means model better). `roi` = `sum(pnl) / stake_count` where `pnl = odds - 1` on win and `-1` on loss, only for rows with `odds > 1`, `coverage >= 2`, and known `actual`. `clv` averages only non-NULL `clv`. `max_drawdown` uses cumulative PnL equity. `split_oof_holdout` sorts by `observed_at` and keeps the last `holdout_frac` as holdout. `calibration_holdout_metrics` fits alpha and isotonic on train, evaluates both on holdout, and returns `holdout_log_loss`, `holdout_brier`, `holdout_blend_log_loss`, `holdout_denominator`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/analytics/test_oof_performance.py`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add src/betdash/analytics/oof_performance.py tests/analytics/test_oof_performance.py
git commit -m "feat: add OOF performance report with calibration holdout"
```

---

### Task 5: Wire honest metrics into trainer and dashboard

**Files:**
- Modify: `src/betdash/models/trainer.py:751-881`
- Modify: `src/betdash/app/dashboard.py:1059-1290`
- Test: `tests/models/test_productivity_metrics.py`, `tests/app/test_dashboard_productivity_metrics.py`

**Interfaces:**
- Consumes: `oof_performance_report`, `calibration_holdout_metrics`, `segment_calibration_report` from Task 4 and existing code.
- Produces: trainer metrics keys `oof_roi`, `oof_clv`, `oof_max_drawdown`, `oof_delta_log_loss`, `oof_denominator`, `holdout_log_loss`, `holdout_brier`, `holdout_denominator`, `data_version`, `model_backend`; dashboard shows them and segment calibration.

- [ ] **Step 1: Write the failing test**

```python
def test_trainer_metrics_include_oof_performance_keys():
    trainer = _trainer_with_oof_rows()
    metrics = trainer._build_metrics([], [], {"folds": []}, oof_rows=_OOF_ROWS)
    for key in (
        "oof_roi",
        "oof_clv",
        "oof_max_drawdown",
        "oof_delta_log_loss",
        "oof_denominator",
        "holdout_log_loss",
        "data_version",
    ):
        assert key in metrics
```

Also write `test_model_diagnostics_render_holdout_and_segments` asserting that rendered text contains `holdout` and a segment name.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/models/test_productivity_metrics.py tests/app/test_dashboard_productivity_metrics.py`
Expected: FAIL with `KeyError: 'oof_roi'`.

- [ ] **Step 3: Implement wiring**

In `_build_metrics`, map each OOF triple to the report-row schema from Task 4 (`market="match_winner"`, `line=None`, `market_prob=row["market_p1"]`, `coverage=row["market_coverage"]`, `odds=row["offered_odds"]`), compute `data_version` as short SHA-256 of sorted OOF keys and `model_version` as `FEATURES_VERSION:<backend>:<run-id-prefix>`, then merge the report and holdout metrics into the existing metrics dict. Keep legacy keys untouched. In `_render_model_diagnostics`, display the new keys with denominators and add a segment-calibration table from `segment_calibration_report`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/models/test_productivity_metrics.py tests/app/test_dashboard_productivity_metrics.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/trainer.py src/betdash/app/dashboard.py tests/models/test_productivity_metrics.py tests/app/test_dashboard_productivity_metrics.py
git commit -m "feat: show honest OOF metrics and segment calibration"
```

---

### Task 6: Model backend registry

**Files:**
- Create: `src/betdash/models/estimators.py`
- Modify: `src/betdash/config.py:31-39`
- Modify: `pyproject.toml:31-41`
- Test: `tests/models/test_estimators.py`

**Interfaces:**
- Consumes: `walk_forward_windows` from `models/trainer_helpers.py`.
- Produces: `BackendName = Literal["logreg", "hist_gb", "catboost", "xgboost"]`; `available_backends() -> list[BackendName]`; `fit_backend(name: BackendName, X: list[list[float]], y: list[int]) -> Any`; `predict_backend(model: Any, vector: list[float]) -> float`; `compare_backends(rows: list[dict[str, Any]], names: list[BackendName], window: int = 5) -> dict[str, dict[str, float]]`; `Settings.model_backend: str = "auto"`.

- [ ] **Step 1: Write the failing test**

```python
def test_available_backends_always_contains_builtin_backends():
    names = available_backends()
    assert "logreg" in names
    assert "hist_gb" in names


def test_fit_predict_hist_gb_returns_probability():
    model = fit_backend("hist_gb", [[0.0], [1.0], [2.0], [3.0]], [0, 0, 1, 1])
    assert 0.0 < predict_backend(model, [3.0]) <= 1.0
```

Also write `test_compare_backends_reports_n_and_log_loss` asserting keys contain `n` and `log_loss` for both built-in backends.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/models/test_estimators.py`
Expected: FAIL with `ModuleNotFoundError: No module named 'betdash.models.estimators'`.

- [ ] **Step 3: Implement registry**

`logreg` uses `LogisticRegression(max_iter=500)`. `hist_gb` uses `HistGradientBoostingClassifier` with small `max_iter=30` and `max_leaf_nodes=7`. `catboost`/`xgboost` are imported only if `available_backends` reports them; use single-digit trees/iterations and `eval_metric="logloss"`. For a single class, return `{"type": "constant", "p": mean(y)}`. `compare_backends` sorts rows by `event_start_at` or `observed_at`, uses `walk_forward_windows(rows, window, timedelta(0), ...)`, and returns Brier/log-loss/n per backend. Add `model_backend` to `Settings` and the optional `xgboost` extra to `pyproject.toml`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/models/test_estimators.py`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/estimators.py src/betdash/config.py pyproject.toml tests/models/test_estimators.py
git commit -m "feat: add model backend registry with builtin boosting"
```

---

### Task 7: Trainer selects backend by OOF

**Files:**
- Modify: `src/betdash/models/trainer.py:483-534,751-881`
- Test: `tests/models/test_backend_selection.py`

**Interfaces:**
- Consumes: registry from Task 6.
- Produces: `Trainer._fit_model` returns `{"type": BackendName, "model": Any, "features": list[str]}`; metrics include `model_backend` and `backend_comparison`.

- [ ] **Step 1: Write the failing test**

```python
def test_trainer_uses_configured_hist_gb_backend():
    trainer = Trainer(repo, Settings(model_backend="hist_gb"))
    fitted = trainer._fit_model(
        [
            {"features": {"elo_p1": 0.1}, "actual": 0},
            {"features": {"elo_p1": 0.9}, "actual": 1},
            {"features": {"elo_p1": 0.2}, "actual": 0},
            {"features": {"elo_p1": 0.8}, "actual": 1},
        ]
    )
    assert fitted["type"] == "hist_gb"
```

Also write `test_trainer_records_backend_comparison` asserting `metrics["backend_comparison"]` contains at least `logreg`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/models/test_backend_selection.py`
Expected: FAIL with `AssertionError` (type is `logreg`).

- [ ] **Step 3: Implement selection**

Replace the direct `LogisticRegression`/`CatBoostClassifier` construction in `_fit_model` with `fit_backend`. For `model_backend="auto"`, call `compare_backends` on the training rows with available backends and choose the lowest finite `log_loss`; fall back to `hist_gb`, then `logreg`. Preserve `enable_catboost=True` as a forced catboost request. Extend `_predict_with_model` to accept all registry types. Store `backend_comparison` in metrics.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/models/test_backend_selection.py`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/trainer.py tests/models/test_backend_selection.py
git commit -m "feat: select model backend by out-of-fold loss"
```

---

### Task 8: Risk control in BetJournal

**Files:**
- Modify: `src/betdash/db/schema.sql:465-484`
- Modify: `src/betdash/db/repository.py`
- Modify: `src/betdash/bets/journal.py:49-123`
- Create: `src/betdash/bets/errors.py`
- Test: `tests/bets/test_journal_risk.py`

**Interfaces:**
- Consumes: `RiskEngine.evaluate`, `ExposureState`, `Repository.adapter_status()`.
- Produces: `RiskBlocked` exception; `BetJournal.place(..., risk_override: bool = False)`; `bets.risk_status`, `bets.risk_reasons` columns.

- [ ] **Step 1: Write the failing test**

```python
def test_journal_place_blocks_unknown_health_until_override(tmp_path):
    journal, repo = _journal_with_prediction(tmp_path)
    with pytest.raises(RiskBlocked):
        journal.place("p1", stake=1.0, odds_taken=2.0)
    bet = journal.place("p1", stake=1.0, odds_taken=2.0, risk_override=True)
    assert bet["risk_status"] == "skipped"
```

Also write `test_journal_place_records_allowed_risk_decision` and `test_journal_place_kill_switch_is_not_overridable`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/bets/test_journal_risk.py`
Expected: FAIL with `ModuleNotFoundError: No module named 'betdash.bets.errors'`.

- [ ] **Step 3: Implement risk enforcement**

Add nullable `risk_status`/`risk_reasons` to `bets` DDL and an inline `Repository._ensure_bet_risk_columns`. In `BetJournal.place`, build `ExposureState` from open bets and settled daily PnL, pass `repo.adapter_status()` to `RiskEngine.evaluate`, and downgrade only `kill_switch` with sole reason `kill_switch_adapter_health_unknown` to `skipped`. Raise `RiskBlocked` for `kill_switch` always; for `skipped`, raise unless `risk_override=True`, appending the reason to `notes`. Persist decision fields in the bet INSERT.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/bets/test_journal_risk.py`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add src/betdash/db/schema.sql src/betdash/db/repository.py src/betdash/bets/errors.py src/betdash/bets/journal.py tests/bets/test_journal_risk.py
git commit -m "feat: enforce paper risk decisions in bet journal"
```

---

### Task 9: Shared retry without double-Winline

**Files:**
- Create: `src/betdash/ingest/backoff.py`
- Modify: `src/betdash/adapters/winline.py`
- Modify: `src/betdash/ingest/collector.py:245-260`
- Test: `tests/ingest/test_collector_retry.py`

**Interfaces:**
- Consumes: existing `reconnect_delay(error_count, base=1.0, cap=60.0)`.
- Produces: `reconnect_delay` re-exported from `ingest/backoff.py`; `WinlineAdapter.handles_own_retry = True`; `Collector._fetch_all_adapters` retries up to two extra attempts for adapters without that flag.

- [ ] **Step 1: Write the failing test**

```python
class FakeAdapter:
    def __init__(self):
        self.calls = 0

    def fetch_snapshot(self):
        self.calls += 1
        if self.calls < 3:
            return []
        return [_raw_odd()]

    @property
    def name(self):
        return "fake"


def test_collector_retries_empty_snapshot():
    adapter = FakeAdapter()
    collector = _collector([adapter])
    assert collector.poll_once() == 1
    assert adapter.calls == 3
```

Also write `test_generic_retry_skips_adapters_with_own_retry` asserting exactly one call when the adapter has `handles_own_retry = True`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/ingest/test_collector_retry.py`
Expected: FAIL with `assert 1 == 3`.

- [ ] **Step 3: Implement retry**

Move `reconnect_delay` into `ingest/backoff.py` and import it in `winline.py` so the old import path still works. In `_fetch_all_adapters`, wrap each adapter fetch in `_fetch_with_retry`: on exception or empty result, sleep `min(5.0, reconnect_delay(error_count or attempt))` and retry up to two extra times; return the last result and a reason (`retry_exhausted`, original exception string). Skip all retries when `getattr(adapter, "handles_own_retry", False)` is true. Keep `time.sleep` injectable via a module-level `_sleep` alias for tests.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/ingest/test_collector_retry.py tests/adapters/test_winline_reconnect.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/ingest/backoff.py src/betdash/adapters/winline.py src/betdash/ingest/collector.py tests/ingest/test_collector_retry.py
git commit -m "feat: add bounded adapter retries without double Winline backoff"
```

---

### Task 10: Line-market report and dashboard wiring

**Files:**
- Modify: `src/betdash/tennis/evaluation.py:98-119`
- Modify: `src/betdash/app/dashboard.py:1059-1290`
- Test: `tests/tennis/test_line_market_report.py`

**Interfaces:**
- Consumes: `EvaluationPair`, `evaluation_report`, `segment_calibration_report`.
- Produces: `line_market_report(pairs: Sequence[EvaluationPair]) -> dict[str, dict[str, Any]]` keyed by `f"{market}:{line}"`, each with `denominator`, `result_brier`, `result_log_loss`, `market_brier`, `delta_log_loss`, `data_version`, `model_version`.

- [ ] **Step 1: Write the failing test**

```python
def test_line_market_report_groups_by_market_and_line():
    pairs = [
        {
            "market": "total_games",
            "line": 22.5,
            "distribution": {},
            "actual": 1,
            "market_probability": 0.5,
            "market_odds": 2.0,
            "observed_at": "2026-01-01T10:00:00+00:00",
        },
        {
            "market": "game_handicap",
            "line": -1.5,
            "distribution": {},
            "actual": 0,
            "market_probability": 0.4,
            "market_odds": 2.5,
            "observed_at": "2026-01-02T10:00:00+00:00",
        },
    ]
    report = line_market_report(pairs, "data-1", "model-1")
    assert report["total_games:22.5"]["denominator"] == 1
    assert report["game_handicap:-1.5"]["denominator"] == 1
    assert report["total_games:22.5"]["data_version"] == "data-1"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/tennis/test_line_market_report.py`
Expected: FAIL with `ImportError: cannot import name 'line_market_report'`.

- [ ] **Step 3: Implement report and display**

Group pairs by `market` and `line`, reuse `evaluation_report` per group, add `market_brier`/`delta_log_loss` from `market_probability`/`market_odds` where present, and always include a denominator. In `_render_model_diagnostics`, show the line-market table with `n/a` for empty metrics.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/tennis/test_line_market_report.py tests/app/test_dashboard_productivity_metrics.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/tennis/evaluation.py src/betdash/app/dashboard.py tests/tennis/test_line_market_report.py
git commit -m "feat: report line-market quality with denominators"
```

---

## Self-Review

- Spec-goal coverage: Task 1–3 cover honest edge; Task 4–5 and Task 10 cover metrics/versions/line markets; Task 6–7 cover model backends; Task 8 covers risk; Task 9 covers data retries; holdout is in Task 4.
- Type/name consistency: `EdgeResult`, `model_edge`, `prediction_edge_lookup`, `oof_performance_report`, `calibration_holdout_metrics`, `BackendName`, `fit_backend`, `predict_backend`, `compare_backends`, `RiskBlocked`, `line_market_report` use the same names in producing and consuming tasks.
- Review Focus: each of the six lines has a test in the owning task.
- Proportion: code blocks appear only in test steps and exact signature lines; implementation bodies stay in the executor's hands.
