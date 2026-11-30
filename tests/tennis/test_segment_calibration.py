from betdash.tennis.evaluation import segment_calibration_report


def test_segment_calibration_reports_denominator_and_versions():
    pairs = [
        {
            "league": "ATP",
            "observed_at": "2026-01-01T00:00:00Z",
            "actual": 1.0,
            "distribution": {((1, 0),): 0.7, ((0, 1),): 0.3},
        },
        {
            "league": "ATP",
            "observed_at": "2026-01-02T00:00:00Z",
            "actual": 0.0,
            "distribution": {((1, 0),): 0.7, ((0, 1),): 0.3},
        },
        {
            "league": "WTA",
            "observed_at": "2026-01-03T00:00:00Z",
            "actual": 1.0,
            "distribution": {((1, 0),): 0.9, ((0, 1),): 0.1},
        },
    ]

    report = segment_calibration_report(pairs, "league", "data-v1", "model-m1")

    assert report["ATP"]["denominator"] == 2
    assert report["WTA"]["denominator"] == 1
    assert report["ATP"]["data_version"] == "data-v1"
    assert report["ATP"]["model_version"] == "model-m1"
    assert round(report["ATP"]["result_brier"], 2) == 0.29
