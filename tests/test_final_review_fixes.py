from datetime import datetime, timezone

from betdash.backtest.engine import BacktestEngine
from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import Trainer

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_engine_legacy_score_alias_still_works():
    assert BacktestEngine._winner_side_from_score("6-4 6-4") == "left"


def _rows(party, p1_prob, n=30):
    return [
        {
            "event_uid": f"e{i}",
            "event_start_at": START.isoformat(),
            "features": {"signal": 1.0},
            "actual": 1,
            "p1": party,
            "p1_prob": p1_prob,
            "market_p1": 0.99,
            "market_coverage": 2,
            "offered_odds": 2.0,
        }
        for i in range(n)
    ]


def test_stake_uses_model_probability_not_participant_id(tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "stake.db")), Settings())
    metrics = trainer._build_metrics(_rows("name:Player One", 0.65), [], {"accuracy": None})
    assert 0.0 < metrics["suggested_stake"] <= 0.08


def test_numeric_participant_id_does_not_become_probability(tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "numeric.db")), Settings())
    metrics = trainer._build_metrics(_rows("123", 0.4), [], {"accuracy": None})
    assert metrics["suggested_stake"] == 0.0
