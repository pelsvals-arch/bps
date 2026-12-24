"""Runtime/read-model paths of the Streamlit dashboard without a real server."""

from __future__ import annotations

import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from betdash.app import dashboard


@pytest.fixture(autouse=True)
def _reset_runtime():
    dashboard._reset_runtime_for_tests()
    yield
    dashboard._reset_runtime_for_tests()


# ---------------------------------------------------------------------------
# small helpers


def _event(uid="e1", sport="tennis", league="ATP", start_at=None, participants=None):
    return SimpleNamespace(
        event_uid=uid,
        sport=sport,
        league=league,
        start_at=start_at or datetime.now(timezone.utc) + timedelta(hours=1),
        participant_ids=participants or ("name:ivan petrov", "name:petr sokolov"),
    )


def _snap(
    event_uid="e1",
    market="match_winner",
    outcome="p1",
    odds=2.0,
    observed_at=None,
    bookmaker="pari",
    line=None,
):
    return SimpleNamespace(
        event_uid=event_uid,
        market=market,
        outcome=outcome,
        odds_decimal=odds,
        observed_at=observed_at or datetime.now(timezone.utc),
        bookmaker=bookmaker,
        line=line,
    )


# ---------------------------------------------------------------------------
# module-level helpers


def test_format_msk_accepts_datetime_and_naive_values():
    aware = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    naive = datetime(2026, 12, 8, 10, 0)

    assert dashboard.format_msk(aware) == "08.12 13:00 MSK"
    assert dashboard.format_msk(naive) == "08.12 13:00 MSK"
    assert dashboard.format_msk("") == "—"


@pytest.mark.parametrize("value", ["not-a-date", object(), "9999-12-31T23:59:59+00:00"])
def test_format_msk_returns_dash_for_unformattable_values(value):
    assert dashboard.format_msk(value) == "—"


def test_utcnow_is_timezone_aware():
    now = dashboard._utcnow()

    assert now.tzinfo is not None
    assert abs((datetime.now(timezone.utc) - now).total_seconds()) < 5


def test_safe_imports_return_installed_modules():
    assert dashboard._safe_import_streamlit().__name__ == "streamlit"
    assert dashboard._safe_import_plotly_express().__name__ == "plotly.express"


def test_default_adapters_skips_adapters_that_fail_to_construct(monkeypatch):
    json_family = ModuleType("betdash.adapters.json_family")

    class JsonFamilyAdapter:
        def __init__(self, bookmaker, settings):
            if bookmaker == "fonbet":
                raise RuntimeError("broken json adapter")

    json_family.JsonFamilyAdapter = JsonFamilyAdapter
    marathon = ModuleType("betdash.adapters.marathon")

    class MarathonAdapter:
        def __init__(self, settings):
            raise RuntimeError("broken marathon adapter")

    marathon.MarathonAdapter = MarathonAdapter
    winline = ModuleType("betdash.adapters.winline")

    class WinlineAdapter:
        def __init__(self, settings):
            raise RuntimeError("broken winline adapter")

    winline.WinlineAdapter = WinlineAdapter
    monkeypatch.setitem(sys.modules, "betdash.adapters.json_family", json_family)
    monkeypatch.setitem(sys.modules, "betdash.adapters.marathon", marathon)
    monkeypatch.setitem(sys.modules, "betdash.adapters.winline", winline)
    polymarket = ModuleType("betdash.adapters.polymarket")

    class PolymarketAdapter:
        def __init__(self, settings):
            raise RuntimeError("broken polymarket adapter")

    polymarket.PolymarketAdapter = PolymarketAdapter
    monkeypatch.setitem(sys.modules, "betdash.adapters.polymarket", polymarket)

    adapters = dashboard.default_adapters(object())

    # Only fonbet is kept from the json-family feed; it failed, so no adapter remains.
    assert adapters == []


