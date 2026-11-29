import pandas as pd

from betdash.app import dashboard


class _St:
    def __init__(self):
        self.captions = []
        self.infos = []
        self.warnings = []
        self.dataframes = []

    def header(self, *args, **kwargs):
        pass

    def caption(self, text, *args, **kwargs):
        self.captions.append(text)

    def info(self, text, *args, **kwargs):
        self.infos.append(text)

    def warning(self, text, *args, **kwargs):
        self.warnings.append(text)

    def dataframe(self, df, *args, **kwargs):
        self.dataframes.append(df)


def _row():
    return {
        "start_at": "2026-11-29T00:30:00+00:00",
        "tournament": "Playford, Australia",
        "home": "Дэйн Суини",
        "away": "Тристан Скулкейт",
        "score": {
            "sets": {"home": 1, "away": 0},
            "games": {"home": 6, "away": 4},
            "points": {"home": "0", "away": "15"},
            "current_set": 2,
            "completed_sets": [],
        },
        "market_states": [
            {
                "market": "match_winner",
                "label": "Победа в матче",
                "state": "1:0 по сетам",
                "leader": "home",
            },
            {
                "market": "set_winner",
                "label": "Победа в 2-м сете",
                "state": "6:4",
                "leader": "home",
            },
            {"market": "total_games", "label": "Тотал игр", "state": "сыграно 10"},
            {"market": "game_handicap", "label": "Фора по играм", "state": "+2"},
        ],
        "status": "2nd set",
        "url": "https://www.sofascore.com/event/1",
    }


def test_live_scoreboard_shows_tennis_market_states(monkeypatch):
    rt = object.__new__(dashboard.StreamlitRuntime)
    monkeypatch.setattr(dashboard, "fetch_live_events_cached", lambda sport: [_row()])
    st = _St()

    rt._render_live_scoreboard(st, object())

    assert any("не являются букмекерскими линиями" in text for text in st.captions)
    frame = st.dataframes[0]
    assert isinstance(frame, pd.DataFrame)
    assert "score_summary" in frame.columns
    assert "market_states" in frame.columns
    assert "home_score" not in frame.columns
    assert "away_score" not in frame.columns
    assert "1:0" in frame.iloc[0]["score_summary"]
    assert "Победа в матче" in frame.iloc[0]["market_states"]
    assert "Дэйн Суини ведёт" in frame.iloc[0]["market_states"]
