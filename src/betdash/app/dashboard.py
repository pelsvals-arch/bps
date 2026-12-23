"""Streamlit dashboard runtime.

The dashboard starts background collector and trainer workers once per process
and keeps them running while the dashboard is open. Workers are created through
``st.cache_resource`` so Streamlit reruns do not create duplicates.
"""

from __future__ import annotations

import atexit
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

from betdash.analytics import prediction_outcomes  # noqa: E402
from betdash.analytics.forecast_quality import forecast_quality_report  # noqa: E402
from betdash.analytics.settled_metrics import settled_prediction_report  # noqa: E402
from betdash.backtest.clv import clv_report  # noqa: E402
from betdash.config import Settings  # noqa: E402
from betdash.db.repository import Repository  # noqa: E402
from betdash.ingest.collector import Collector  # noqa: E402
from betdash.live import fetch_live_events_cached  # noqa: E402
from betdash.models.trainer import Trainer  # noqa: E402
from betdash.normalize import EntityRegistry  # noqa: E402
from betdash.risk.engine import ExposureState, RiskEngine  # noqa: E402
from betdash.tennis.markets import canonical_tennis_market  # noqa: E402

TENNIS_ONLY_SPORT = "tennis"


from betdash.analytics.edge import prediction_edge_lookup  # noqa: E402
from betdash.app.dashboard_helpers import (  # noqa: E402
    SCORE_MARKET_MAX_AGE_HOURS as SCORE_MARKET_MAX_AGE_HOURS,
)
from betdash.app.dashboard_helpers import (  # noqa: E402,F401
    _distribution_time_key as _distribution_time_key,
)
from betdash.app.dashboard_helpers import score_market_rows as score_market_rows  # noqa: E402,F401
from betdash.app.dashboard_helpers import (  # noqa: E402,F401
    snapshot_state_badges as snapshot_state_badges,
)
from betdash.app.dashboard_helpers import tennis_only as tennis_only  # noqa: E402,F401
from betdash.tennis.evaluation import (  # noqa: E402
    line_market_report,
    segment_calibration_report,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# Rerun-level cache for expensive read models. The runtime object survives
# Streamlit reruns (st.cache_resource), so a short TTL removes repeated
# full-table reads within one browsing session without hiding worker updates
# for longer than one poll cycle (POLL_SECONDS default is 120s).
READ_CACHE_TTL_SEC = 30.0
READ_CACHE_MAX_ENTRIES = 32


def format_msk(value: Any) -> str:
    """Format an ISO timestamp or datetime in Moscow time for display."""
    if value in (None, ""):
        return "—"
    try:
        if isinstance(value, datetime):
            dt = value
        else:
            text = str(value).strip().replace("Z", "+00:00")
            dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m %H:%M MSK")
    except (TypeError, ValueError, OverflowError):
        return "—"


def _with_msk_times(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for row in rows:
        copy = dict(row)
        for key in ("start_at", "observed_at", "event_start_at", "settled_at"):
            if key in copy:
                copy[f"{key}_msk"] = format_msk(copy[key])
        result.append(copy)
    return result


def _safe_import_streamlit():
    import streamlit as st  # type: ignore

    return st


def _safe_import_plotly_express():
    import plotly.express as px  # type: ignore

    return px


def default_adapters(settings: Settings) -> list[Any]:
    """Build default public adapters.

    Imports are local so smoke checks/tests can patch runtime construction without
    importing every adapter dependency chain at module import time.
    """

    adapters: list[Any] = []
    try:
        from betdash.adapters.json_family import JsonFamilyAdapter

        for bookmaker in ("fonbet",):
            try:
                adapters.append(JsonFamilyAdapter(bookmaker=bookmaker, settings=settings))
            except Exception:
                logger.debug(
                    "dashboard: failed to load JsonFamilyAdapter %s", bookmaker, exc_info=True
                )
                continue
    except Exception:
        logger.debug("dashboard: failed to load json_family module", exc_info=True)
    try:
        from betdash.adapters.marathon import MarathonAdapter

        adapters.append(MarathonAdapter(settings=settings))
    except Exception:
        logger.debug("dashboard: failed to load MarathonAdapter", exc_info=True)
    try:
        from betdash.adapters.winline import WinlineAdapter

        adapters.append(WinlineAdapter(settings=settings))
    except Exception:
        logger.debug("dashboard: failed to load WinlineAdapter", exc_info=True)
    try:
        from betdash.adapters.polymarket import PolymarketAdapter

        adapters.append(PolymarketAdapter(settings=settings))
    except Exception:
        logger.debug("dashboard: failed to load PolymarketAdapter", exc_info=True)
    return adapters


@dataclass
class StreamlitRuntime:
    """Process-local dashboard runtime owning workers and read models."""

    settings: Settings = field(default_factory=Settings)
    repository: Repository | None = None
    collector: Collector | None = None
    trainer: Trainer | None = None
    adapters: list[Any] = field(default_factory=list)
    registry: EntityRegistry = field(default_factory=EntityRegistry.default)
    risk_engine: RiskEngine | None = None
    started: bool = False
    _start_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _atexit_registered: bool = field(default=False, repr=False)
    _worker_lock_path: Path | None = field(default=None, repr=False)
    _worker_lock_held: bool = field(default=False, repr=False)
    _read_cache: dict[Any, tuple[float, Any]] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.repository is None:
            self.repository = Repository(self.settings.db_path)
        if self.risk_engine is None:
            self.risk_engine = RiskEngine(self.settings)
        if not self.adapters:
            self.adapters = default_adapters(self.settings)
        if self.collector is None:
            self.collector = Collector(self.settings, self.repository, self.adapters, self.registry)
        if self.trainer is None:
            self.trainer = Trainer(self.repository, self.settings, heavy_work=False)

    def clear_read_cache(self) -> None:
        """Drop cached read-model results (used by tests and after imports)."""
        cache = getattr(self, "_read_cache", None)
        if cache is not None:
            cache.clear()

    def _cached_read(self, key: Any, compute: Any) -> Any:
        """Return ``compute()`` behind a short TTL cache.

        Feed data is already up to one poll cycle stale by design, so a small
        TTL only avoids recomputing the same aggregation on every rerun.
        Uses ``getattr`` so runtimes built without ``__post_init__`` (tests)
        still work.
        """
        now = time.monotonic()
        cache = getattr(self, "_read_cache", None)
        if cache is None:
            cache = {}
            self._read_cache = cache
        entry = cache.get(key)
        if entry is not None and now - entry[0] < READ_CACHE_TTL_SEC:
            return entry[1]
        value = compute()
        if len(cache) >= READ_CACHE_MAX_ENTRIES:
            cache.clear()
        cache[key] = (now, value)
        return value

    def _acquire_worker_lock(self) -> bool:
        # Local import: the worker module imports default_adapters from here.
        from betdash.app.worker import acquire_worker_lock, worker_lock_path

        lock_path = worker_lock_path(self.settings.db_path)
        try:
            acquired = acquire_worker_lock(lock_path)
        except (OSError, RuntimeError):
            logger.warning("dashboard: failed to acquire worker lock %s", lock_path, exc_info=True)
            return False
        if not acquired:
            logger.info(
                "dashboard: worker lock %s held by another process; workers stay off",
                lock_path,
            )
            return False
        self._worker_lock_path = lock_path
        self._worker_lock_held = True
        return True

    def _release_worker_lock(self) -> None:
        path = self._worker_lock_path
        if not self._worker_lock_held or path is None:
            return
        from betdash.app.worker import release_worker_lock

        release_worker_lock(path)
        self._worker_lock_held = False
        self._worker_lock_path = None

    def start_workers(self) -> None:
        """Start collector and trainer once. Safe to call repeatedly."""

        if not self.settings.dashboard_workers_enabled:
            return
        with self._start_lock:
            if self.started:
                return
            if not self._acquire_worker_lock():
                return
            try:
                if self.collector is not None:
                    self.collector.start()
                if self.trainer is not None:
                    self.trainer.start()
            except Exception:
                self._release_worker_lock()
                raise
            self.started = True
            if not self._atexit_registered:
                atexit.register(self.stop_workers)
                self._atexit_registered = True

    def stop_workers(self) -> None:
        with self._start_lock:
            if not self.started:
                self._release_worker_lock()
                return
            try:
                if self.collector is not None:
                    self.collector.stop()
            finally:
                try:
                    if self.trainer is not None:
                        self.trainer.stop()
                finally:
                    self._release_worker_lock()
                    self.started = False

    # --- read models for screens / checks ---

    def adapter_status(self) -> list[dict[str, Any]]:
        repo = self.repository
        if repo is None:
            rows = []
        elif hasattr(repo, "list_adapter_health"):
            rows = repo.list_adapter_health()
        else:
            rows = repo.adapter_health()
        correction_counts = (
            repo.correction_counts_by_bookmaker()
            if repo is not None and hasattr(repo, "correction_counts_by_bookmaker")
            else {}
        )
        model_version = self.training_status()["features_version"]
        return [
            {
                "bookmaker": r.bookmaker,
                "status": r.status,
                "last_success": r.last_success.isoformat() if r.last_success else None,
                "error_count": r.error_count,
                "adapter_version": r.adapter_version,
                "last_error": getattr(r, "last_error", None),
                "rows_last_poll": getattr(r, "rows_last_poll", None),
                "payload_hash": getattr(r, "payload_hash", None),
                "freshness_sec": getattr(r, "freshness_sec", None),
                "correction_count": int(correction_counts.get(r.bookmaker, 0)),
                "model_version": model_version,
            }
            for r in list(rows or [])
        ]

    def training_status(self) -> dict[str, Any]:
        trainer = self.trainer
        return {
            "started": self.started,
            "last_run_id": trainer.last_run_id if trainer is not None else None,
            "features_version": getattr(trainer, "_state", {}).get("features_version")
            if trainer is not None
            else None,
            "processed_count": getattr(trainer, "_state", {}).get("processed_count", 0)
            if trainer is not None
            else 0,
        }

    def check(self) -> dict[str, Any]:
        """Lightweight smoke check payload; no browser required."""
        return {
            "ok": True,
            "workers_started": self.started,
            "adapters": self.adapter_status(),
            "training": self.training_status(),
            "db_path": self.settings.db_path,
            "poll_seconds": self.settings.poll_seconds,
        }

    @staticmethod
    def _event_label(event: Any) -> str:
        parts = getattr(event, "participant_ids", None) or ()
        names: list[str] = []
        for p in parts:
            text = str(p)
            for prefix in ("name:", "unresolved:", "ambiguous:", "resolved:"):
                if text.startswith(prefix):
                    text = text[len(prefix) :]
                    break
            text = text.replace("_", " ").strip()
            if text:
                names.append(text.title() if text.islower() else text)
        if names:
            label = " — ".join(names)
        else:
            label = str(getattr(event, "event_uid", "unknown"))
        start = getattr(event, "start_at", None)
        if start is not None:
            try:
                label += f" ({start:%Y-%m-%d %H:%M UTC})"
            except Exception:
                logger.debug("dashboard: failed to format event start", exc_info=True)
        return label

    def _event_labels(self, events: list[Any]) -> dict[str, str]:
        return {e.event_uid: self._event_label(e) for e in events}

    @staticmethod
    def _offer_label(event: Any, market: str, line: float | None, outcome: str) -> str:
        label = StreamlitRuntime._event_label(event).split(" (", 1)[0]
        names = [part.strip() for part in label.split("—") if part.strip()]
        side = (
            0
            if outcome in {"p1", "p1_over", "p1_under"}
            else 1
            if outcome in {"p2", "p2_over", "p2_under"}
            else -1
        )
        player = names[side] if 0 <= side < len(names) else label
        market_key = canonical_tennis_market(str(market))
        shown_line = (
            -line
            if (line is not None and side == 1 and market_key in {"game_handicap", "set_handicap"})
            else line
        )
        if shown_line is None:
            line_text = ""
        elif shown_line >= 0 and side == 1 and market_key in {"game_handicap", "set_handicap"}:
            line_text = f"+{shown_line:g}"
        else:
            line_text = f"{shown_line:g}"
        totals = {
            "total_games": "Тотал игр",
            "total_sets": "Тотал сетов",
            "set_total": "Тотал сетов",
        }
        if market_key in totals:
            direction = "больше" if outcome in {"over", "p1_over", "p2_over"} else "меньше"
            return f"{totals[market_key]} {direction} {line_text}".strip()
        if market_key == "match_winner":
            return f"Победа {player}".strip()
        if market_key in {"game_handicap", "set_handicap"}:
            prefix = "Фора по сетам" if market_key == "set_handicap" else "Фора"
            return f"{prefix} {player} {line_text}".strip()
        return f"{market_key} {line_text} {outcome}".strip()

    def _finished_event_uids(self, repo: Any) -> set[str]:
        """Event uids that already have a stored result (finished matches)."""
        finished: set[str] = set()
        try:
            with repo.connection(read_only=True) as conn:
                rows = conn.execute("SELECT DISTINCT event_uid FROM results").fetchall()
            finished |= {str(row[0] or "") for row in rows}
        except Exception:
            results = getattr(repo, "results", None)
            if results is not None:
                try:
                    rows = results()
                except Exception:
                    logger.debug("dashboard: failed to read results for filtering", exc_info=True)
                else:
                    finished |= {str(row.get("event_uid") or "") for row in rows}
        linked = getattr(repo, "linked_prediction_event_uids", None)
        if linked is not None:
            try:
                finished |= {str(uid) for uid in linked()}
            except Exception:
                logger.debug("dashboard: failed to read result links", exc_info=True)
        return finished - {""}

    def _active_events(self, events: list[Any], now: datetime | None = None) -> list[Any]:
        """Keep matches that are live or still in the future.

        A match is considered live for ``SCORE_MARKET_MAX_AGE_HOURS`` after its
        scheduled start; older start times are stale dashboard noise. Events
        without a start time are kept because they cannot be proven stale.
        """
        reference = now or datetime.now(timezone.utc)
        cutoff = reference - timedelta(hours=SCORE_MARKET_MAX_AGE_HOURS)
        active: list[Any] = []
        for event in events:
            start = getattr(event, "start_at", None)
            if start is None:
                active.append(event)
                continue
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            if start >= cutoff:
                active.append(event)
        return active

    @staticmethod
    def _fill_feed_movements(
        repo: Any,
        movement_rows: list[
            tuple[dict[str, Any], tuple[str, str | None, str | None, float | None]]
        ],
        history_requests: list[tuple[str, str | None, str | None, float | None]],
    ) -> None:
        """Fill movement fields with one batched history read instead of N+1."""
        if not movement_rows:
            return
        histories: dict[tuple[Any, ...], list[Any]] = {}
        use_legacy = True
        batch_loader = getattr(repo, "snapshot_history_many", None)
        if batch_loader is not None:
            try:
                histories = batch_loader(history_requests, limit=120)
                use_legacy = False
            except Exception:
                logger.debug("dashboard: batched history lookup failed", exc_info=True)
        for row, key in movement_rows:
            hist = histories.get(key, [])
            if use_legacy:
                try:
                    hist = repo.snapshot_history(
                        key[0], market=key[1], outcome=key[2], line=key[3], limit=120
                    )
                except Exception:
                    logger.debug("dashboard: failed to read movement history", exc_info=True)
                    continue
            if len(hist) < 2:
                continue
            try:
                from betdash.analytics.market_metrics import movement_delta, movement_windows

                md = movement_delta(hist[0].odds_decimal, hist[-1].odds_decimal)
                row["movement_abs"] = round(md["abs"], 4) if md["abs"] is not None else None
                row["movement_%"] = round(md["pct"] * 100, 2) if md["pct"] is not None else None
                mw = movement_windows(
                    [
                        (h.observed_at, h.odds_decimal)
                        for h in hist
                        if getattr(h, "observed_at", None)
                    ],
                    windows_min=[5, 60],
                )
                value = mw.get("60m_pct")
                row["movement_60m_%"] = round(value, 2) if value is not None else None
            except Exception:
                logger.debug("dashboard: failed to compute movement metrics", exc_info=True)

    def opportunity_feed(self) -> list[dict[str, Any]]:
        cached = self._cached_read("opportunity_feed", self._opportunity_feed_uncached)
        return list(cached)

    def _opportunity_feed_uncached(self) -> list[dict[str, Any]]:
        repo = self.repository
        if repo is None:
            return []
        try:
            from betdash.markets.consensus import consensus_prob
        except Exception:
            logger.debug("dashboard: failed to import consensus_prob", exc_info=True)
            consensus_prob = None  # type: ignore[assignment]

        cutoff = datetime.now(timezone.utc) - timedelta(hours=SCORE_MARKET_MAX_AGE_HOURS)
        try:
            events = repo.events_for_resolution(sports=[TENNIS_ONLY_SPORT], start_at_after=cutoff)
        except TypeError:
            try:
                events = repo.events_for_resolution(sports=[TENNIS_ONLY_SPORT])
            except TypeError:
                events = tennis_only(repo.events_for_resolution())
        finished = self._finished_event_uids(repo)
        events = [e for e in events if e.event_uid not in finished]
        events = self._active_events(events)
        labels = self._event_labels(events)
        feed: list[dict[str, Any]] = []
        history_requests: list[tuple[str, str | None, str | None, float | None]] = []
        movement_rows: list[
            tuple[dict[str, Any], tuple[str, str | None, str | None, float | None]]
        ] = []
        now = datetime.now(timezone.utc)
        quote_max_age_sec = 900.0

        selected = events[:80]
        try:
            try:
                edge_lookup = prediction_edge_lookup(
                    repo, event_uids=[e.event_uid for e in selected]
                )
            except TypeError:
                edge_lookup = prediction_edge_lookup(repo)
        except Exception:
            logger.debug("dashboard: prediction edge lookup failed", exc_info=True)
            edge_lookup = {}

        event_uids = [e.event_uid for e in selected]
        try:
            snaps_by_event = repo.last_snapshots_many(event_uids)
        except Exception:
            snaps_by_event = {uid: repo.last_snapshots(uid) for uid in event_uids}
        for event in selected:
            snaps = [
                s for s in snaps_by_event.get(event.event_uid, []) if getattr(s, "market", None)
            ]
            by_market: dict[tuple[str, float | None], list[Any]] = {}
            for snap in snaps:
                line = getattr(snap, "line", None)
                key = (str(snap.market), float(line) if line is not None else None)
                by_market.setdefault(key, []).append(snap)

            for (market, line), msnaps in by_market.items():
                by_outcome: dict[str, list[Any]] = {}
                for snap in msnaps:
                    by_outcome.setdefault(str(snap.outcome), []).append(snap)

                observed_at = max(
                    (s.observed_at for s in msnaps if getattr(s, "observed_at", None)), default=None
                )
                quote_freshness_sec = (
                    (now - observed_at).total_seconds() if observed_at is not None else None
                )
                quote_stale = quote_freshness_sec is None or quote_freshness_sec > quote_max_age_sec
                outcomes_data: list[dict[str, Any]] = []
                best_prices: list[float] = []
                for outcome, osnaps in by_outcome.items():
                    best = max((float(r.odds_decimal) for r in osnaps), default=None)
                    if best is not None:
                        best_prices.append(best)
                    best_bk = None
                    if best is not None:
                        for r in osnaps:
                            if float(r.odds_decimal) == best:
                                best_bk = str(r.bookmaker)
                                break
                    c_prob, coverage = (0.0, 0)
                    if consensus_prob is not None:
                        try:
                            c_prob, coverage = consensus_prob(msnaps, outcome)
                        except Exception:
                            logger.debug("dashboard: consensus_prob failed", exc_info=True)
                            c_prob, coverage = (0.0, 0)
                    edge = (best * c_prob - 1.0) if (best is not None and c_prob > 0) else None
                    edge_result = edge_lookup.get((event.event_uid, str(market), line, outcome))
                    outcomes_data.append(
                        {
                            "outcome": outcome,
                            "consensus_prob": float(c_prob),
                            "coverage_books": int(coverage),
                            "best_odds": best,
                            "best_bookmaker": best_bk,
                            "edge": edge,
                            "model_prob": edge_result.model_prob if edge_result else None,
                            "model_edge": edge_result.model_edge if edge_result else None,
                            "edge_status": edge_result.status if edge_result else "no_model",
                            "freshness_sec": edge_result.freshness_sec if edge_result else None,
                        }
                    )
                market_margin = (
                    (sum(1.0 / p for p in best_prices) - 1.0) if len(best_prices) >= 2 else None
                )

                # weighted pick: highest consensus prob when coverage is adequate; else highest best odds
                with_cov = [
                    o for o in outcomes_data if o["coverage_books"] >= 1 and o["consensus_prob"] > 0
                ]
                if with_cov:
                    pick = max(with_cov, key=lambda o: (o["consensus_prob"], o["edge"] or -999))
                    pick_basis = "consensus"
                else:
                    pick = max(outcomes_data, key=lambda o: o["best_odds"] or 0.0)
                    pick_basis = "best_odds_fallback"

                best_edge = pick["edge"]
                model_edge = pick.get("model_edge")
                signal_edge = model_edge if pick.get("edge_status") == "ok" else best_edge
                signal = "no_edge"
                if quote_stale:
                    signal = "stale_quote"
                elif signal_edge is not None and pick["coverage_books"] >= 1:
                    if signal_edge >= 0.05:
                        signal = "value"
                    elif signal_edge > 0:
                        signal = "small_edge"
                elif pick["coverage_books"] < 1:
                    signal = "low_coverage"

                probs_summary = " | ".join(
                    f"{o['outcome']}: {o['consensus_prob'] * 100:.1f}%"
                    for o in sorted(outcomes_data, key=lambda x: x["consensus_prob"], reverse=True)
                    if o["consensus_prob"] > 0
                )
                odds_summary = " | ".join(
                    f"{o['outcome']}: {o['best_odds']:.3g}"
                    + (f" ({o['best_bookmaker']})" if o["best_bookmaker"] else "")
                    for o in sorted(outcomes_data, key=lambda x: x["best_odds"] or 0, reverse=True)
                    if o["best_odds"] is not None
                )

                # Movement is filled in one batched pass after the loop; doing
                # it inline opened a separate SQLite cursor for every row.
                movement_key = (event.event_uid, str(market), str(pick["outcome"]), line)
                history_requests.append(movement_key)
                row: dict[str, Any] = {
                    "event": labels.get(event.event_uid, event.event_uid),
                    "sport": event.sport,
                    "league": event.league,
                    "start_at": event.start_at.isoformat() if event.start_at else None,
                    "market": market,
                    "line": line,
                    "offer": self._offer_label(event, str(market), line, str(pick["outcome"])),
                    "pick_outcome": pick["outcome"],
                    "pick_prob_%": round(pick["consensus_prob"] * 100, 1)
                    if pick["consensus_prob"] > 0
                    else None,
                    "pick_best_odds": pick["best_odds"],
                    "pick_bookmaker": pick["best_bookmaker"],
                    "edge_%": round(pick["edge"] * 100, 2) if pick["edge"] is not None else None,
                    "model_prob": pick.get("model_prob"),
                    "model_edge_%": round(pick["model_edge"] * 100, 2)
                    if pick.get("model_edge") is not None
                    else None,
                    "edge_status": pick.get("edge_status", "no_model"),
                    "model_freshness_sec": pick.get("freshness_sec"),
                    "market_margin_%": round(market_margin * 100, 2)
                    if market_margin is not None
                    else None,
                    "movement_abs": None,
                    "movement_%": None,
                    "movement_60m_%": None,
                    "signal": signal,
                    "coverage_books": pick["coverage_books"],
                    "pick_basis": pick_basis,
                    "probabilities": probs_summary or None,
                    "best_odds_by_outcome": odds_summary or None,
                    "observed_at": observed_at.isoformat() if observed_at else None,
                    "event_uid": event.event_uid,
                }
                feed.append(row)
                movement_rows.append((row, movement_key))

        self._fill_feed_movements(repo, movement_rows, history_requests)
        sig_rank = {"value": 0, "small_edge": 1, "low_coverage": 2, "no_edge": 3}
        feed.sort(
            key=lambda r: (
                sig_rank.get(str(r.get("signal", "no_edge")), 9),
                -(float(r.get("edge_%") or -999)),
                -(float(r.get("pick_prob_%") or 0)),
            )
        )
        return feed

    def market_depth(self, event_uid: str | None = None) -> list[dict[str, Any]]:
        cached = self._cached_read(
            ("market_depth", event_uid), lambda: self._market_depth_uncached(event_uid)
        )
        return list(cached)

    def _market_depth_uncached(self, event_uid: str | None = None) -> list[dict[str, Any]]:
        repo = self.repository
        if repo is None:
            return []
        requested = [event_uid] if event_uid else None
        cutoff = (
            None
            if event_uid
            else datetime.now(timezone.utc) - timedelta(hours=SCORE_MARKET_MAX_AGE_HOURS)
        )
        try:
            events = repo.events_for_resolution(
                event_uids=requested, sports=[TENNIS_ONLY_SPORT], start_at_after=cutoff
            )
        except TypeError:
            try:
                events = repo.events_for_resolution(
                    event_uids=requested, sports=[TENNIS_ONLY_SPORT]
                )
            except TypeError:
                events = tennis_only(repo.events_for_resolution())
                if event_uid:
                    events = [e for e in events if e.event_uid == event_uid]
        finished = self._finished_event_uids(repo)
        events = [e for e in events if e.event_uid not in finished]
        events = self._active_events(events)
        labels = self._event_labels(events)
        if not event_uid:
            events = events[:150]
        rows: list[dict[str, Any]] = []
        event_uids = [e.event_uid for e in events]
        try:
            snaps_by_event = repo.last_snapshots_many(event_uids)
        except Exception:
            snaps_by_event = {uid: repo.last_snapshots(uid) for uid in event_uids}
        for event in events:
            by_key: dict[tuple[str, float | None], list[Any]] = {}
            for snap in snaps_by_event.get(event.event_uid, []):
                line = getattr(snap, "line", None)
                key = (str(snap.market), float(line) if line is not None else None)
                by_key.setdefault(key, []).append(snap)

            for (market, line), snaps in by_key.items():
                best_by_outcome: dict[str, tuple[float, str]] = {}
                for snap in snaps:
                    odds = float(snap.odds_decimal)
                    outcome = str(snap.outcome)
                    current = best_by_outcome.get(outcome)
                    if current is None or odds > current[0]:
                        best_by_outcome[outcome] = (odds, str(snap.bookmaker))
                top_outcome, (top_odds, top_bookmaker) = max(
                    best_by_outcome.items(), key=lambda kv: kv[1][0]
                )
                summary = " | ".join(
                    f"{outcome}: {odds:.2f} ({bk})"
                    for outcome, (odds, bk) in sorted(
                        best_by_outcome.items(), key=lambda kv: kv[1][0], reverse=True
                    )
                )
                observed = max(
                    (s.observed_at for s in snaps if getattr(s, "observed_at", None)),
                    default=None,
                )
                rows.append(
                    {
                        "event": labels.get(event.event_uid, event.event_uid),
                        "sport": event.sport,
                        "league": event.league,
                        "start_at": event.start_at.isoformat() if event.start_at else None,
                        "market": market,
                        "line": line,
                        "best_outcome": top_outcome,
                        "best_odds": top_odds,
                        "best_bookmaker": top_bookmaker,
                        "coverage_books": len({str(s.bookmaker) for s in snaps}),
                        "best_odds_by_outcome": summary,
                        "odds_summary": summary,
                        "observed_at": observed.isoformat() if observed else None,
                        "event_uid": event.event_uid,
                    }
                )
        return rows

    def model_predictions(self, limit: int = 200) -> list[dict[str, Any]]:
        cached = self._cached_read(
            ("model_predictions", limit), lambda: self._model_predictions_uncached(limit)
        )
        return list(cached)

    def _model_predictions_uncached(self, limit: int = 200) -> list[dict[str, Any]]:
        repo = self.repository
        if repo is None or not hasattr(repo, "predictions"):
            return []
        try:
            rows = repo.predictions(limit=limit)
        except Exception:
            logger.debug("dashboard: failed to read predictions", exc_info=True)
            return []
        event_uids = [str(r.get("event_uid")) for r in rows if r.get("event_uid")]
        events = []
        try:
            try:
                events = repo.events_for_resolution(
                    event_uids=event_uids, sports=[TENNIS_ONLY_SPORT]
                )
            except TypeError:
                events = repo.events_for_resolution()
        except Exception:
            logger.debug("dashboard: failed to read events for predictions", exc_info=True)
            events = []
        # Finished and stale matches must never appear among active views.
        finished_events = self._finished_event_uids(repo)
        events = [e for e in events if e.event_uid not in finished_events]
        events = self._active_events(events)
        labels = self._event_labels(events)
        by_uid = {e.event_uid: e for e in events}
        active_uids = set(by_uid)
        out = []
        for r in rows:
            uid = str(r.get("event_uid"))
            if uid not in active_uids:
                continue
            ev = by_uid.get(uid)
            out.append(
                {
                    "event": labels.get(uid, uid),
                    "sport": getattr(ev, "sport", None),
                    "league": getattr(ev, "league", None),
                    "start_at": getattr(ev.start_at, "isoformat", lambda: None)()
                    if ev and ev.start_at
                    else r.get("event_start_at"),
                    "event_start_at": getattr(ev.start_at, "isoformat", lambda: None)()
                    if ev and ev.start_at
                    else r.get("event_start_at"),
                    "market": r.get("market"),
                    "outcome": r.get("outcome"),
                    "model_prob_%": round(float(r.get("model_prob", 0)) * 100, 2),
                    "odds_decimal": r.get("odds_decimal"),
                    "model_run_id": r.get("model_run_id"),
                    "observed_at": r.get("observed_at"),
                    "reasons": r.get("reasons") if isinstance(r.get("reasons"), list) else [],
                    "event_uid": uid,
                }
            )
        return tennis_only(out)

    def model_diagnostics(self) -> dict[str, Any]:
        repo = self.repository
        if repo is None:
            return {"runs": [], "training": self.training_status(), "predictions": []}
        rows = []
        try:
            with repo.connection() as conn:
                rows = conn.execute(
                    "SELECT run_id, features_version, created_at, metrics_json FROM model_runs ORDER BY created_at DESC LIMIT 20"
                ).fetchall()
        except Exception:
            logger.debug("dashboard: failed to read model_runs", exc_info=True)
            rows = []
        runs = []
        for row in rows:
            metrics = {}
            try:
                import json

                metrics = json.loads(row["metrics_json"] or "{}")
            except Exception:
                logger.debug(
                    "dashboard: failed to parse metrics_json for run %s",
                    row["run_id"],
                    exc_info=True,
                )
                metrics = {}
            runs.append(
                {
                    "run_id": row["run_id"],
                    "features_version": row["features_version"],
                    "created_at": row["created_at"],
                    "metrics": metrics,
                }
            )
        evaluation_pairs: list[dict[str, Any]] = []
        try:
            settled = self.backtest_lab().get("report")
            for pred in settled.predictions if settled is not None else []:
                observed_at = getattr(pred, "observed_at", None)
                evaluation_pairs.append(
                    {
                        "league": getattr(pred, "league", "unknown"),
                        "market": getattr(pred, "market", "match_winner"),
                        "line": getattr(pred, "line", None),
                        "distribution": {"p1": float(getattr(pred, "model_prob", 0.5))},
                        "actual": int(getattr(pred, "actual", 0)),
                        "observed_at": observed_at.isoformat() if observed_at is not None else None,
                        "market_probability": getattr(pred, "market_prob", None),
                        "market_odds": getattr(pred, "odds_decimal", None),
                    }
                )
        except Exception:
            logger.debug("dashboard: failed to build evaluation pairs", exc_info=True)
        return {
            "runs": runs,
            "training": self.training_status(),
            "predictions": self.model_predictions(limit=100),
            "evaluation_pairs": evaluation_pairs,
        }

    def backtest_lab(self) -> dict[str, Any]:
        repo = self.repository
        if repo is None:
            return {
                "report": None,
                "summary": {},
                "n_events": 0,
                "n_results": 0,
                "paper_only": True,
            }
        result = settled_prediction_report(repo)
        # Only the row counts are displayed; materialising 36k event objects
        # and 36k result dicts on every render is pure overhead.
        n_events = n_results = 0
        try:
            with repo.connection(read_only=True) as conn:
                n_events = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM canonical_events WHERE sport = ?",
                        (TENNIS_ONLY_SPORT,),
                    ).fetchone()[0]
                )
                n_results = int(conn.execute("SELECT COUNT(*) FROM results").fetchone()[0])
        except Exception:
            logger.debug("dashboard: failed to count backtest rows", exc_info=True)
            n_results = len(repo.results())
            try:
                n_events = len(repo.events_for_resolution(sports=[TENNIS_ONLY_SPORT]))
            except TypeError:
                n_events = len(tennis_only(repo.events_for_resolution()))
        return {
            "report": result["report"],
            "summary": {k: v for k, v in result.items() if k != "report"},
            "n_events": n_events,
            "n_results": n_results,
            "paper_only": True,
        }

    def clv_summary(self) -> dict[str, Any]:
        """Per-market CLV aggregates plus the overall summary."""
        repo = self.repository
        if repo is None:
            return {"overall": {}, "by_market": {}, "by_odds_bucket": {}}
        try:
            return clv_report(repo, min_samples=1)
        except Exception:
            logger.debug("dashboard: failed to build CLV report", exc_info=True)
            return {"overall": {}, "by_market": {}, "by_odds_bucket": {}}

    def risk_panel(self) -> dict[str, Any]:
        if self.repository is None:
            health = []
        elif hasattr(self.repository, "list_adapter_health"):
            health = self.repository.list_adapter_health()
        else:
            health = self.repository.adapter_health()
        state = ExposureState(daily_loss=0.0)
        # Paper exposure only; no execution.
        # NOTE: RiskEngine.evaluate() uses max(ExposureState.daily_loss, report.loss)
        # when state is passed to avoid stale-state bypass; keep state current anyway.
        return {
            "paper_only": True,
            "max_daily_loss": self.settings.max_daily_loss,
            "risk_policy": "max(state.daily_loss, report.loss) when state passed; no execution",
            "adapter_health": [
                {"bookmaker": h.bookmaker, "status": h.status, "error_count": h.error_count}
                for h in list(health or [])
            ],
            "exposure_state": {
                "daily_loss": state.daily_loss,
                "event_exposure": dict(state.event_exposure),
                "league_exposure": dict(state.league_exposure),
                "sport_exposure": dict(state.sport_exposure),
            },
        }

    # --- Streamlit rendering ---

    def render(self) -> None:
        st = _safe_import_streamlit()
        px = _safe_import_plotly_express()
        st.set_page_config(page_title="BetDash", layout="wide")
        st.title("BetDash Tennis — local tennis research dashboard")
        st.warning(
            "Симуляция/исследование только. Не рекомендация ставки и не автоматическое исполнение. "
            "EV/ROI/edge на малой выборке нестабильны; проверяйте калибровку, CLV и покрытие рынка.",
            icon="⚠️",
        )
        st.caption("Paper/simulation only. No betting execution. Public pre-match data.")

        pages = {
            "Live scoreboard": self._render_live_scoreboard,
            "Opportunity feed": self._render_opportunity_feed,
            "Market depth": self._render_market_depth,
            "Score markets": self._render_score_markets,
            "Model diagnostics": self._render_model_diagnostics,
            "Prediction accuracy": self._render_prediction_accuracy,
            "Backtest lab": self._render_backtest_lab,
            "Data health": self._render_data_health,
            "Risk panel": self._render_risk_panel,
        }
        page = st.sidebar.radio("Screen", list(pages.keys()))
        st.sidebar.write("Training:", self.training_status())
        pages[page](st, px)

    def _render_prediction_accuracy(self, st: Any, px: Any) -> None:
        st.header("Prediction accuracy")
        st.caption(
            "Оценка сохранённых прогнозов: исторические рассчитанные исходы, не OOF. Brier, log-loss, hit rate и CLV."
        )
        if self.repository is None:
            st.info("Repository is not configured.")
            return
        report = forecast_quality_report(self.repository)
        if not report.get("n_settled"):
            st.info("Settled prediction outcomes are not available yet.")
            st.warning(
                str(report.get("warning") or "Historical predictions only, not out-of-sample.")
            )
            return
        rows = _with_msk_times(prediction_outcomes(self.repository))
        if not rows:
            st.info("Settled prediction outcomes are not available yet.")
            return
        import pandas as pd

        df = pd.DataFrame(list(rows))
        st.metric("Settled", len(df))
        # Aggregate calibration only over winner markets; line markets carry
        # different base rates and would distort the headline numbers.
        winner_df = df[df["market"] == "match_winner"] if "market" in df.columns else df
        actual_mean = cast(
            pd.Series, pd.to_numeric(winner_df.get("actual"), errors="coerce")
        ).mean()
        brier_mean = cast(pd.Series, pd.to_numeric(winner_df.get("brier"), errors="coerce")).mean()
        st.metric(
            "Paired-outcome hit rate",
            f"{float(actual_mean) * 100:.1f}%" if pd.notna(actual_mean) else "n/a",  # type: ignore[arg-type]
            help="Share of settled p1/p2 outcome rows; with two outcomes this baseline is about 50%.",
        )
        st.caption(
            "Hit rate below ~50% on two-way outcomes is not automatically good; compare Brier/log-loss and market parity."
        )
        st.metric("Mean Brier", f"{float(brier_mean):.4f}" if pd.notna(brier_mean) else "n/a")  # type: ignore[arg-type]
        by_market = report.get("by_market") or {}
        if by_market:
            st.subheader("By market")
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "market": market_name,
                            "n": agg.get("n"),
                            "brier": agg.get("brier"),
                            "log_loss": agg.get("log_loss"),
                            "ece": agg.get("ece"),
                        }
                        for market_name, agg in sorted(by_market.items())
                    ]
                ),
                width="stretch",
            )
        market = report.get("market") or {}
        if market.get("n"):
            st.metric("Market log-loss", f"{float(market['log_loss_market']):.4f}")
            st.metric("Model log-loss", f"{float(market['log_loss_model']):.4f}")
        by_year = report.get("by_year") or {}
        if by_year:
            year_rows = [
                {
                    "year": year,
                    "n": agg.get("n"),
                    "brier_model": agg.get("brier_model"),
                    "brier_market": agg.get("brier_market"),
                    "delta_log_loss": agg.get("delta_log_loss"),
                }
                for year, agg in sorted(
                    by_year.items(), key=lambda item: (item[0] == "unknown", item[0])
                )
            ]
            st.subheader("Model vs market by year")
            st.dataframe(pd.DataFrame(year_rows), width="stretch")
            st.caption(
                "Negative delta_log_loss means the model beat the de-vigged market that year. "
                "Small yearly samples are noisy; read them as a degradation trend, not a verdict."
            )
        st.caption(str(report.get("warning") or "Historical predictions only, not out-of-sample."))

        clv = self.clv_summary()
        overall = clv.get("overall") or {}
        if overall.get("n"):
            st.metric("Mean CLV", f"{float(overall['mean']) * 100:+.2f}%")
            st.metric("Positive CLV", f"{float(overall['pos_pct']) * 100:.1f}%")
            st.caption(
                "CLV = (1/closing odds) / (1/decision odds) - 1; positive means the "
                "decision price beat the closing price."
            )
        by_market = clv.get("by_market") or {}
        if by_market:
            clv_rows = [
                {
                    "market": market,
                    "n": agg.get("n"),
                    "mean_clv_%": round(float(agg["mean"]) * 100, 2)
                    if agg.get("mean") is not None
                    else None,
                    "median_clv_%": round(float(agg["median"]) * 100, 2)
                    if agg.get("median") is not None
                    else None,
                    "positive_%": round(float(agg["pos_pct"]) * 100, 1)
                    if agg.get("pos_pct") is not None
                    else None,
                }
                for market, agg in sorted(by_market.items())
            ]
            st.subheader("CLV by market")
            st.dataframe(pd.DataFrame(clv_rows), width="stretch")

        cols = [
            c
            for c in [
                "event_uid",
                "outcome",
                "model_prob",
                "actual",
                "brier",
                "log_loss",
                "clv",
                "settled_at_msk",
            ]
            if c in df.columns
        ]
        st.dataframe(df[cols], width="stretch")

    def _render_live_scoreboard(self, st: Any, px: Any) -> None:
        st.header("Live scoreboard")
        st.caption(
            "Публичные live-матчи SofaScore без ключа. Состояния рынков вычислены из счёта: "
            "они не являются букмекерскими линиями или odds, не прогноз и не котировка БК."
        )
        rows = _with_msk_times(fetch_live_events_cached(TENNIS_ONLY_SPORT))
        if not rows:
            st.info("Live-матчи сейчас недоступны или сервис не отвечает.")
            return
        if any(bool(row.get("_stale")) for row in rows):
            st.warning(
                "Показаны устаревшие live-данные: последний удачный ответ сервиса всё ещё в кэше."
            )
        import pandas as pd

        df = pd.DataFrame(rows)
        df["start_at_msk"] = df["start_at"].map(format_msk)

        def score_summary(value: Any) -> str:
            if not isinstance(value, dict):
                return ""
            sets = value.get("sets") or {}
            games = value.get("games") or {}
            points = value.get("points") or {}
            return (
                f"Сеты {sets.get('home', 0)}:{sets.get('away', 0)}; "
                f"игра {games.get('home', 0)}:{games.get('away', 0)}; "
                f"очки {points.get('home', '0')}/{points.get('away', '0')}; "
                f"сет {value.get('current_set', 1)}"
            )

        def market_summary(value: Any, home_name: str = "", away_name: str = "") -> str:
            if not isinstance(value, list):
                return ""
            pieces = []
            for item in value:
                if not isinstance(item, dict):
                    continue
                text = str(item.get("state", ""))
                leader = item.get("leader")
                leader_name = (
                    home_name if leader == "home" else away_name if leader == "away" else ""
                )
                if leader_name:
                    text = f"{leader_name} ведёт {text}"
                pieces.append(f"{item.get('label', item.get('market', ''))}: {text}")
            return " | ".join(pieces)

        if "score" in df.columns:
            df["score_summary"] = df["score"].map(score_summary)
        if "market_states" in df.columns:
            df["market_states"] = [
                market_summary(value, str(row.get("home") or ""), str(row.get("away") or ""))
                for value, row in zip(df["market_states"], df.to_dict("records"))
            ]
        cols = [
            c
            for c in [
                "start_at_msk",
                "tournament",
                "home",
                "away",
                "score_summary",
                "market_states",
                "status",
                "url",
            ]
            if c in df.columns
        ]
        st.dataframe(df[cols], width="stretch")

    def _render_opportunity_feed(self, st: Any, px: Any) -> None:
        st.header("Opportunity feed")
        st.caption(
            "Одна строка = один рынок одного матча. "
            "Pick — исход с максимальной консенсусной вероятностью (devig, >=2 книг) для этого рынка. "
            "Edge = best_odds * consensus_prob - 1. "
            "Это исследовательский индикатор, не рекомендация ставки; реальные результаты зависят от доступа к цене, лимитов и калибровки модели."
        )
        rows = _with_msk_times(self.opportunity_feed())
        if not rows:
            st.info("No snapshots yet. Collector will populate this feed.")
            return
        import pandas as pd

        df = pd.DataFrame(rows)
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Рынки", len(df))
        c2.metric(
            "Value (edge>=5%)", int((df.get("signal") == "value").sum()) if "signal" in df else 0
        )
        c3.metric(
            "Small edge", int((df.get("signal") == "small_edge").sum()) if "signal" in df else 0
        )
        c4.metric(
            "Low coverage", int((df.get("signal") == "low_coverage").sum()) if "signal" in df else 0
        )

        f1, f2, f3, f4 = st.columns(4)
        with f1:
            min_edge = st.number_input("Мин. edge %", value=0.0, step=0.5)
        with f2:
            min_cov = st.number_input("Мин. книг", value=2, min_value=0, step=1)
        with f3:
            min_odds = st.number_input("Мин. odds", value=1.01, min_value=1.01, step=0.05)
        with f4:
            max_odds = st.number_input("Макс. odds", value=50.0, min_value=1.01, step=0.5)

        show_all = st.checkbox("Показать все рынки (включая no_edge/low coverage)", value=False)

        view = cast(pd.DataFrame, df.copy())
        if "sport" in view.columns:
            view = cast(pd.DataFrame, view[view["sport"].astype(str) == TENNIS_ONLY_SPORT])
        if "edge_%" in view.columns:
            edge_vals = cast(pd.Series, pd.to_numeric(view["edge_%"], errors="coerce")).fillna(-999)
            view = cast(pd.DataFrame, view[edge_vals >= float(min_edge)])
        if "coverage_books" in view.columns:
            cov_vals = cast(
                pd.Series, pd.to_numeric(view["coverage_books"], errors="coerce")
            ).fillna(0)
            view = cast(pd.DataFrame, view[cov_vals >= int(min_cov)])
        if "pick_best_odds" in view.columns:
            odds_vals = cast(
                pd.Series, pd.to_numeric(view["pick_best_odds"], errors="coerce")
            ).fillna(0)
            view = cast(pd.DataFrame, view[odds_vals.between(float(min_odds), float(max_odds))])
        if not show_all and "signal" in view.columns:
            view = cast(
                pd.DataFrame,
                view[view["signal"].astype(str).isin(["value", "small_edge", "low_coverage"])],
            )
        if view.empty and not df.empty:
            st.info(
                "Фильтры не оставили ни одного рынка; ниже показан пример без фильтров. "
                "Ослабьте пороги или включите 'Показать все рынки', чтобы увидеть отфильтрованные строки."
            )
            view = df.head(60)

        show_cols = [
            c
            for c in [
                "event",
                "offer",
                "league",
                "start_at_msk",
                "market",
                "line",
                "pick_outcome",
                "pick_prob_%",
                "pick_best_odds",
                "pick_bookmaker",
                "edge_%",
                "signal",
                "coverage_books",
                "probabilities",
                "best_odds_by_outcome",
            ]
            if c in view.columns
        ]
        st.dataframe(view[show_cols] if show_cols else view, width="stretch")

        if not view.empty and {"edge_%", "event"}.issubset(view.columns):
            chart_df = view.dropna(subset=["edge_%"]).copy()
            if not chart_df.empty:
                if "offer" in chart_df.columns:
                    chart_df["label"] = (
                        chart_df["event"].astype(str)
                        + " / "
                        + chart_df["offer"].fillna(chart_df["market"].astype(str))
                    )
                else:
                    chart_df["label"] = (
                        chart_df["event"].astype(str)
                        + " / "
                        + chart_df["market"].astype(str)
                        + " "
                        + chart_df["line"].fillna("").astype(str)
                        + " / "
                        + chart_df["pick_outcome"].astype(str)
                    )
                fig = px.bar(
                    chart_df.head(25),
                    x="label",
                    y="edge_%",
                    color="signal",
                    hover_data=[
                        "pick_prob_%",
                        "pick_best_odds",
                        "pick_bookmaker",
                        "coverage_books",
                        "probabilities",
                    ],
                )
                fig.update_layout(xaxis_tickangle=-35, height=450, yaxis_title="Edge %")
                st.plotly_chart(fig, width="stretch")

    def _render_market_depth(self, st: Any, px: Any) -> None:
        st.header("Market depth")
        rows = _with_msk_times(self.market_depth())
        if not rows:
            st.info("No market depth available yet.")
            return
        import pandas as pd

        df = cast(pd.DataFrame, pd.DataFrame(rows))
        if "event" in df.columns:
            options = sorted(df["event"].dropna().unique().tolist())
            selected = st.selectbox("Event", options)
            df = cast(pd.DataFrame, df[df["event"] == selected])
        if "market" in df.columns:
            mopts = ["all"] + sorted(df["market"].dropna().astype(str).unique().tolist())
            msel = st.selectbox("Market", mopts)
            if msel != "all":
                df = cast(pd.DataFrame, df[df["market"].astype(str) == msel])
        if "line" in df.columns:
            lopts = ["all"] + [str(x) for x in sorted(df["line"].dropna().unique().tolist())]
            lsel = st.selectbox("Line", lopts)
            if lsel != "all":
                try:
                    df = cast(pd.DataFrame, df[df["line"].astype(float) == float(lsel)])
                except Exception:
                    logger.debug("dashboard: line filter fallback to string compare", exc_info=True)
                    df = cast(pd.DataFrame, df[df["line"].astype(str) == lsel])
        show_cols = [
            c
            for c in [
                "event",
                "market",
                "line",
                "best_outcome",
                "best_odds",
                "best_bookmaker",
                "coverage_books",
                "best_odds_by_outcome",
                "start_at_msk",
                "observed_at_msk",
            ]
            if c in df.columns
        ]
        st.dataframe(df[show_cols] if show_cols else df, width="stretch")

    def _latest_score_run_id(self) -> str | None:
        """Newest model run id, so the screen does not parse every stored run.

        Older runs stay in the database as history; loading all of them costs
        hundreds of megabytes of JSON per render.
        """
        loader = getattr(self.repository, "model_runs", None)
        if loader is None:
            return None
        try:
            runs = loader(limit=1)
        except Exception:
            logger.debug("could not read model runs", exc_info=True)
            return None
        for run in runs or []:
            run_id = str(run.get("run_id") or "").strip()
            if run_id:
                return run_id
        return None

    def _render_score_markets(self, st: Any, px: Any) -> None:
        st.header("Score markets")
        st.caption(
            "Одна строка = матч/рынок/линия. Вероятности выведены из распределения счёта; "
            "value показывается только при валидной рыночной вероятности от >=2 букмекеров."
        )
        if self.repository is None:
            st.info("Repository is not configured.")
            return
        distributions = self.repository.score_distributions(
            model_run_id=self._latest_score_run_id()
        )
        if not distributions:
            st.info("Score distributions are not available yet. Run the trainer first.")
            return
        provider = st.selectbox("Distribution", ["blend", "empirical", "markov"], index=0)
        event_uids = sorted({str(row.get("event_uid")) for row in distributions})
        try:
            snaps_by_event = self.repository.last_snapshots_many(event_uids)
        except Exception:
            snaps_by_event = {uid: self.repository.last_snapshots(uid) for uid in event_uids}
        snapshots: list[Any] = []
        for event_uid in event_uids:
            snapshots.extend(snaps_by_event.get(event_uid, []))
        rows = score_market_rows(distributions, snapshots, provider)
        if not rows:
            st.info("No fresh market quotes for stored score distributions.")
            return
        import pandas as pd

        df = cast(pd.DataFrame, pd.DataFrame(rows))
        value_ev = df.get("value_ev")
        if value_ev is not None and all(pd.isna(value) for value in value_ev):  # type: ignore[union-attr]
            df = cast(
                pd.DataFrame,
                df.drop(columns=[c for c in ["market_prob", "value_ev"] if c in df.columns]),
            )
        columns = [
            c
            for c in [
                "event_uid",
                "market",
                "market_canonical",
                "line",
                "outcome",
                "model_prob",
                "best_odds",
                "bookmaker",
                "market_prob",
                "value_ev",
            ]
            if c in df.columns
        ]
        st.dataframe(df[columns], width="stretch")

    def _render_model_diagnostics(self, st: Any, px: Any) -> None:
        st.header("Model diagnostics")
        diag = self.model_diagnostics()
        st.json(diag.get("training", {}))

        preds = _with_msk_times(diag.get("predictions", []))
        st.subheader("Активные прогнозы модели")
        if preds:
            from datetime import datetime, timezone

            import pandas as pd

            pdf = pd.DataFrame(preds)
            if {"event_uid", "market", "model_prob_%"}.issubset(pdf.columns):
                start_series = (
                    pdf["event_start_at"]
                    if "event_start_at" in pdf.columns
                    else pd.Series(dtype=object)
                )
                pdf["event_start_at_dt"] = pd.to_datetime(
                    start_series,
                    utc=True,
                    errors="coerce",
                )
                now = pd.Timestamp(datetime.now(timezone.utc))
                minutes = (pdf["event_start_at_dt"] - now).dt.total_seconds() / 60  # type: ignore[operator]
                pdf["minutes_to_start"] = minutes.round(0)  # type: ignore[union-attr]

                f1, f2 = st.columns(2)
                horizon_h = f1.slider("Горизонт, часов", 1, 168, 72, key="md_horizon")
                min_prob = f2.slider(
                    "Мин. вероятность выбора, %", 50.0, 95.0, 55.0, 0.5, key="md_min_prob"
                )

                view = cast(pd.DataFrame, pdf.copy())
                if "sport" in view.columns:
                    view = cast(pd.DataFrame, view[view["sport"].astype(str) == TENNIS_ONLY_SPORT])
                mts = cast(pd.Series, pd.to_numeric(view.get("minutes_to_start"), errors="coerce"))
                view = cast(
                    pd.DataFrame,
                    view[
                        mts.isna()
                        | (
                            (mts <= float(horizon_h) * 60)
                            & (mts >= -SCORE_MARKET_MAX_AGE_HOURS * 60)
                        )
                    ],
                )

                ranked = cast(
                    pd.DataFrame,
                    view.sort_values(
                        ["event_uid", "market", "model_prob_%", "outcome"],
                        ascending=[True, True, False, True],
                    ).copy(),
                )
                top = cast(
                    pd.DataFrame,
                    ranked.groupby(["event_uid", "market"], as_index=False).head(1).copy(),
                )
                ties_raw = view.groupby(["event_uid", "market"], as_index=False)[
                    "model_prob_%"
                ].nunique()
                ties_raw.columns = ["event_uid", "market", "prob_levels"]
                ties = cast(pd.DataFrame, ties_raw)
                top = cast(pd.DataFrame, top.merge(ties, on=["event_uid", "market"], how="left"))
                prob_levels = cast(
                    pd.Series, pd.to_numeric(top.get("prob_levels"), errors="coerce")
                ).fillna(1)
                top["pick"] = top["outcome"].astype(str).where(prob_levels > 1, "no_clear_pick")
                min_prob_col = cast(
                    pd.Series, pd.to_numeric(top.get("model_prob_%"), errors="coerce")
                ).fillna(0)
                top = cast(pd.DataFrame, top[min_prob_col >= float(min_prob)])

                def _status(m: Any) -> str:
                    if pd.isna(m):
                        return "unknown"
                    m = float(m)
                    if m <= 0:
                        return "live/recent"
                    if m <= 60:
                        return "soon_1h"
                    if m <= 360:
                        return "soon_6h"
                    if m <= 1440:
                        return "today_24h"
                    return "later"

                top["status"] = top["minutes_to_start"].map(_status)
                top = top.sort_values(
                    ["minutes_to_start", "model_prob_%"],
                    ascending=[True, False],
                    na_position="last",
                )

                st.caption(
                    "Ближайшие теннисные матчи первыми. Расписание часто появляется поздно — прогнозы обновляются на каждом шаге trainer. Аргументы — исследовательские, не рекомендация ставки."
                )

                def _fmt_reasons(value: Any) -> str:
                    if isinstance(value, list):
                        items = [str(x).strip() for x in value if str(x).strip()]
                        return " | ".join(items)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
                    return ""

                if "reasons" in top.columns:
                    top["аргументы"] = top["reasons"].map(_fmt_reasons)
                if "reasons" in view.columns:
                    view["аргументы"] = view["reasons"].map(_fmt_reasons)

                cols = [
                    c
                    for c in [
                        "status",
                        "event",
                        "sport",
                        "league",
                        "event_start_at_msk",
                        "minutes_to_start",
                        "market",
                        "pick",
                        "model_prob_%",
                        "odds_decimal",
                        "аргументы",
                        "observed_at_msk",
                    ]
                    if c in top.columns
                ]
                st.dataframe(top[cols].head(120), width="stretch")
                with st.expander("Все исходы (p1/p2 и др.)"):
                    raw_cols = [
                        c
                        for c in [
                            "event",
                            "sport",
                            "league",
                            "event_start_at_msk",
                            "minutes_to_start",
                            "market",
                            "outcome",
                            "model_prob_%",
                            "odds_decimal",
                            "аргументы",
                            "observed_at_msk",
                        ]
                        if c in view.columns
                    ]
                    st.dataframe(
                        view.sort_values(
                            ["minutes_to_start", "model_prob_%"],
                            ascending=[True, False],
                            na_position="last",
                        )[raw_cols].head(400),
                        width="stretch",
                    )
            else:
                st.dataframe(pdf, width="stretch")
        else:
            st.info(
                "Прогнозы модели пока пусты. Collector собрал снапшоты, но для обучения нужны результаты матчей; после шага trainer появятся fallback/baseline прогнозы."
            )

        runs = diag.get("runs", [])
        st.subheader("Model runs")
        if not runs:
            st.info("No model runs yet.")
            return
        import pandas as pd

        flat = []
        for r in runs:
            m = r.get("metrics") or {}
            wf = m.get("walk_forward") or {}
            flat.append(
                {
                    "run_id": r["run_id"],
                    "created_at": r["created_at"],
                    "samples": m.get("samples"),
                    "new_samples": m.get("new_samples"),
                    "wf_accuracy": wf.get("accuracy"),
                    "wf_predictions": wf.get("predictions"),
                    "oof_brier": m.get("oof_brier"),
                    "oof_log_loss": m.get("oof_log_loss"),
                    "oof_hit_rate": m.get("oof_hit_rate"),
                    "blend_alpha": m.get("blend_alpha"),
                    "roi": m.get("roi"),
                    "max_drawdown": m.get("max_drawdown"),
                    "clv": m.get("clv"),
                    "bad_actual": m.get("bad_actual"),
                    "edge_allowed": m.get("edge_report_allowed"),
                }
            )
        df = pd.DataFrame(flat)
        st.dataframe(df, width="stretch")

        latest = runs[0]
        m = latest.get("metrics") or {}
        st.subheader("Последний run: OOF-метрики")
        c1, c2, c3, c4, c5, c6 = st.columns(6)
        c1.metric("OOF samples", m.get("oof_samples", 0))
        c2.metric(
            "OOF Brier ↓", f"{m.get('oof_brier'):.4f}" if m.get("oof_brier") is not None else "n/a"
        )
        c3.metric(
            "OOF Logloss ↓",
            f"{m.get('oof_log_loss'):.4f}" if m.get("oof_log_loss") is not None else "n/a",
        )
        oof_hit = m.get("oof_hit_rate")
        blend_alpha = m.get("blend_alpha")
        c4.metric(
            "OOF hit rate",
            f"{float(oof_hit) * 100:.2f}%" if oof_hit is not None else "n/a",
        )
        c5.metric(
            "Alpha (blend)",
            f"{float(blend_alpha):.2f}" if blend_alpha is not None else "n/a",
        )
        c6.metric("OOF n", m.get("oof_denominator", 0))

        def _pct(value: Any) -> str:
            return f"{float(value) * 100:.2f}%" if value is not None else "n/a"

        oof_n = m.get("oof_denominator")
        suffix = f" (n={oof_n})" if oof_n is not None else ""
        delta_oof = m.get("oof_delta_log_loss")
        r1, r2, r3, r4 = st.columns(4)
        r1.metric(f"OOF ROI{suffix}", _pct(m.get("oof_roi")))
        r2.metric(f"OOF CLV{suffix}", _pct(m.get("oof_clv")))
        r3.metric(f"OOF max DD{suffix}", _pct(m.get("oof_max_drawdown")))
        r4.metric(
            f"OOF Δlogloss{suffix}",
            f"{float(delta_oof):.4f}" if delta_oof is not None else "n/a",
        )
        st.caption(
            "Основные показатели — out-of-fold; знаменатель показан рядом. "
            f"data_version={m.get('data_version') or 'n/a'}, "
            f"model_version={m.get('model_version') or 'n/a'}, "
            f"backend={m.get('model_backend') or 'n/a'}. "
            "Строки run выше содержат legacy roi/clv/max_drawdown как симуляцию; "
            "in_sample_* остаются только в JSON как диагностика."
        )

        comparison = m.get("backend_comparison") or {}
        by_year = m.get("backend_comparison_by_year") or {}
        year_rows = [
            {
                "backend": backend,
                "year": year,
                "n": (scores or {}).get("n"),
                "brier": (scores or {}).get("brier"),
                "log_loss": (scores or {}).get("log_loss"),
            }
            for backend, years in by_year.items()
            for year, scores in sorted((years or {}).items())
        ]
        if year_rows:
            st.subheader("Бэкенды по годам")
            st.caption(
                "OOF-качество каждого бэкенда по годам событий. Агрегат скрывает смену режима: "
                "бэкенд может выигрывать в целом и проигрывать в последнем сезоне. "
                "Выбор бэкенда по-прежнему идёт только по pre-holdout строкам."
            )
            st.dataframe(pd.DataFrame(year_rows), width="stretch")
        tuning = m.get("backend_tuning") or {}
        if tuning:
            backend_name = tuning.get("backend") or "n/a"
            if tuning.get("saved"):
                best = tuning.get("best") or {}
                st.caption(
                    f"Тюнинг {backend_name}: сохранён best log_loss="
                    f"{float(best.get('log_loss', float('nan'))):.4f} "
                    f"(baseline {float((tuning.get('baseline') or {}).get('log_loss', float('nan'))):.4f}, "
                    f"Δ={float(tuning.get('improvement') or 0.0):.4f}) на {tuning.get('rows')} строках."
                )
            else:
                st.caption(f"Тюнинг {backend_name}: не применён — {tuning.get('reason')}.")
        sim_rows = []
        for backend, info in comparison.items():
            sim = (info or {}).get("simulation") or {}
            engines = sim.get("engines") or {}
            for engine, report in engines.items():
                markets = report.get("markets") or {}
                sim_rows.append(
                    {
                        "backend": backend,
                        "engine": engine,
                        "samples": report.get("samples"),
                        "winner_brier": (report.get("winner") or {}).get("brier"),
                        "winner_log_loss": (report.get("winner") or {}).get("log_loss"),
                        "score_log_loss": (report.get("score") or {}).get("log_loss"),
                        "total_games_ll": (markets.get("total_games") or {}).get("log_loss"),
                        "total_sets_ll": (markets.get("total_sets") or {}).get("log_loss"),
                        "game_handicap_ll": (markets.get("game_handicap") or {}).get("log_loss"),
                        "set_handicap_ll": (markets.get("set_handicap") or {}).get("log_loss"),
                        "set1_game_hcp_ll": (markets.get("set1_game_handicap") or {}).get(
                            "log_loss"
                        ),
                        "set2_game_hcp_ll": (markets.get("set2_game_handicap") or {}).get(
                            "log_loss"
                        ),
                    }
                )
        if sim_rows:
            st.subheader("Сравнение бэкендов: симуляция матча")
            sim_cfg = m.get("backend_simulation_config") or {}
            cfg_note = ""
            if sim_cfg:
                cfg_note = (
                    f" config: simulations={sim_cfg.get('simulations')}, "
                    f"seed={sim_cfg.get('seed')}."
                )
            st.caption(
                "Каждый бэкенд кондиционирует score-распределение на свой OOF p1_prob; "
                "показаны победитель, точный счёт, тотал, фора матча и гейм-фора по сетам."
                + cfg_note
            )
            summary = m.get("backend_simulation_summary") or {}
            if summary:
                summary_rows = [
                    {
                        "metric": metric,
                        "backend": info.get("backend"),
                        "engine": info.get("engine"),
                        "value": info.get("value"),
                    }
                    for metric, info in summary.items()
                    if isinstance(info, dict)
                ]
                if summary_rows:
                    st.caption("Лучшие backend+engine по метрикам simulation (ниже = лучше):")
                    st.dataframe(pd.DataFrame(summary_rows), width="stretch")
            st.dataframe(pd.DataFrame(sim_rows), width="stretch")

        feedback = m.get("settled_prediction_feedback") or {}
        if feedback:
            st.subheader("Сверка прогнозов с реальными результатами")
            st.caption(
                "Исторические settled predictions vs фактические исходы (не OOF). "
                "Показывает, как сохранённые прогнозы сходились с результатом после расчёта."
            )
            f1, f2, f3, f4 = st.columns(4)
            f1.metric("Settled", int(feedback.get("n_settled") or 0))
            mb = feedback.get("model_brier")
            ml = feedback.get("model_log_loss")
            mk = feedback.get("market_log_loss")
            dl = feedback.get("delta_log_loss")
            f2.metric("Model Brier", f"{float(mb):.4f}" if mb is not None else "n/a")
            f3.metric("Model log loss", f"{float(ml):.4f}" if ml is not None else "n/a")
            f4.metric(
                "Δ log loss vs market",
                f"{float(dl):+.4f}" if dl is not None else "n/a",
                help="market_log_loss - model_log_loss; положительное = модель лучше рынка.",
            )
            if mk is not None:
                st.caption(f"Market log loss: {float(mk):.4f}")
            warn = feedback.get("warning")
            if warn:
                st.warning(str(warn))

        st.subheader("Holdout (хронологический)")
        c1, c2, c3 = st.columns(3)
        holdout_ll = m.get("holdout_log_loss")
        holdout_brier = m.get("holdout_brier")
        holdout_n = m.get("holdout_denominator")
        c1.metric(
            "holdout log_loss ↓",
            f"{float(holdout_ll):.4f}" if holdout_ll is not None else "n/a",
        )
        c2.metric(
            "holdout Brier ↓",
            f"{float(holdout_brier):.4f}" if holdout_brier is not None else "n/a",
        )
        c3.metric("holdout n", holdout_n if holdout_n is not None else 0)
        st.caption(
            "Alpha и изотоническая калибровка проверены на хронологическом holdout; "
            "denominator показан рядом с метрикой."
        )

        try:
            segments = segment_calibration_report(
                diag.get("evaluation_pairs", []),
                "league",
                data_version=m.get("data_version"),
                model_version=m.get("model_version"),
            )
        except Exception:
            logger.debug("dashboard: segment calibration failed", exc_info=True)
            segments = {}
        if segments:
            rows = [
                {
                    "segment": name,
                    "denominator": values.get("denominator"),
                    "brier": values.get("result_brier"),
                    "log_loss": values.get("result_log_loss"),
                    "data_version": values.get("data_version"),
                    "model_version": values.get("model_version"),
                }
                for name, values in segments.items()
            ]
            st.subheader("Калибровка по сегментам")
            st.dataframe(pd.DataFrame(rows), width="stretch")

        try:
            line_markets = line_market_report(
                diag.get("evaluation_pairs", []),
                data_version=m.get("data_version"),
                model_version=m.get("model_version"),
            )
        except Exception:
            logger.debug("dashboard: line market report failed", exc_info=True)
            line_markets = {}
        if line_markets:
            rows = []
            for name, values in line_markets.items():
                row: dict[str, Any] = {"market:line": name}
                for key in (
                    "denominator",
                    "result_brier",
                    "result_log_loss",
                    "market_brier",
                    "delta_log_loss",
                    "data_version",
                    "model_version",
                ):
                    value = values.get(key)
                    row[key] = value if value is not None else "n/a"
                rows.append(row)
            st.subheader("Качество линий (по рынку и линии)")
            st.dataframe(pd.DataFrame(rows), width="stretch")

        if m.get("edge_warning"):
            st.warning(str(m.get("edge_warning")))
        if m.get("bad_actual"):
            st.warning(
                f"bad_actual={m.get('bad_actual')} — часть результатов не сопоставилась однозначно, их нельзя считать в метриках."
            )

        calib = m.get("calibration_bins") or []
        if calib:
            cdf = pd.DataFrame(calib)
            if {"avg_pred", "avg_actual", "count"}.issubset(cdf.columns):
                st.subheader("Калибровка (предсказанная vs фактическая вероятность)")
                fig = px.line(
                    cdf,
                    x="avg_pred",
                    y="avg_actual",
                    markers=True,
                    hover_data=["count", "bin_lo", "bin_hi"],
                )
                fig.add_shape(
                    type="line", x0=0, y0=0, x1=1, y1=1, line=dict(dash="dash", color="gray")
                )
                fig.update_layout(xaxis_title="Avg predicted", yaxis_title="Avg actual", height=380)
                st.plotly_chart(fig, width="stretch")

        by_market = m.get("profit_by_market") or {}
        if by_market:
            mdf = cast(
                pd.DataFrame,
                pd.DataFrame(
                    [{"market": k, "profit_units": v} for k, v in by_market.items()]
                ).sort_values("profit_units", ascending=False),
            )
            st.subheader("Profit by market (sim, units)")
            st.plotly_chart(px.bar(mdf, x="market", y="profit_units"), width="stretch")

        wf_acc = df.get("wf_accuracy")
        if "wf_accuracy" in df.columns and wf_acc is not None and bool(wf_acc.notna().any()):  # type: ignore[union-attr]
            fig = px.line(
                cast(pd.DataFrame, df.sort_values("created_at")),
                x="created_at",
                y="wf_accuracy",
                markers=True,
            )
            fig.update_layout(yaxis_title="Walk-forward accuracy")
            st.plotly_chart(fig, width="stretch")

    def _render_backtest_lab(self, st: Any, px: Any) -> None:
        st.header("Backtest lab")
        st.caption(
            "Metrics from settled predictions — historical, not an out-of-sample backtest. "
            "No betting execution."
        )
        data = self.backtest_lab()
        summary = data.get("summary", {})
        st.write(
            {
                "n_events": data["n_events"],
                "n_results": data["n_results"],
                "paper_only": data.get("paper_only", True),
            }
        )

        settled_count = int(summary.get("settled_count", 0) or 0)
        if settled_count == 0:
            st.info("No settled predictions are available yet.")
            return
        warning = summary.get("edge_warning")
        if warning:
            st.warning(str(warning))

        st.metric("Settled predictions", settled_count)
        sides_note = "All saved sides are counted, not a strategy; not a betting recommendation."
        if summary.get("roi") is not None:
            st.metric(
                "All-sides P&L (descriptive)",
                f"{float(summary['roi']) * 100:.1f}%",
                help=sides_note,
            )
        if summary.get("brier") is not None:
            st.metric("Brier", f"{float(summary['brier']):.3f}")
        clv_samples = int(summary.get("clv_sample_count", 0) or 0)
        if clv_samples > 0 and summary.get("clv") is not None:
            st.metric(
                "CLV",
                f"{float(summary['clv']):.3f}",
                help=f"Closing lines available for {clv_samples}/{settled_count} settled rows.",
            )
        if summary.get("hit_rate") is not None:
            st.metric(
                "Paired-outcome rate",
                f"{float(summary['hit_rate']) * 100:.1f}%",
                help=sides_note,
            )

        report = data["report"]
        preds = report.predictions if report is not None else []
        st.write(
            {
                "predictions": len(preds),
                "clv_samples": f"{clv_samples}/{settled_count} settled rows",
                "n_events": summary.get("n_events", 0),
                "n_rows": summary.get("n_rows", settled_count),
                "coverage_settled": summary.get("coverage_settled", 0.0),
            }
        )
        if preds:
            import pandas as pd

            labels = {}
            try:
                repo = self.repository
                if repo is not None:
                    pred_uids = [str(p.event_uid) for p in preds if getattr(p, "event_uid", None)]
                    try:
                        events = repo.events_for_resolution(event_uids=pred_uids)
                    except TypeError:
                        events = repo.events_for_resolution()
                    labels = self._event_labels(events)
            except Exception:
                logger.debug(
                    "dashboard: failed to load event labels for report table", exc_info=True
                )
                labels = {}
            df = pd.DataFrame(
                [
                    {
                        "event": labels.get(p.event_uid, p.event_uid),
                        "market": p.market,
                        "outcome": p.outcome,
                        "odds_decimal": p.odds_decimal,
                        "model_prob": p.model_prob,
                        "actual": p.actual,
                        "clv": p.clv,
                        "event_uid": p.event_uid,
                    }
                    for p in preds
                ]
            )
            st.dataframe(df, width="stretch")
            clv_col = df.get("clv")
            if clv_col is not None and bool(clv_col.notna().any()):  # type: ignore[union-attr]
                fig = px.histogram(cast(pd.DataFrame, df[df["clv"].notna()]), x="clv", nbins=20)  # type: ignore[index]
                st.plotly_chart(fig, width="stretch")

    def _render_data_health(self, st: Any, px: Any) -> None:
        st.header("Data health")
        repo = self.repository
        rows = [dict(row) for row in self.adapter_status()]
        for row in rows:
            row["state_badges"] = ", ".join(
                snapshot_state_badges(
                    row.get("freshness_sec"),
                    row.get("adapter_version"),
                    int(row.get("correction_count") or 0),
                    row.get("model_version"),
                )
            )
        from pathlib import Path

        import pandas as pd

        c1, c2, c3 = st.columns(3)
        n_events = 0
        n_results = 0
        if repo is not None:
            try:
                with repo.connection(read_only=True) as conn:
                    n_events = int(
                        conn.execute("SELECT COUNT(*) FROM canonical_events").fetchone()[0]
                    )
                    n_results = int(conn.execute("SELECT COUNT(*) FROM results").fetchone()[0])
            except Exception:
                try:
                    n_events = len(repo.events_for_resolution())
                    n_results = len(repo.results())
                except Exception:
                    n_events = n_results = 0
        c1.metric("Canonical events", n_events)
        c2.metric("Stored results", n_results)
        c3.metric("Adapters", len(rows))

        st.subheader("Adapter health")
        if not rows:
            st.warning("No adapter health rows recorded yet.")
        else:
            df = pd.DataFrame(rows)
            cols = [
                c
                for c in [
                    "bookmaker",
                    "status",
                    "last_success",
                    "freshness_sec",
                    "rows_last_poll",
                    "error_count",
                    "last_error",
                    "adapter_version",
                    "payload_hash",
                    "state_badges",
                ]
                if c in df.columns
            ]
            st.dataframe(df[cols] if cols else df, width="stretch")
            if "freshness_sec" in df.columns:
                stale = df[df["freshness_sec"].fillna(0) > 900]
                if not stale.empty:
                    st.warning(
                        "Stale adapters (>15m): "
                        + ", ".join(stale["bookmaker"].astype(str).tolist())
                    )
            if "error_count" in df.columns:
                fig = px.bar(df, x="bookmaker", y="error_count", color="status")
                st.plotly_chart(fig, width="stretch")

        st.subheader("Import results (tennis-data.co.uk CSV)")
        st.caption(
            "Загрузите CSV формата tennis-data.co.uk (Date,Winner,Loser,Score,Tournament). "
            "Результаты сопоставляются с canonical events по нормализованным именам и дате. "
            "Sackmann полезен для признаков, но без odds не даёт честный CLV/backtest."
        )
        create_missing = st.checkbox(
            "Создавать missing canonical events для исторических результатов (нужно для обучения по tennis-data)",
            value=True,
            key="create_missing_events_ingest",
        )
        up = st.file_uploader(
            "CSV/XLSX file",
            type=["csv", "xlsx"],
            accept_multiple_files=False,
            key="results_csv_upload",
        )
        if up is not None and st.button(
            "Импортировать файл", type="primary", key="import_results_btn"
        ):
            if repo is None:
                st.error("Repository unavailable")
            else:
                from tempfile import NamedTemporaryFile

                from betdash.results.ingest import ingest_tennis_results_report

                suffix = ".xlsx" if str(up.name).lower().endswith(".xlsx") else ".csv"
                with NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                    tmp.write(up.getvalue())
                    tmp_path = tmp.name
                try:
                    report = ingest_tennis_results_report(
                        tmp_path, repo, create_missing_events=bool(create_missing)
                    )
                    st.session_state["last_ingest_report"] = report.as_dict()
                finally:
                    try:
                        Path(tmp_path).unlink(missing_ok=True)
                    except Exception:
                        logger.debug(
                            "dashboard: failed to remove temp import file %s",
                            tmp_path,
                            exc_info=True,
                        )
                st.success("Импорт завершён. См. отчёт ниже.")
                try:
                    runtime = st.session_state.get("betdash_runtime")
                    trainer = getattr(runtime, "trainer", None) if runtime is not None else None
                    if trainer is not None and hasattr(trainer, "step"):
                        trainer.step()
                        st.info("Trainer step executed after import.")
                except Exception as e:
                    logger.exception("dashboard: trainer step after import failed")
                    st.warning(f"Trainer step after import failed: {e}")

        rep = st.session_state.get("last_ingest_report")
        if rep:
            st.write("Последний отчёт импорта", rep)

    def _render_risk_panel(self, st: Any, px: Any) -> None:
        st.header("Risk panel (paper exposure only)")
        panel = self.risk_panel()
        st.warning("Paper/simulation only. No betting execution.")
        st.json(panel)