def test_default_adapters_matches_active_bookmakers(monkeypatch):
    from betdash.config import ACTIVE_BOOKMAKERS

    constructed: list[str] = []

    json_family = ModuleType("betdash.adapters.json_family")

    class JsonFamilyAdapter:
        def __init__(self, bookmaker, settings):
            self.bookmaker = bookmaker
            constructed.append(bookmaker)

    json_family.JsonFamilyAdapter = JsonFamilyAdapter
    marathon = ModuleType("betdash.adapters.marathon")

    class MarathonAdapter:
        def __init__(self, settings):
            self.bookmaker = "marathon"
            constructed.append("marathon")

    marathon.MarathonAdapter = MarathonAdapter
    winline = ModuleType("betdash.adapters.winline")

    class WinlineAdapter:
        def __init__(self, settings):
            self.bookmaker = "winline"
            constructed.append("winline")

    winline.WinlineAdapter = WinlineAdapter
    polymarket = ModuleType("betdash.adapters.polymarket")

    class PolymarketAdapter:
        def __init__(self, settings):
            self.bookmaker = "polymarket"
            constructed.append("polymarket")

    polymarket.PolymarketAdapter = PolymarketAdapter
    monkeypatch.setitem(sys.modules, "betdash.adapters.json_family", json_family)
    monkeypatch.setitem(sys.modules, "betdash.adapters.marathon", marathon)
    monkeypatch.setitem(sys.modules, "betdash.adapters.winline", winline)
    monkeypatch.setitem(sys.modules, "betdash.adapters.polymarket", polymarket)

    adapters = dashboard.default_adapters(object())

    # doctor's ACTIVE_BOOKMAKERS must match what the worker actually polls.
    assert constructed == list(ACTIVE_BOOKMAKERS)
    assert [a.bookmaker for a in adapters] == list(ACTIVE_BOOKMAKERS)


def test_default_adapters_survives_missing_json_family_symbol(monkeypatch):
    broken = ModuleType("betdash.adapters.json_family")
    monkeypatch.setitem(sys.modules, "betdash.adapters.json_family", broken)
    monkeypatch.setitem(sys.modules, "betdash.adapters.marathon", None)
    monkeypatch.setitem(sys.modules, "betdash.adapters.winline", None)
    monkeypatch.setitem(sys.modules, "betdash.adapters.polymarket", None)

    assert dashboard.default_adapters(object()) == []


# ---------------------------------------------------------------------------
# worker lifecycle


def test_acquire_worker_lock_returns_false_on_os_error(monkeypatch):
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.settings = SimpleNamespace(db_path="/tmp/betdash-lock-test.sqlite")
    runtime._worker_lock_path = None
    runtime._worker_lock_held = False

    def broken_acquire(path):
        raise OSError("permission denied")

    monkeypatch.setattr("betdash.app.worker.acquire_worker_lock", broken_acquire)

    assert runtime._acquire_worker_lock() is False
    assert runtime._worker_lock_held is False


