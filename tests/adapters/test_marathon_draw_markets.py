from betdash.adapters.marathon import _JSON_MARKET_MODELS


def test_marathon_draw_or_no_bet_markets_are_not_match_winner():
    assert _JSON_MARKET_MODELS.get("MTCH_DC") is None
    assert _JSON_MARKET_MODELS.get("MTCH_DNB") is None