_RUNTIME_LOCK = threading.Lock()
_RUNTIME: StreamlitRuntime | None = None


def _build_runtime() -> StreamlitRuntime:
    runtime = StreamlitRuntime()
    runtime.start_workers()
    return runtime


def get_runtime() -> StreamlitRuntime:
    """Return process-local singleton runtime, starting workers once."""

    global _RUNTIME
    if _RUNTIME is not None:
        return _RUNTIME
    with _RUNTIME_LOCK:
        if _RUNTIME is None:
            _RUNTIME = _build_runtime()
        return _RUNTIME


def _reset_runtime_for_tests() -> None:
    global _RUNTIME
    with _RUNTIME_LOCK:
        current = _RUNTIME
        clear = getattr(current, "clear_read_cache", None)
        if callable(clear):
            clear()
        _RUNTIME = None


def _get_or_create_runtime() -> StreamlitRuntime:
    st = _safe_import_streamlit()

    @st.cache_resource(show_spinner=False)
    def _factory() -> StreamlitRuntime:
        return get_runtime()

    return _factory()


def run_dashboard() -> None:
    """Entry point used by Streamlit page and smoke tests.

    Smoke tests patch ``StreamlitRuntime`` in this module and expect a single
    ``start_workers()`` call. Repeated calls reuse the process-local singleton
    to avoid duplicate workers.
    """

    runtime = get_runtime()
    # Render only when running inside Streamlit; allows smoke tests to patch
    # StreamlitRuntime and call run_dashboard() without a Streamlit context.
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx

        if get_script_run_ctx() is not None:
            runtime.render()
    except Exception:
        logger.debug(
            "dashboard: not in streamlit script context or render check failed", exc_info=True
        )
        return


def run_dashboard_cached() -> None:
    """Streamlit-friendly entrypoint that keeps one runtime per process."""

    runtime = _get_or_create_runtime()
    try:
        runtime.render()
    except Exception as exc:
        logger.exception("dashboard: render failed")
        try:
            st = _safe_import_streamlit()
            st.error("Dashboard render failed. Check logs for details.")
            st.exception(exc)
        except Exception:
            logger.debug("dashboard: failed to show render error in UI", exc_info=True)
        return
