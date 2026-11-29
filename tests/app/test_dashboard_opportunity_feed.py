from types import SimpleNamespace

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
        self.dataframes = []
        self.charts = []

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

    def dataframe(self, df, *args, **kwargs):
        self.dataframes.append(df)

    def plotly_chart(self, fig, *args, **kwargs):
        self.charts.append(fig)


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


def test_offer_label_describes_concrete_bookmaker_offer():
    event = SimpleNamespace(participant_ids=("name:иван иванов", "name:пётр петров"))

    assert (
        dashboard.StreamlitRuntime._offer_label(event, "match_winner", None, "p1")
        == "Победа Иван Иванов"
    )
    assert (
        dashboard.StreamlitRuntime._offer_label(event, "total_games", 22.5, "over")
        == "Тотал игр больше 22.5"
    )
    assert (
        dashboard.StreamlitRuntime._offer_label(event, "game_handicap", -2.5, "p1")
        == "Фора Иван Иванов -2.5"
    )
    assert (
        dashboard.StreamlitRuntime._offer_label(event, "total_points", 22.5, "over")
        == "Тотал игр больше 22.5"
    )
    assert (
        dashboard.StreamlitRuntime._offer_label(event, "game_handicap", -2.5, "p2")
        == "Фора Пётр Петров +2.5"
    )
    assert (
        dashboard.StreamlitRuntime._offer_label(event, "future_market", 1.5, "side")
        == "future_market 1.5 side"
    )


class _Fig:
    def update_layout(self, *args, **kwargs):
        return self


class _Px:
    def __init__(self):
        self.calls = []

    def bar(self, df, **kwargs):
        self.calls.append((df, kwargs))
        return _Fig()


def test_render_uses_concrete_offer_in_table_and_chart(monkeypatch):
    rt = object.__new__(dashboard.StreamlitRuntime)
    monkeypatch.setattr(
        rt,
        "opportunity_feed",
        lambda: [
            {
                "sport": "tennis",
                "event": "Иван Иванов — Пётр Петров",
                "market": "total_games",
                "line": 22.5,
                "offer": "Тотал игр больше 22.5",
                "pick_outcome": "over",
                "pick_prob_%": 61.0,
                "pick_best_odds": 2.0,
                "coverage_books": 2,
                "edge_%": 5.0,
                "signal": "value",
            }
        ],
    )
    st = _St()
    px = _Px()

    rt._render_opportunity_feed(st, px)

    assert "offer" in st.dataframes[0].columns
    assert st.charts
    labels = list(px.calls[0][0]["label"])
    assert labels == ["Иван Иванов — Пётр Петров / Тотал игр больше 22.5"]
