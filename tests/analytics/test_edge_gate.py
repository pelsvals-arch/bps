from betdash.analytics.edge_gate import gate_payload, summarize_clv


def test_summarize_clv_passes_with_positive_avg_and_enough_samples():
    gate = summarize_clv(
        {"match_winner": {"n": 20, "avg_clv": 0.01}, "total_games": {"n": 10, "avg_clv": 0.02}}
    )
    assert gate["total_n"] == 30
    assert gate["overall_avg_clv"] > 0
    assert gate["sufficient_n"] is True
    assert gate["positive"] is True
    assert gate["pass"] is True


def test_summarize_clv_fails_on_small_or_negative():
    small = summarize_clv({"match_winner": {"n": 5, "avg_clv": 0.03}}, min_n=30)
    assert small["pass"] is False
    assert small["sufficient_n"] is False

    neg = summarize_clv({"match_winner": {"n": 100, "avg_clv": -0.01}}, min_n=30)
    assert neg["pass"] is False
    assert neg["positive"] is False


def test_gate_payload_collects_reasons():
    payload = gate_payload(
        {
            "market_sanity_suspicious": True,
            "market_baseline_available": False,
            "market_baseline_sane": False,
            "model_beats_market_log_loss": False,
            "bootstrap_excludes_zero_log_loss": False,
        },
        {"match_winner": {"n": 1, "avg_clv": -0.02}},
        min_n=30,
    )
    assert payload["gate"] == "NO_GO"
    assert "market_baseline_sanity_suspect" in payload["gate_reasons"]
    assert "market_baseline_insufficient_or_not_sane" in payload["gate_reasons"]
    assert "model_not_beating_market_log_loss" in payload["gate_reasons"]
    assert "bootstrap_ci_does_not_exclude_zero" in payload["gate_reasons"]
    assert "settled_clv_sample_too_small" in payload["gate_reasons"]
    assert "settled_clv_not_positive" in payload["gate_reasons"]


def test_gate_passes_for_legacy_verdict_without_explicit_sane_flag():
    payload = gate_payload(
        {
            "market_baseline_available": True,
            "model_beats_market_log_loss": True,
            "bootstrap_excludes_zero_log_loss": True,
            "market_sanity_suspicious": False,
            "market_inversion_suspected": False,
        },
        {"match_winner": {"n": 40, "avg_clv": 0.01}},
        min_n=30,
    )
    assert payload["gate"] == "GO_CANDIDATE"
    assert payload["gate_reasons"] == []


def test_gate_blocks_inverted_market_baseline():
    payload = gate_payload(
        {
            "market_baseline_available": True,
            "market_baseline_sane": True,
            "market_inversion_suspected": True,
            "model_beats_market_log_loss": True,
            "bootstrap_excludes_zero_log_loss": True,
        },
        {"match_winner": {"n": 40, "avg_clv": 0.01}},
        min_n=30,
    )
    assert payload["gate"] == "NO_GO"
    assert "market_baseline_sanity_suspect" in payload["gate_reasons"]
    assert "market_baseline_insufficient_or_not_sane" in payload["gate_reasons"]
