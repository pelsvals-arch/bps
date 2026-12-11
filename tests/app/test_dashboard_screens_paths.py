"""Rendering-screen paths of the Streamlit dashboard without a real server."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from betdash.app import dashboard


class _Column:
    def __init__(self, st):
        self.st = st

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def metric(self, label, value, *args, **kwargs):
        self.st.metrics.append((str(label), value))

    def slider(self, label, min_value, max_value, value, *args, **kwargs):
        return value

    def number_input(self, label, value=0, *args, **kwargs):
        return value


class _St:
    def __init__(
        self,
        selectbox_values=None,
        checkbox=False,
        button=False,
        uploader=None,
        session_state=None,
    ):
        self.selectbox_values = list(selectbox_values or [])
        self._checkbox = checkbox
        self._button = button
        self._uploader = uploader
        self.session_state = {} if session_state is None else session_state
        self.metrics = []
        self.dataframes = []
        self.charts = []
        self.infos = []
        self.warnings = []
        self.errors = []
        self.successes = []
        self.subheaders = []
        self.captions = []
        self.writes = []
        self.jsons = []

    def header(self, *args, **kwargs):
        pass

    def caption(self, text, *args, **kwargs):
        self.captions.append(str(text))

    def info(self, text, *args, **kwargs):
        self.infos.append(str(text))

    def warning(self, text, *args, **kwargs):
        self.warnings.append(str(text))

    def error(self, text, *args, **kwargs):
        self.errors.append(str(text))

    def success(self, text, *args, **kwargs):
        self.successes.append(str(text))

    def metric(self, label, value, *args, **kwargs):
        self.metrics.append((str(label), value))

    def subheader(self, text, *args, **kwargs):
        self.subheaders.append(str(text))

    def dataframe(self, df, *args, **kwargs):
        self.dataframes.append(df)

    def plotly_chart(self, fig, *args, **kwargs):
        self.charts.append(fig)

    def json(self, payload, *args, **kwargs):
        self.jsons.append(payload)

    def write(self, *args, **kwargs):
        self.writes.append(args[0] if len(args) == 1 else args)

    def columns(self, n=1):
        return [_Column(self) for _ in range(n)]

    def selectbox(self, label, options, *args, **kwargs):
        value = self.selectbox_values.pop(0)
        return options[0] if value is None else value

    def checkbox(self, *args, **kwargs):
        return self._checkbox

    def number_input(self, label, value=0, *args, **kwargs):
        return value

    def slider(self, label, min_value, max_value, value, *args, **kwargs):
        return value

    def expander(self, *args, **kwargs):
        return _Column(self)

    def file_uploader(self, *args, **kwargs):
        return self._uploader

    def button(self, *args, **kwargs):
        return self._button


class _Fig:
    def add_shape(self, **kwargs):
        return self

    def update_layout(self, **kwargs):
        return self


class _Px:
    def __init__(self):
        self.lines = []
        self.bars = []
        self.histograms = []

    def line(self, *args, **kwargs):
        self.lines.append((args, kwargs))
        return _Fig()

    def bar(self, *args, **kwargs):
        self.bars.append((args, kwargs))
        return _Fig()

    def histogram(self, *args, **kwargs):
        self.histograms.append((args, kwargs))
        return _Fig()


def _runtime():
    return object.__new__(dashboard.StreamlitRuntime)


# ---------------------------------------------------------------------------
# Prediction accuracy


def test_prediction_accuracy_without_repository():
    runtime = _runtime()
    runtime.repository = None
    st = _St()

    runtime._render_prediction_accuracy(st, px=None)

    assert st.infos == ["Repository is not configured."]


def test_prediction_accuracy_with_empty_outcomes(monkeypatch):
    runtime = _runtime()
    runtime.repository = object()
    monkeypatch.setattr(dashboard, "forecast_quality_report", lambda repo: {"n_settled": 2})
    monkeypatch.setattr(dashboard, "prediction_outcomes", lambda repo: [])
    st = _St()

    runtime._render_prediction_accuracy(st, px=None)

    assert st.infos == ["Settled prediction outcomes are not available yet."]


def test_prediction_accuracy_renders_market_log_loss(monkeypatch):
    runtime = _runtime()
    runtime.repository = object()
    monkeypatch.setattr(
        dashboard,
        "forecast_quality_report",
        lambda repo: {
            "n_settled": 1,
            "warning": "historical only",
            "market": {"n": 2, "log_loss_market": 0.62, "log_loss_model": 0.51},
        },
    )
    monkeypatch.setattr(
        dashboard,
        "prediction_outcomes",
        lambda repo: [
            {
                "event_uid": "e1",
                "outcome": "p1",
                "model_prob": 0.6,
                "actual": 1,
                "brier": 0.16,
                "log_loss": 0.51,
                "settled_at": "2026-12-01T00:00:00+00:00",
            }
        ],
    )
    runtime.clv_summary = lambda: {"overall": {}, "by_market": {}, "by_odds_bucket": {}}
    st = _St()

    runtime._render_prediction_accuracy(st, px=None)

    labels = [label for label, _ in st.metrics]
    assert "Market log-loss" in labels
    assert "Model log-loss" in labels
    assert st.dataframes


# ---------------------------------------------------------------------------
# Live scoreboard


def test_live_scoreboard_without_rows(monkeypatch):
    monkeypatch.setattr(dashboard, "fetch_live_events_cached", lambda sport: [])
    st = _St()

    _runtime()._render_live_scoreboard(st, px=None)

    assert st.infos == ["Live-матчи сейчас недоступны или сервис не отвечает."]
    assert st.dataframes == []


def test_live_scoreboard_handles_stale_and_malformed_rows(monkeypatch):
    rows = [
        {
            "_stale": True,
            "start_at": "2026-12-08T10:00:00+00:00",
            "score": "not-a-dict",
            "market_states": "not-a-list",
            "home": "H",
            "away": "A",
        },
        {
            "start_at": "2026-12-08T11:00:00+00:00",
            "score": {"sets": {"home": 1}},
            "market_states": [None, {"market": "total_games", "state": "10"}],
            "home": "H",
            "away": "A",
        },
    ]
    monkeypatch.setattr(dashboard, "fetch_live_events_cached", lambda sport: rows)
    st = _St()

    _runtime()._render_live_scoreboard(st, px=None)

    assert any("устаревшие" in warning for warning in st.warnings)
    frame = st.dataframes[0]
    assert frame.iloc[0]["score_summary"] == ""
    assert frame.iloc[0]["market_states"] == ""
    assert frame.iloc[1]["market_states"] == "total_games: 10"


# ---------------------------------------------------------------------------
# Opportunity feed


def test_opportunity_feed_without_rows(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "opportunity_feed", lambda: [])
    st = _St()

    runtime._render_opportunity_feed(st, px=None)

    assert st.infos == ["No snapshots yet. Collector will populate this feed."]


def test_opportunity_feed_chart_falls_back_without_offer_column(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(
        runtime,
        "opportunity_feed",
        lambda: [
            {
                "sport": "tennis",
                "event": "A",
                "market": "match_winner",
                "line": None,
                "pick_outcome": "p1",
                "pick_best_odds": 2.0,
                "coverage_books": 2,
                "edge_%": 4.0,
                "signal": "value",
            }
        ],
    )
    st = _St()
    px = _Px()

    runtime._render_opportunity_feed(st, px)

    labels = list(px.bars[0][0][0]["label"])
    assert labels == ["A / match_winner  / p1"]


# ---------------------------------------------------------------------------
# Market depth


def test_market_depth_without_rows(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "market_depth", lambda: [])
    st = _St()

    runtime._render_market_depth(st, px=None)

    assert st.infos == ["No market depth available yet."]


def _depth_rows():
    return [
        {
            "event": "A",
            "market": "match_winner",
            "line": 22.5,
            "best_outcome": "p1",
            "best_odds": 2.0,
            "best_bookmaker": "pari",
            "coverage_books": 2,
            "best_odds_by_outcome": "p1: 2.00",
            "start_at": "2026-12-08T10:00:00+00:00",
            "observed_at": "2026-12-08T09:00:00+00:00",
        },
        {
            "event": "B",
            "market": "total_games",
            "line": "abc",
            "best_outcome": "over",
            "best_odds": 1.9,
            "best_bookmaker": "fonbet",
            "coverage_books": 1,
            "best_odds_by_outcome": "over: 1.90",
            "start_at": "2026-12-08T11:00:00+00:00",
            "observed_at": "2026-12-08T10:00:00+00:00",
        },
    ]


def test_market_depth_filters_event_market_and_numeric_line(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "market_depth", _depth_rows)
    st = _St(selectbox_values=["A", "match_winner", "22.5"])

    runtime._render_market_depth(st, px=None)

    frame = st.dataframes[0]
    assert list(frame["event"]) == ["A"]
    assert list(frame["market"]) == ["match_winner"]


def test_market_depth_falls_back_to_string_line_compare(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "market_depth", _depth_rows)
    st = _St(selectbox_values=["B", "total_games", "abc"])

    runtime._render_market_depth(st, px=None)

    frame = st.dataframes[0]
    assert list(frame["event"]) == ["B"]
    assert list(frame["line"]) == ["abc"]


def test_market_depth_keeps_all_values_when_filters_are_all(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "market_depth", _depth_rows)
    st = _St(selectbox_values=["A", "all", "all"])

    runtime._render_market_depth(st, px=None)

    frame = st.dataframes[0]
    assert list(frame["event"]) == ["A"]
    assert len(frame) == 1


# ---------------------------------------------------------------------------
# Score markets


def test_score_markets_without_repository():
    runtime = _runtime()
    runtime.repository = None
    st = _St()

    runtime._render_score_markets(st, px=None)

    assert st.infos == ["Repository is not configured."]


def test_score_markets_without_distributions():
    runtime = _runtime()
    runtime.repository = SimpleNamespace(score_distributions=lambda model_run_id=None: [])
    st = _St()

    runtime._render_score_markets(st, px=None)

    assert st.infos == ["Score distributions are not available yet. Run the trainer first."]


def test_score_markets_reads_only_the_newest_model_run(monkeypatch):
    runtime = _runtime()
    seen = {}

    def _score_distributions(model_run_id=None):
        seen["model_run_id"] = model_run_id
        return []

    runtime.repository = SimpleNamespace(
        model_runs=lambda limit=1: [{"run_id": "run-newest"}],
        score_distributions=_score_distributions,
    )
    st = _St()

    runtime._render_score_markets(st, px=None)

    assert seen["model_run_id"] == "run-newest"


def test_score_markets_without_fresh_quotes(monkeypatch):
    runtime = _runtime()
    runtime.repository = SimpleNamespace(
        score_distributions=lambda model_run_id=None: [{"event_uid": "e1", "provider": "blend"}],
        last_snapshots=lambda uid: [],
    )
    monkeypatch.setattr(dashboard, "score_market_rows", lambda *args: [])
    st = _St(selectbox_values=["blend"])

    runtime._render_score_markets(st, px=None)

    assert st.infos == ["No fresh market quotes for stored score distributions."]


def _score_row(value_ev):
    return {
        "event_uid": "e1",
        "market": "match_winner",
        "market_canonical": "match_winner",
        "line": None,
        "outcome": "p1",
        "model_prob": 0.6,
        "best_odds": 2.0,
        "bookmaker": "pari",
        "market_prob": 0.5 if value_ev is not None else None,
        "value_ev": value_ev,
    }


def test_score_markets_drops_empty_value_columns(monkeypatch):
    runtime = _runtime()
    runtime.repository = SimpleNamespace(
        score_distributions=lambda model_run_id=None: [{"event_uid": "e1", "provider": "blend"}],
        last_snapshots=lambda uid: [],
    )
    monkeypatch.setattr(dashboard, "score_market_rows", lambda *args: [_score_row(None)])
    st = _St(selectbox_values=["blend"])

    runtime._render_score_markets(st, px=None)

    frame = st.dataframes[0]
    assert "market_prob" not in frame.columns
    assert "value_ev" not in frame.columns


def test_score_markets_keeps_value_columns_when_available(monkeypatch):
    runtime = _runtime()
    runtime.repository = SimpleNamespace(
        score_distributions=lambda model_run_id=None: [
            {"event_uid": "e1", "provider": "empirical"}
        ],
        last_snapshots=lambda uid: [],
    )
    monkeypatch.setattr(dashboard, "score_market_rows", lambda *args: [_score_row(0.2)])
    st = _St(selectbox_values=["empirical"])

    runtime._render_score_markets(st, px=None)

    frame = st.dataframes[0]
    assert "market_prob" in frame.columns
    assert "value_ev" in frame.columns


# ---------------------------------------------------------------------------
# Model diagnostics


def _prediction_row(**overrides):
    row = {
        "event": "A",
        "sport": "tennis",
        "league": "ATP",
        "event_start_at": "2026-12-09T10:00:00+00:00",
        "market": "match_winner",
        "outcome": "p1",
        "model_prob_%": 60.0,
        "odds_decimal": 2.0,
        "reasons": ["fast court"],
        "observed_at": "2026-12-08T09:00:00+00:00",
        "event_uid": "e1",
    }
    row.update(overrides)
    return row


def test_model_diagnostics_renders_predictions_and_ties(monkeypatch):
    runtime = _runtime()
    runtime.model_diagnostics = lambda: {
        "training": {"started": False},
        "predictions": [
            _prediction_row(),
            _prediction_row(outcome="p2", **{"model_prob_%": 55.0}, reasons="slow serve"),
            _prediction_row(
                event_uid="e2",
                event="B",
                sport="football",
                **{"model_prob_%": 90.0},
            ),
            _prediction_row(event_uid="e3", event="C", event_start_at=None),
        ],
        "runs": [],
    }
    st = _St()

    runtime._render_model_diagnostics(st, px=None)

    assert len(st.dataframes) == 2
    top = st.dataframes[0]
    assert "pick" in top.columns
    assert "аргументы" in top.columns
    assert top.iloc[0]["аргументы"] == "fast court"
    assert st.infos == ["No model runs yet."]


def test_model_diagnostics_maps_all_start_statuses(monkeypatch):
    now = datetime.now(timezone.utc)
    runtime = _runtime()

    def starts_in(minutes):
        return (now + timedelta(minutes=minutes)).isoformat()

    runtime.model_diagnostics = lambda: {
        "training": {},
        "predictions": [
            _prediction_row(event_uid="e1", event_start_at=starts_in(-5)),
            _prediction_row(event_uid="e2", event_start_at=starts_in(30)),
            _prediction_row(event_uid="e3", event_start_at=starts_in(180)),
            _prediction_row(event_uid="e4", event_start_at=starts_in(600)),
            _prediction_row(event_uid="e5", event_start_at=starts_in(3000)),
            _prediction_row(event_uid="e6", reasons=None),
        ],
        "runs": [],
    }
    st = _St()

    runtime._render_model_diagnostics(st, px=None)

    statuses = set(st.dataframes[0]["status"])
    assert {"live/recent", "soon_1h", "soon_6h", "today_24h", "later"} <= statuses
    assert "" in set(st.dataframes[0]["аргументы"])


def test_model_diagnostics_renders_raw_table_without_required_columns():
    runtime = _runtime()
    runtime.model_diagnostics = lambda: {
        "training": {},
        "predictions": [{"event": "A"}],
        "runs": [],
    }
    st = _St()

    runtime._render_model_diagnostics(st, px=None)

    assert len(st.dataframes) == 1
    assert st.infos == ["No model runs yet."]


def test_model_diagnostics_empty_predictions_and_runs():
    runtime = _runtime()
    runtime.model_diagnostics = lambda: {"training": {}, "predictions": [], "runs": []}
    st = _St()

    runtime._render_model_diagnostics(st, px=None)

    assert len(st.infos) == 2
    assert st.dataframes == []


def _full_metrics():
    markets = {
        "total_games": {"log_loss": 0.61},
        "total_sets": {"log_loss": 0.62},
        "game_handicap": {"log_loss": 0.63},
        "set_handicap": {"log_loss": 0.64},
        "set1_game_handicap": {"log_loss": 0.65},
        "set2_game_handicap": {"log_loss": 0.66},
    }
    return {
        "samples": 100,
        "new_samples": 10,
        "walk_forward": {"accuracy": 0.7, "predictions": 50},
        "oof_brier": 0.2,
        "oof_log_loss": 0.4,
        "oof_hit_rate": 0.6,
        "blend_alpha": 0.3,
        "roi": 0.1,
        "max_drawdown": -0.2,
        "clv": 0.01,
        "bad_actual": 2,
        "edge_report_allowed": True,
        "oof_samples": 90,
        "oof_denominator": 80,
        "oof_roi": 0.05,
        "oof_clv": 0.02,
        "oof_max_drawdown": -0.1,
        "oof_delta_log_loss": 0.03,
        "data_version": "d1",
        "model_version": "m1",
        "model_backend": "sklearn",
        "backend_comparison": {
            "sklearn": {
                "simulation": {
                    "engines": {
                        "markov": {
                            "samples": 10,
                            "winner": {"brier": 0.2, "log_loss": 0.4},
                            "score": {"log_loss": 0.5},
                            "markets": markets,
                        }
                    }
                }
            }
        },
        "backend_simulation_config": {"simulations": 100, "seed": 7},
        "backend_simulation_summary": {
            "brier": {"backend": "sklearn", "engine": "markov", "value": 0.2},
            "skipped": "not-a-dict",
        },
        "settled_prediction_feedback": {
            "n_settled": 5,
            "model_brier": 0.2,
            "model_log_loss": 0.5,
            "market_log_loss": 0.6,
            "delta_log_loss": 0.1,
            "warning": "small sample",
        },
        "holdout_log_loss": 0.5,
        "holdout_brier": 0.25,
        "holdout_denominator": 20,
        "edge_warning": "edge low",
        "calibration_bins": [
            {"avg_pred": 0.1, "avg_actual": 0.15, "count": 5, "bin_lo": 0.0, "bin_hi": 0.2}
        ],
        "profit_by_market": {"match_winner": 1.2, "total_games": -0.4},
    }


def test_model_diagnostics_renders_full_metrics_sections(monkeypatch):
    runtime = _runtime()
    metrics = _full_metrics()
    runtime.model_diagnostics = lambda: {
        "training": {},
        "predictions": [],
        "runs": [{"run_id": "r1", "created_at": "2026-12-01", "metrics": metrics}],
        "evaluation_pairs": [],
    }
    monkeypatch.setattr(
        dashboard,
        "segment_calibration_report",
        lambda pairs, key, **kwargs: {"ATP": {"denominator": 2, "result_brier": 0.2}},
    )
    monkeypatch.setattr(
        dashboard,
        "line_market_report",
        lambda pairs, **kwargs: {"total_games:22.5": {"denominator": 2, "result_brier": 0.2}},
    )
    st = _St()
    px = _Px()

    runtime._render_model_diagnostics(st, px)

    assert "Сравнение бэкендов: симуляция матча" in st.subheaders
    assert "Сверка прогнозов с реальными результатами" in st.subheaders
    assert "Калибровка (предсказанная vs фактическая вероятность)" in st.subheaders
    assert "Profit by market (sim, units)" in st.subheaders
    assert "Калибровка по сегментам" in st.subheaders
    assert "Качество линий (по рынку и линии)" in st.subheaders
    assert any("edge low" in warning for warning in st.warnings)
    assert any("small sample" in warning for warning in st.warnings)
    assert any("bad_actual=2" in warning for warning in st.warnings)
    assert len(px.lines) == 2  # calibration curve + walk-forward accuracy
    assert len(px.bars) == 1  # profit by market


def test_model_diagnostics_survives_segment_and_line_report_errors(monkeypatch):
    runtime = _runtime()
    runtime.model_diagnostics = lambda: {
        "training": {},
        "predictions": [],
        "runs": [{"run_id": "r1", "created_at": "2026-12-01", "metrics": {}}],
        "evaluation_pairs": [],
    }

    def broken(*args, **kwargs):
        raise RuntimeError("report failed")

    monkeypatch.setattr(dashboard, "segment_calibration_report", broken)
    monkeypatch.setattr(dashboard, "line_market_report", broken)
    st = _St()

    runtime._render_model_diagnostics(st, _Px())

    assert "Калибровка по сегментам" not in st.subheaders
    assert "Качество линий (по рынку и линии)" not in st.subheaders


# ---------------------------------------------------------------------------
# Backtest lab label fallback


def test_backtest_lab_labels_fall_back_when_events_fail(monkeypatch):
    runtime = _runtime()
    runtime.repository = SimpleNamespace(
        events_for_resolution=lambda: (_ for _ in ()).throw(RuntimeError("events gone"))
    )
    prediction = SimpleNamespace(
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
        lambda: {
            "report": SimpleNamespace(predictions=[prediction]),
            "summary": {"settled_count": 1},
            "n_events": 1,
            "n_results": 1,
            "paper_only": True,
        },
    )
    st = _St()

    runtime._render_backtest_lab(st, _Px())

    assert st.dataframes[0].iloc[0]["event"] == "e1"


# ---------------------------------------------------------------------------
# Data health


def _health_row(**overrides):
    row = {
        "bookmaker": "pari",
        "status": "ok",
        "last_success": None,
        "freshness_sec": 1200,
        "rows_last_poll": 3,
        "error_count": 1,
        "last_error": None,
        "adapter_version": "v1",
        "payload_hash": "h",
        "correction_count": 2,
        "model_version": "m1",
    }
    row.update(overrides)
    return row


def test_data_health_renders_adapter_table_and_last_report(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "adapter_status", lambda: [_health_row()])
    runtime.repository = SimpleNamespace(
        events_for_resolution=lambda: [1, 2],
        results=lambda: [1],
    )
    st = _St(session_state={"last_ingest_report": {"rows": 3}})

    runtime._render_data_health(st, _Px())

    assert ("Canonical events", 2) in st.metrics
    assert ("Stored results", 1) in st.metrics
    assert ("Adapters", 1) in st.metrics
    assert any("Stale adapters (>15m): pari" in warning for warning in st.warnings)
    assert ("Последний отчёт импорта", {"rows": 3}) in st.writes
    assert st.dataframes


def test_data_health_warns_when_no_adapters(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "adapter_status", lambda: [])
    runtime.repository = SimpleNamespace(events_for_resolution=lambda: [], results=lambda: [])
    st = _St()

    runtime._render_data_health(st, _Px())

    assert "No adapter health rows recorded yet." in st.warnings
    assert st.dataframes == []


class _Upload:
    name = "results.csv"

    def getvalue(self):
        return b"Date,Winner,Loser\n2026-01-01,A,B\n"


def test_data_health_imports_uploaded_results(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "adapter_status", lambda: [])
    runtime.repository = SimpleNamespace(events_for_resolution=lambda: [], results=lambda: [])
    imported = []
    step_calls = []

    class _Report:
        def as_dict(self):
            return {"imported": 1}

    def fake_ingest(path, repo, create_missing_events=True):
        imported.append((Path(path), create_missing_events))
        assert Path(path).exists()
        return _Report()

    monkeypatch.setattr("betdash.results.ingest.ingest_tennis_results_report", fake_ingest)
    runtime_state = SimpleNamespace(trainer=SimpleNamespace(step=lambda: step_calls.append(True)))
    st = _St(
        checkbox=True,
        button=True,
        uploader=_Upload(),
        session_state={"betdash_runtime": runtime_state},
    )

    runtime._render_data_health(st, _Px())

    assert imported[0][1] is True
    assert not imported[0][0].exists()
    assert step_calls == [True]
    assert "Trainer step executed after import." in st.infos
    assert st.successes == ["Импорт завершён. См. отчёт ниже."]
    assert ("Последний отчёт импорта", {"imported": 1}) in st.writes


def test_data_health_import_survives_temp_cleanup_failure(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "adapter_status", lambda: [])
    runtime.repository = SimpleNamespace(events_for_resolution=lambda: [], results=lambda: [])
    imported = {}

    class _Report:
        def as_dict(self):
            return {"imported": 0}

    def fake_ingest(path, repo, create_missing_events=True):
        imported["path"] = Path(path)
        return _Report()

    monkeypatch.setattr("betdash.results.ingest.ingest_tennis_results_report", fake_ingest)
    real_unlink = Path.unlink

    def failing_unlink(self, *args, **kwargs):
        if self == imported.get("path"):
            raise OSError("file locked")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    st = _St(button=True, uploader=_Upload())

    runtime._render_data_health(st, _Px())

    assert imported["path"].exists()
    real_unlink(imported["path"], missing_ok=True)
    assert st.successes == ["Импорт завершён. См. отчёт ниже."]


def test_data_health_reports_import_without_repository(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "adapter_status", lambda: [])
    runtime.repository = None
    st = _St(checkbox=True, button=True, uploader=_Upload())

    runtime._render_data_health(st, _Px())

    assert st.errors == ["Repository unavailable"]


def test_data_health_warns_when_trainer_step_after_import_fails(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "adapter_status", lambda: [])
    runtime.repository = SimpleNamespace(events_for_resolution=lambda: [], results=lambda: [])

    class _Report:
        def as_dict(self):
            return {"imported": 0}

    def broken_step():
        raise RuntimeError("train failed")

    monkeypatch.setattr(
        "betdash.results.ingest.ingest_tennis_results_report",
        lambda path, repo, create_missing_events=True: _Report(),
    )
    st = _St(
        checkbox=True,
        button=True,
        uploader=_Upload(),
        session_state={
            "betdash_runtime": SimpleNamespace(trainer=SimpleNamespace(step=broken_step))
        },
    )

    runtime._render_data_health(st, _Px())

    assert any(
        "Trainer step after import failed: train failed" in warning for warning in st.warnings
    )


# ---------------------------------------------------------------------------
# Risk panel


def test_risk_panel_render_shows_payload(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(
        runtime,
        "risk_panel",
        lambda: {"paper_only": True, "max_daily_loss": 100.0},
    )
    st = _St()

    runtime._render_risk_panel(st, px=None)

    assert st.jsons == [{"paper_only": True, "max_daily_loss": 100.0}]
    assert st.warnings == ["Paper/simulation only. No betting execution."]
