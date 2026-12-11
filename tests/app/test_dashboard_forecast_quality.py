from betdash.app import dashboard


class _St:
    def __init__(self):
        self.warnings = []
        self.infos = []

    def header(self, *args, **kwargs):
        pass

    def caption(self, *args, **kwargs):
        pass

    def info(self, text, *args, **kwargs):
        self.infos.append(text)

    def warning(self, text, *args, **kwargs):
        self.warnings.append(text)


def test_accuracy_screen_uses_forecast_quality_report(monkeypatch):
    calls = []
    report = {
        "links": {"linked": 0, "skipped": 1},
        "settlement": {"settled": 0, "skipped": 1},
        "n_settled": 0,
        "sample_type": "historical_settled_predictions_not_oof",
        "warning": "not out-of-sample",
    }

    def fake_report(repo):
        calls.append(repo)
        return report

    monkeypatch.setattr(dashboard, "forecast_quality_report", fake_report)
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = object()
    st = _St()

    runtime._render_prediction_accuracy(st, px=None)

    assert len(calls) == 1
    assert any("not out-of-sample" in text for text in st.warnings + st.infos)


class _RichSt(_St):
    def __init__(self):
        super().__init__()
        self.metrics = []
        self.dataframes = []
        self.subheaders = []

    def metric(self, *args, **kwargs):
        self.metrics.append(args[0] if args else kwargs.get("label"))

    def dataframe(self, data, *args, **kwargs):
        self.dataframes.append(data)

    def subheader(self, text, *args, **kwargs):
        self.subheaders.append(text)


def test_accuracy_screen_renders_model_vs_market_by_year(monkeypatch):
    report = {
        "n_settled": 4,
        "warning": "not out-of-sample",
        "model": {"n": 4, "brier": 0.2},
        "market": {"n": 4, "log_loss_market": 0.6, "log_loss_model": 0.62},
        "by_year": {
            "2024": {"n": 2, "brier_model": 0.22, "brier_market": 0.24, "delta_log_loss": 0.01},
            "2025": {"n": 2, "brier_model": 0.18, "brier_market": 0.17, "delta_log_loss": -0.02},
        },
    }
    monkeypatch.setattr(dashboard, "forecast_quality_report", lambda repo: report)
    monkeypatch.setattr(
        dashboard,
        "prediction_outcomes",
        lambda repo: [
            {"event_uid": "e1", "outcome": "p1", "model_prob": 0.5, "actual": 1, "brier": 0.25},
            {"event_uid": "e1", "outcome": "p2", "model_prob": 0.5, "actual": 0, "brier": 0.25},
        ],
    )
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = object()
    runtime.clv_summary = lambda: {"overall": {}, "by_market": {}}
    st = _RichSt()

    runtime._render_prediction_accuracy(st, px=None)

    year_tables = [df for df in st.dataframes if "year" in getattr(df, "columns", [])]
    assert len(year_tables) == 1
    assert list(year_tables[0]["year"]) == ["2024", "2025"]
