from betdash.adapters.winline import WinlineAdapter


def test_winline_opt_out_of_generic_collector_retry():
    assert getattr(WinlineAdapter, "handles_own_retry", False) is True
