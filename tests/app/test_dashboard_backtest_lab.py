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

    def header(self, *args, **kwargs):
        pass

    def caption(self, text, *args, **kwargs):
        self.captions.append(text)

    def write(self, value, *args, **kwargs):
        self.writes.append(value)

    def info(self, text, *args, **kwargs):
        self.infos.append(text)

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
