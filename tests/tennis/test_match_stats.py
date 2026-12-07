from betdash.tennis.match_stats import serve_coverage, statistics_summary


def test_statistics_summary_normalizes_periods_and_groups():
    payload = {
        "periods": [
            {
                "period": "Match",
                "groups": [
                    {
                        "category": "Service",
                        "statistics": [
                            {
                                "name": "Aces",
                                "home": "3",
                                "away": "1",
                                "home_value": 3.0,
                                "away_value": 1.0,
                            },
                            {
                                "name": "1st serve percentage",
                                "home": "50%",
                                "away": "42%",
                                "home_value": 50.0,
                                "away_value": 42.0,
                            },
                        ],
                    },
                    {
                        "category": "Return",
                        "statistics": [
                            {"name": "Break points", "home": "0/3", "away": "1/2"},
                        ],
                    },
                ],
            },
            {"period": "Set 1", "groups": []},
        ]
    }

    summary = statistics_summary(payload)

    assert set(summary) == {"Match", "Set 1"}
    assert summary["Match"]["Service"]["Aces"] == {"home": 3.0, "away": 1.0}
    assert summary["Match"]["Service"]["1st serve percentage"]["home"] == 50.0
    assert summary["Match"]["Return"]["Break points"] == {"home": "0/3", "away": "1/2"}
    assert summary["Set 1"] == {}


def test_statistics_summary_skips_malformed_sections():
    payload = {
        "periods": [
            None,
            {
                "period": "Match",
                "groups": [
                    None,
                    {
                        "category": "Service",
                        "statistics": [
                            None,
                            {"name": "Aces", "home_value": 1.0, "away_value": 2.0},
                        ],
                    },
                ],
            },
        ]
    }

    assert statistics_summary(payload) == {
        "Match": {"Service": {"Aces": {"home": 1.0, "away": 2.0}}}
    }
    assert statistics_summary({}) == {}


def test_serve_coverage_reports_observed_weight():
    coverage = serve_coverage({1: (30, 50), 2: (20, 40)})

    assert coverage["p1"]["points_won"] == 30
    assert coverage["p1"]["points_played"] == 50
    assert abs(float(coverage["p1"]["coverage"]) - 50 / 70) < 1e-9
    assert abs(float(coverage["p2"]["coverage"]) - 40 / 60) < 1e-9
    assert serve_coverage({})["p1"]["coverage"] == 0.0


def test_serve_coverage_clamps_bad_counts():
    coverage = serve_coverage({1: (99, 3), 2: (-4, -1)})

    assert coverage["p1"]["points_won"] == 3
    assert coverage["p1"]["points_played"] == 3
    assert coverage["p2"]["points_played"] == 0
    assert coverage["p2"]["points_won"] == 0
