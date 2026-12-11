from betdash.app import dashboard
from betdash.app.dashboard import StreamlitRuntime


class _Column:
    def __init__(self, labels):
        self.labels = labels

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def metric(self, label, *args, **kwargs):
        self.labels.append(str(label))


class _St:
    def __init__(self):
        self.labels = []
        self.dataframes = []

    def header(self, *args, **kwargs):
        pass

    def json(self, *args, **kwargs):
        pass

    def subheader(self, text, *args, **kwargs):
        self.labels.append(str(text))

    def caption(self, text, *args, **kwargs):
        self.labels.append(str(text))

    def info(self, text, *args, **kwargs):
        self.labels.append(str(text))

    def warning(self, text, *args, **kwargs):
        self.labels.append(str(text))

    def columns(self, *args, **kwargs):
        return [_Column(self.labels) for _ in range(args[0] if args else 1)]

    def dataframe(self, df, *args, **kwargs):
        self.dataframes.append(df)

    def plotly_chart(self, *args, **kwargs):
        pass


def test_model_diagnostics_render_holdout_and_segments(monkeypatch):
    rt = object.__new__(StreamlitRuntime)
    metrics = {
        "oof_samples": 2,
        "oof_brier": 0.2,
        "oof_log_loss": 0.5,
        "oof_hit_rate": 0.5,
        "oof_roi": 0.01,
        "oof_clv": 0.02,
        "oof_max_drawdown": 0.01,
        "oof_delta_log_loss": 0.1,
        "oof_denominator": 2,
        "holdout_log_loss": 0.6,
        "holdout_brier": 0.3,
        "holdout_denominator": 1,
        "data_version": "data-1",
        "model_version": "model-1",
    }
    monkeypatch.setattr(
        rt,
        "model_diagnostics",
        lambda: {
            "runs": [{"run_id": "r1", "created_at": "2026-01-01T00:00:00Z", "metrics": metrics}],
            "training": {},
            "predictions": [],
            "evaluation_pairs": [{"league": "ATP", "distribution": {"p1": 0.6}, "actual": 1}],
        },
    )
    monkeypatch.setattr(
        dashboard,
        "segment_calibration_report",
        lambda pairs, key, **kwargs: {
            "ATP": {"denominator": 1, "result_brier": 0.16, "result_log_loss": 0.51}
        },
    )
    monkeypatch.setattr(
        dashboard,
        "line_market_report",
        lambda pairs, **kwargs: {
            "total_games:22.5": {
                "denominator": 2,
                "result_brier": 0.2,
                "result_log_loss": 0.5,
                "market_brier": 0.25,
                "delta_log_loss": 0.1,
                "data_version": "data-1",
                "model_version": "model-1",
            }
        },
    )
    st = _St()

    rt._render_model_diagnostics(st, object())

    assert any("holdout" in label.lower() for label in st.labels)
    assert any(label.startswith("OOF ROI") for label in st.labels)
    assert any("Δlogloss" in label for label in st.labels)
    assert any("data-1" in label for label in st.labels)
    assert any("model-1" in label for label in st.labels)
    assert any("ATP" in str(df.to_dict()) for df in st.dataframes)
    assert any("total_games:22.5" in str(df.to_dict()) for df in st.dataframes)


def test_model_diagnostics_render_backend_years_and_tuning(monkeypatch):
    rt = object.__new__(StreamlitRuntime)
    metrics = {
        "oof_samples": 4,
        "oof_brier": 0.2,
        "oof_log_loss": 0.5,
        "oof_hit_rate": 0.5,
        "oof_roi": 0.0,
        "oof_clv": 0.0,
        "oof_max_drawdown": 0.0,
        "oof_delta_log_loss": 0.0,
        "backend_comparison_by_year": {
            "hist_gb": {
                "2025": {"n": 40, "brier": 0.19, "log_loss": 0.55},
                "2026": {"n": 12, "brier": 0.24, "log_loss": 0.68},
            }
        },
        "backend_tuning": {
            "backend": "hist_gb",
            "saved": True,
            "improvement": 0.03,
            "best": {"params": {"max_iter": 60}, "log_loss": 0.61},
            "baseline": {"log_loss": 0.64},
        },
    }
    monkeypatch.setattr(
        rt,
        "model_diagnostics",
        lambda: {
            "runs": [{"run_id": "r1", "created_at": "2026-01-01T00:00:00Z", "metrics": metrics}],
            "training": {},
            "predictions": [],
            "evaluation_pairs": [],
        },
    )
    monkeypatch.setattr(dashboard, "segment_calibration_report", lambda pairs, key, **kwargs: {})
    monkeypatch.setattr(dashboard, "line_market_report", lambda pairs, **kwargs: {})
    st = _St()

    rt._render_model_diagnostics(st, object())

    assert any("Бэкенды по годам" in label for label in st.labels)
    table = [df for df in st.dataframes if "hist_gb" in str(df.to_dict())]
    assert table, "year table missing"
    assert any("Тюнинг" in label and "hist_gb" in label for label in st.labels)
