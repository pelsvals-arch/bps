from types import SimpleNamespace

from betdash.app import dashboard


class _Repo:
    def events_for_resolution(self):
        return []

    def results(self):
        return []


class _St:
    def __init__(self):
        self.captions = []
        self.writes = []
        self.infos = []
        self.warnings = []
        self.metrics = []
        self.subheaders = []

    def header(self, *args, **kwargs):
        pass

    def caption(self, text, *args, **kwargs):
        self.captions.append(text)

    def write(self, value, *args, **kwargs):
        self.writes.append(value)

    def info(self, text, *args, **kwargs):
        self.infos.append(text)

    def warning(self, text, *args, **kwargs):
        self.warnings.append(text)

    def metric(self, label, value, *args, **kwargs):
        self.metrics.append((label, value))

    def subheader(self, text, *args, **kwargs):
        self.subheaders.append(text)

    def dataframe(self, *args, **kwargs):
        pass

    def plotly_chart(self, *args, **kwargs):
        pass


def test_backtest_lab_uses_settled_report(monkeypatch):
    calls = []
    sentinel = {"report": object(), "roi": 0.25, "settled_count": 1}

    def fake(repo):
        calls.append(repo)
        return sentinel

    monkeypatch.setattr(dashboard, "settled_prediction_report", fake)
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = _Repo()

    got = runtime.backtest_lab()

    assert calls == [runtime.repository]
    assert got["report"] is sentinel["report"]
    assert got["summary"] == {"roi": 0.25, "settled_count": 1}
    assert got["paper_only"] is True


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
