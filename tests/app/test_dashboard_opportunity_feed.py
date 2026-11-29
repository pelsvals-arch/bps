from betdash.app import dashboard


class _Column:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def metric(self, *args, **kwargs):
        pass

    def number_input(self, *args, **kwargs):
        return kwargs.get("value", 0)


class _St:
    def __init__(self):
        self.infos = []

    def header(self, *args, **kwargs):
        pass

    def caption(self, *args, **kwargs):
        pass

    def info(self, text, *args, **kwargs):
        self.infos.append(text)

    def columns(self, *args, **kwargs):
        return [_Column() for _ in range(4)]

    def number_input(self, *args, **kwargs):
        return kwargs.get("value", 0)

    def checkbox(self, *args, **kwargs):
        return False

    def dataframe(self, *args, **kwargs):
        pass

    def plotly_chart(self, *args, **kwargs):
        pass


def test_filtered_empty_state_explains_unfiltered_fallback(monkeypatch):
    rt = object.__new__(dashboard.StreamlitRuntime)
    monkeypatch.setattr(
        rt,
        "opportunity_feed",
        lambda: [{"sport": "tennis", "market": "match_winner", "signal": "no_edge"}],
    )
    st = _St()

    rt._render_opportunity_feed(st, object())

    assert st.infos
    message = st.infos[0]
    assert "Фильтры не оставили ни одного рынка" in message
    assert "ниже показан пример без фильтров" in message
