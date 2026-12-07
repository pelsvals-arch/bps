from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from betdash.app import dashboard


class _St:
    def __init__(self):
        self.metrics: list[tuple[str, str]] = []
        self.subheaders: list[str] = []
        self.frames: list = []

    def header(self, *args, **kwargs):
        pass

    def caption(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def metric(self, label, value, **kwargs):
        self.metrics.append((label, value))

    def subheader(self, text):
        self.subheaders.append(text)

    def dataframe(self, frame, **kwargs):
        self.frames.append(frame)


def test_clv_summary_aggregates_per_market(tmp_path):
    from betdash.db.repository import Repository

    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,"
            "odds_decimal,observed_at,created_at,clv) VALUES "
            "('p1','e1','match_winner','p1',0.6,2.0,?,?,0.10)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,"
            "odds_decimal,observed_at,created_at,clv) VALUES "
            "('p2','e1','total_games','over',0.55,1.9,?,?,-0.05)",
            (now, now),
        )

    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = repo

    summary = runtime.clv_summary()

    assert summary["overall"]["n"] == 2
    assert set(summary["by_market"]) == {"match_winner", "total_games"}


def test_accuracy_screen_renders_clv_card_and_market_table(monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "forecast_quality_report",
        lambda repo: {"n_settled": 1, "warning": "not out-of-sample"},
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
                "clv": 0.03,
                "settled_at": "2026-01-01T00:00:00+00:00",
            }
        ],
    )
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace()
    runtime.clv_summary = lambda: {
        "overall": {"n": 2, "mean": 0.02, "pos_pct": 0.5},
        "by_market": {"match_winner": {"n": 2, "mean": 0.02, "median": 0.02, "pos_pct": 0.5}},
        "by_odds_bucket": {},
    }
    st = _St()

    runtime._render_prediction_accuracy(st, px=None)

    assert ("Mean CLV", "+2.00%") in st.metrics
    assert ("Positive CLV", "50.0%") in st.metrics
    assert st.subheaders == ["CLV by market"]
    assert len(st.frames) == 2  # per-market CLV table + prediction rows