def test_start_workers_releases_lock_when_a_worker_fails(monkeypatch):
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.settings = SimpleNamespace(dashboard_workers_enabled=True)
    runtime._start_lock = threading.Lock()
    runtime.started = False
    runtime._atexit_registered = False
    runtime._worker_lock_path = None
    runtime._worker_lock_held = False
    runtime.collector = SimpleNamespace(start=lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    runtime.trainer = SimpleNamespace(start=lambda: None)

    def acquire():
        runtime._worker_lock_path = Path("/tmp/betdash-lock-test.lock")
        runtime._worker_lock_held = True
        return True

    released = []
    monkeypatch.setattr(runtime, "_acquire_worker_lock", acquire)
    monkeypatch.setattr("betdash.app.worker.release_worker_lock", released.append)

    with pytest.raises(RuntimeError, match="boom"):
        runtime.start_workers()

    assert released == [Path("/tmp/betdash-lock-test.lock")]
    assert runtime.started is False
    assert runtime._worker_lock_held is False


def test_stop_workers_without_start_is_a_noop():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime._start_lock = threading.Lock()
    runtime.started = False
    runtime._worker_lock_path = None
    runtime._worker_lock_held = False

    runtime.stop_workers()

    assert runtime.started is False


# ---------------------------------------------------------------------------
# status/read models


def test_adapter_status_without_repository_returns_empty_list():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = None
    runtime.trainer = None
    runtime.started = False

    assert runtime.adapter_status() == []


def test_adapter_status_falls_back_to_adapter_health():
    health = SimpleNamespace(
        bookmaker="pari",
        status="ok",
        last_success=datetime(2026, 12, 8, tzinfo=timezone.utc),
        error_count=2,
        adapter_version="v1",
    )
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(adapter_health=lambda: [health])
    runtime.trainer = None
    runtime.started = False

    row = runtime.adapter_status()[0]

    assert row["bookmaker"] == "pari"
    assert row["last_success"] == "2026-12-08T00:00:00+00:00"
    assert row["correction_count"] == 0


def test_check_payload_reports_runtime_state():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(adapter_health=lambda: [])
    runtime.trainer = None
    runtime.started = True
    runtime.settings = SimpleNamespace(db_path="db.sqlite", poll_seconds=45)

    payload = runtime.check()

    assert payload["ok"] is True
    assert payload["workers_started"] is True
    assert payload["adapters"] == []
    assert payload["db_path"] == "db.sqlite"
    assert payload["poll_seconds"] == 45


def test_event_label_falls_back_to_event_uid():
    event = SimpleNamespace(event_uid="event-1", participant_ids=(), start_at=None)

    assert dashboard.StreamlitRuntime._event_label(event) == "event-1"


def test_event_label_survives_unformattable_start():
    class _BadStart:
        def __format__(self, spec):
            raise ValueError("cannot format")

    event = SimpleNamespace(
        event_uid="event-1",
        participant_ids=("name:ivan petrov",),
        start_at=_BadStart(),
    )

    assert dashboard.StreamlitRuntime._event_label(event) == "Ivan Petrov"


# ---------------------------------------------------------------------------
# opportunity feed


def test_opportunity_feed_without_repository_returns_empty():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = None

    assert runtime.opportunity_feed() == []


def test_opportunity_feed_survives_consensus_import_failure(monkeypatch):
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(events_for_resolution=lambda: [])
    monkeypatch.setattr(dashboard, "prediction_edge_lookup", lambda repo: {})
    monkeypatch.setitem(sys.modules, "betdash.markets.consensus", None)

    assert runtime.opportunity_feed() == []


def test_opportunity_feed_survives_edge_lookup_failure(monkeypatch):
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(events_for_resolution=lambda: [])

    def broken_lookup(repo):
        raise RuntimeError("edge db unavailable")

    monkeypatch.setattr(dashboard, "prediction_edge_lookup", broken_lookup)

    assert runtime.opportunity_feed() == []


def test_opportunity_feed_survives_consensus_exception(monkeypatch):
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(
        events_for_resolution=lambda: [_event()],
        last_snapshots=lambda uid: [_snap()],
    )
    monkeypatch.setattr(dashboard, "prediction_edge_lookup", lambda repo: {})

    def broken_consensus(snaps, outcome):
        raise RuntimeError("devig failed")

    monkeypatch.setattr("betdash.markets.consensus.consensus_prob", broken_consensus)

    feed = runtime.opportunity_feed()

    assert len(feed) == 1
    assert feed[0]["signal"] == "low_coverage"
    assert feed[0]["pick_basis"] == "best_odds_fallback"
    assert feed[0]["edge_%"] is None


def _feed_runtime(monkeypatch, consensus_result, odds=2.0):
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(
        events_for_resolution=lambda: [_event()],
        last_snapshots=lambda uid: [_snap(odds=odds)],
        snapshot_history=lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(dashboard, "prediction_edge_lookup", lambda repo: {})
    monkeypatch.setattr(
        "betdash.markets.consensus.consensus_prob",
        lambda snaps, outcome: consensus_result,
    )
    return runtime


def test_opportunity_feed_uses_best_odds_when_coverage_is_low(monkeypatch):
    runtime = _feed_runtime(monkeypatch, (0.0, 0))

    feed = runtime.opportunity_feed()

    assert feed[0]["pick_basis"] == "best_odds_fallback"
    assert feed[0]["signal"] == "low_coverage"
    assert feed[0]["pick_prob_%"] is None


def test_opportunity_feed_marks_small_edge(monkeypatch):
    runtime = _feed_runtime(monkeypatch, (0.5, 2), odds=2.05)

    feed = runtime.opportunity_feed()

    assert feed[0]["signal"] == "small_edge"
    assert feed[0]["pick_basis"] == "consensus"
    assert feed[0]["edge_%"] == pytest.approx(2.5)


def test_opportunity_feed_marks_value_edge(monkeypatch):
    runtime = _feed_runtime(monkeypatch, (0.5, 2), odds=2.2)

    feed = runtime.opportunity_feed()

    assert feed[0]["signal"] == "value"
    assert feed[0]["edge_%"] == pytest.approx(10.0)


def test_opportunity_feed_marks_stale_quotes(monkeypatch):
    runtime = object.__new__(dashboard.StreamlitRuntime)
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    runtime.repository = SimpleNamespace(
        events_for_resolution=lambda: [_event()],
        last_snapshots=lambda uid: [_snap(observed_at=old)],
        snapshot_history=lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(dashboard, "prediction_edge_lookup", lambda repo: {})
    monkeypatch.setattr(
        "betdash.markets.consensus.consensus_prob",
        lambda snaps, outcome: (0.5, 2),
    )

    feed = runtime.opportunity_feed()

    assert feed[0]["signal"] == "stale_quote"


def test_opportunity_feed_survives_movement_history_failure(monkeypatch):
    runtime = object.__new__(dashboard.StreamlitRuntime)

    def broken_history(*args, **kwargs):
        raise RuntimeError("history unavailable")

    runtime.repository = SimpleNamespace(
        events_for_resolution=lambda: [_event()],
        last_snapshots=lambda uid: [_snap()],
        snapshot_history=broken_history,
    )
    monkeypatch.setattr(dashboard, "prediction_edge_lookup", lambda repo: {})
    monkeypatch.setattr(
        "betdash.markets.consensus.consensus_prob",
        lambda snaps, outcome: (0.5, 2),
    )

    feed = runtime.opportunity_feed()

    assert feed[0]["movement_abs"] is None
    assert feed[0]["movement_%"] is None
    assert feed[0]["movement_60m_%"] is None


# ---------------------------------------------------------------------------
# market depth / predictions / diagnostics


def test_market_depth_without_repository_returns_empty():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = None

    assert runtime.market_depth() == []


def test_market_depth_filters_by_event_uid():
    events = [_event("e1"), _event("e2")]
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(
        events_for_resolution=lambda: events,
        last_snapshots=lambda uid: [_snap(event_uid=uid)],
    )

    rows = runtime.market_depth("e2")

    assert [row["event_uid"] for row in rows] == ["e2"]


def test_model_predictions_without_repository_returns_empty():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = None

    assert runtime.model_predictions() == []


def test_model_predictions_survives_predictions_error():
    def broken_predictions(limit):
        raise RuntimeError("db locked")

    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(predictions=broken_predictions)

    assert runtime.model_predictions() == []


def test_model_predictions_survives_events_error():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(
        predictions=lambda limit: [],
        events_for_resolution=lambda: (_ for _ in ()).throw(RuntimeError("no events")),
    )

    assert runtime.model_predictions() == []


def _runtime_for_diagnostics():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.trainer = None
    runtime.started = False
    return runtime


def test_model_diagnostics_without_repository():
    runtime = _runtime_for_diagnostics()
    runtime.repository = None

    diag = runtime.model_diagnostics()

    assert diag["runs"] == []
    assert diag["predictions"] == []
    assert diag["training"]["started"] is False


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql):
        return self

    def fetchall(self):
        return self.rows


class _DiagRepo:
    def __init__(self, rows):
        self.rows = rows

    @contextmanager
    def connection(self):
        yield _Conn(self.rows)


def test_model_diagnostics_reads_runs_and_builds_evaluation_pairs():
    observed_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
    prediction = SimpleNamespace(
        league="ATP",
        market="match_winner",
        line=None,
        model_prob=0.6,
        actual=1,
        observed_at=observed_at,
        market_prob=0.55,
        odds_decimal=1.9,
    )
    runtime = _runtime_for_diagnostics()
    runtime.repository = _DiagRepo(
        [
            {
                "run_id": "r1",
                "features_version": "f1",
                "created_at": "2026-12-01",
                "metrics_json": '{"samples": 3}',
            },
            {
                "run_id": "r2",
                "features_version": "f1",
                "created_at": "2026-12-02",
                "metrics_json": "not-json",
            },
        ]
    )
    runtime.backtest_lab = lambda: {"report": SimpleNamespace(predictions=[prediction])}
    runtime.model_predictions = lambda limit=200: []

    diag = runtime.model_diagnostics()

    assert [run["run_id"] for run in diag["runs"]] == ["r1", "r2"]
    assert diag["runs"][0]["metrics"] == {"samples": 3}
    assert diag["runs"][1]["metrics"] == {}
    assert diag["evaluation_pairs"][0]["league"] == "ATP"
    assert diag["evaluation_pairs"][0]["actual"] == 1
    assert diag["evaluation_pairs"][0]["observed_at"] == observed_at.isoformat()


def test_model_diagnostics_survives_query_and_backtest_errors():
    @contextmanager
    def broken_connection():
        raise RuntimeError("db gone")
        yield  # pragma: no cover

    runtime = _runtime_for_diagnostics()
    runtime.repository = SimpleNamespace(connection=broken_connection)
    runtime.backtest_lab = lambda: (_ for _ in ()).throw(RuntimeError("report failed"))
    runtime.model_predictions = lambda limit=200: []

    diag = runtime.model_diagnostics()

    assert diag["runs"] == []
    assert diag["evaluation_pairs"] == []


def test_backtest_lab_without_repository_returns_empty_defaults():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = None

    data = runtime.backtest_lab()

    assert data == {
        "report": None,
        "summary": {},
        "n_events": 0,
        "n_results": 0,
        "paper_only": True,
    }


def test_clv_summary_without_repository():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = None

    assert runtime.clv_summary() == {"overall": {}, "by_market": {}, "by_odds_bucket": {}}


def test_clv_summary_survives_report_error(monkeypatch):
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = object()

    def broken_report(repo, min_samples=1):
        raise RuntimeError("clv failed")

    monkeypatch.setattr(dashboard, "clv_report", broken_report)

    assert runtime.clv_summary() == {"overall": {}, "by_market": {}, "by_odds_bucket": {}}


def test_risk_panel_without_repository():
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = None
    runtime.settings = SimpleNamespace(max_daily_loss=100.0)

    panel = runtime.risk_panel()

    assert panel["paper_only"] is True
    assert panel["max_daily_loss"] == 100.0
    assert panel["adapter_health"] == []
    assert panel["exposure_state"]["daily_loss"] == 0.0


def test_risk_panel_prefers_list_adapter_health():
    health = SimpleNamespace(bookmaker="fonbet", status="ok", error_count=0)
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(
        list_adapter_health=lambda: [health],
        adapter_health=lambda: (_ for _ in ()).throw(AssertionError("wrong method")),
    )
    runtime.settings = SimpleNamespace(max_daily_loss=10.0)

    panel = runtime.risk_panel()

    assert panel["adapter_health"] == [{"bookmaker": "fonbet", "status": "ok", "error_count": 0}]


def test_risk_panel_reports_adapter_health():
    health = SimpleNamespace(bookmaker="pari", status="ok", error_count=3)
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.repository = SimpleNamespace(adapter_health=lambda: [health])
    runtime.settings = SimpleNamespace(max_daily_loss=50.0)

    panel = runtime.risk_panel()

    assert panel["adapter_health"] == [{"bookmaker": "pari", "status": "ok", "error_count": 3}]


# ---------------------------------------------------------------------------
# Streamlit entry points


class _Sidebar:
    def __init__(self):
        self.options = []

    def radio(self, label, options):
        self.options = list(options)
        return "Risk panel"

    def write(self, *args, **kwargs):
        pass


class _RenderSt:
    def __init__(self):
        self.sidebar = _Sidebar()
        self.calls = []

    def set_page_config(self, **kwargs):
        self.calls.append(("set_page_config", kwargs))

    def title(self, text, **kwargs):
        self.calls.append(("title", text))

    def warning(self, text, **kwargs):
        self.calls.append(("warning", text))

    def caption(self, text, **kwargs):
        self.calls.append(("caption", text))


def test_render_offers_every_screen_and_dispatches_selected_page(monkeypatch):
    runtime = object.__new__(dashboard.StreamlitRuntime)
    runtime.started = False
    runtime.trainer = None
    rendered = []
    for name in (
        "_render_live_scoreboard",
        "_render_opportunity_feed",
        "_render_market_depth",
        "_render_score_markets",
        "_render_model_diagnostics",
        "_render_prediction_accuracy",
        "_render_backtest_lab",
        "_render_data_health",
        "_render_risk_panel",
    ):
        monkeypatch.setattr(
            runtime, name, lambda st, px, name=name: rendered.append(name), raising=False
        )
    st = _RenderSt()
    monkeypatch.setattr(dashboard, "_safe_import_streamlit", lambda: st)
    monkeypatch.setattr(dashboard, "_safe_import_plotly_express", lambda: object())

    runtime.render()

    assert st.sidebar.options == [
        "Live scoreboard",
        "Opportunity feed",
        "Market depth",
        "Score markets",
        "Model diagnostics",
        "Prediction accuracy",
        "Backtest lab",
        "Data health",
        "Risk panel",
    ]
    assert rendered == ["_render_risk_panel"]
    assert ("title", "BetDash Tennis — local tennis research dashboard") in st.calls


def test_build_runtime_starts_workers(monkeypatch):
    started = []

    class _Runtime:
        def start_workers(self):
            started.append(True)

    monkeypatch.setattr(dashboard, "StreamlitRuntime", _Runtime)

    runtime = dashboard._build_runtime()

    assert isinstance(runtime, _Runtime)
    assert started == [True]


def test_get_runtime_reuses_process_singleton(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(dashboard, "_RUNTIME", sentinel)
    monkeypatch.setattr(
        dashboard,
        "_build_runtime",
        lambda: (_ for _ in ()).throw(AssertionError("should not rebuild")),
    )

    assert dashboard.get_runtime() is sentinel


def test_get_or_create_runtime_uses_streamlit_cache_resource(monkeypatch):
    sentinel = object()

    class _St:
        def __init__(self):
            self.kwargs = None

        def cache_resource(self, **kwargs):
            self.kwargs = kwargs

            def decorator(fn):
                return fn

            return decorator

    st = _St()
    monkeypatch.setattr(dashboard, "_safe_import_streamlit", lambda: st)
    monkeypatch.setattr(dashboard, "get_runtime", lambda: sentinel)

    assert dashboard._get_or_create_runtime() is sentinel
    assert st.kwargs == {"show_spinner": False}


def test_run_dashboard_renders_when_streamlit_context_exists(monkeypatch):
    runtime = SimpleNamespace(render=lambda: rendered.append(True))
    rendered = []
    monkeypatch.setattr(dashboard, "_build_runtime", lambda: runtime)
    monkeypatch.setattr("streamlit.runtime.scriptrunner.get_script_run_ctx", lambda: object())

    dashboard.run_dashboard()

    assert rendered == [True]


def test_run_dashboard_returns_when_context_check_fails(monkeypatch):
    runtime = SimpleNamespace(render=lambda: rendered.append(True))
    rendered = []
    monkeypatch.setattr(dashboard, "_build_runtime", lambda: runtime)

    def broken_ctx():
        raise RuntimeError("no streamlit")

    monkeypatch.setattr("streamlit.runtime.scriptrunner.get_script_run_ctx", broken_ctx)

    assert dashboard.run_dashboard() is None
    assert rendered == []


def test_run_dashboard_cached_renders_runtime(monkeypatch):
    runtime = SimpleNamespace(render=lambda: rendered.append(True))
    rendered = []
    monkeypatch.setattr(dashboard, "_get_or_create_runtime", lambda: runtime)

    dashboard.run_dashboard_cached()

    assert rendered == [True]


def test_run_dashboard_cached_shows_render_error(monkeypatch):
    class _St:
        def __init__(self):
            self.errors = []
            self.exceptions = []

        def error(self, text):
            self.errors.append(text)

        def exception(self, exc):
            self.exceptions.append(exc)

    st = _St()

    def broken_render():
        raise RuntimeError("render exploded")

    monkeypatch.setattr(
        dashboard, "_get_or_create_runtime", lambda: SimpleNamespace(render=broken_render)
    )
    monkeypatch.setattr(dashboard, "_safe_import_streamlit", lambda: st)

    dashboard.run_dashboard_cached()

    assert st.errors == ["Dashboard render failed. Check logs for details."]
    assert isinstance(st.exceptions[0], RuntimeError)


def test_run_dashboard_cached_survives_streamlit_error_failure(monkeypatch):
    def broken_render():
        raise RuntimeError("render exploded")

    def broken_import():
        raise RuntimeError("streamlit unavailable")

    monkeypatch.setattr(
        dashboard, "_get_or_create_runtime", lambda: SimpleNamespace(render=broken_render)
    )
    monkeypatch.setattr(dashboard, "_safe_import_streamlit", broken_import)

    dashboard.run_dashboard_cached()
