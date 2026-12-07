from __future__ import annotations

import json

from typer.testing import CliRunner

from betdash.app import cli


def _json(result):
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_odds_convert_american_to_decimal() -> None:
    result = CliRunner().invoke(cli.app, ["odds", "convert", "--american", "-200"])
    data = _json(result)
    assert data["decimal"] == 1.5
    assert data["american"] == -200
    assert data["fractional"] == "1/2"


def test_odds_convert_decimal_to_american() -> None:
    result = CliRunner().invoke(cli.app, ["odds", "convert", "--decimal", "2.0"])
    data = _json(result)
    assert data["decimal"] == 2.0
    assert data["american"] == 100


def test_odds_ev_reports_expected_value_and_breakeven() -> None:
    result = CliRunner().invoke(
        cli.app, ["odds", "ev", "--odds", "2.0", "--probability", "0.6", "--stake", "10"]
    )
    data = _json(result)
    assert data["expected_value"] == 2.0
    assert data["breakeven_probability"] == 0.5
    assert data["stake"] == 10.0


def test_odds_parlay_multiplies_decimal_legs() -> None:
    result = CliRunner().invoke(cli.app, ["odds", "parlay", "--odds", "2.0", "--odds", "1.5"])
    data = _json(result)
    assert data["decimal"] == 3.0
    assert data["legs"] == [2.0, 1.5]


def test_odds_arb_reports_cross_book_prices(monkeypatch) -> None:
    class FakeClient:
        def match_odds(self, match_id):
            assert match_id == "M1"
            return {
                "markets": [
                    {
                        "bookmaker": {"name": "A"},
                        "bet_type": "HOME_AWAY",
                        "bet_scope": "FULL_TIME",
                        "has_live_betting": True,
                        "selections": [
                            {"selection": "home", "value": 2.0, "is_active": True},
                            {"selection": "away", "value": 2.0, "is_active": True},
                        ],
                    },
                    {
                        "bookmaker": {"name": "B"},
                        "bet_type": "HOME_AWAY",
                        "bet_scope": "FULL_TIME",
                        "has_live_betting": True,
                        "selections": [
                            {"selection": "home", "value": 2.2, "is_active": True},
                            {"selection": "away", "value": 2.1, "is_active": True},
                        ],
                    },
                ]
            }

    monkeypatch.setattr(cli, "_flashscore_client", lambda: FakeClient())
    result = CliRunner().invoke(cli.app, ["odds", "arb", "--match", "M1"])

    data = _json(result)
    assert data["quote_count"] == 2
    assert data["best_prices"]["match_winner"]["home"]["odds"] == 2.2
    assert data["best_prices"]["match_winner"]["away"]["odds"] == 2.1
    assert data["arbitrage"][0]["implied_sum"] < 1.0
    assert data["arbitrage"][0]["profit_rate"] > 0.0
