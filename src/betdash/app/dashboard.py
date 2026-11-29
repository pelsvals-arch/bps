"""Streamlit dashboard runtime.

The dashboard starts background collector and trainer workers once per process
and keeps them running while the dashboard is open. Workers are created through
``st.cache_resource`` so Streamlit reruns do not create duplicates.
"""

from __future__ import annotations

import atexit
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from betdash.config import Settings
from betdash.analytics import prediction_outcomes
from betdash.analytics.forecast_quality import forecast_quality_report
from betdash.analytics.settled_metrics import settled_prediction_report
from betdash.db.repository import Repository
from betdash.ingest.collector import Collector
from betdash.live import fetch_live_events_cached
from betdash.markets.consensus import consensus_prob
from betdash.models.trainer import Trainer
from betdash.normalize import EntityRegistry
from betdash.risk.engine import ExposureState, RiskEngine
from betdash.tennis.markets import canonical_tennis_market, market_probabilities

TENNIS_ONLY_SPORT = "tennis"
SCORE_MARKET_MAX_AGE_HOURS = 6


def _distribution_time_key(row: dict[str, Any]) -> tuple[int, Any]:
    value = row.get("observed_at")
    if isinstance(value, datetime):
        return (1, value.timestamp())
    return (0, str(value or ""))


def score_market_rows(
    distributions: list[dict[str, Any]],
    snapshots: list[Any],
    provider: str,
) -> list[dict[str, Any]]:
    """Aggregate score-derived probabilities into one row per match and market."""
    selected: dict[str, dict[str, Any]] = {}
    for row in distributions:
        if str(row.get("provider")) != provider:
            continue
        key = str(row.get("event_uid"))
        current = selected.get(key)
        if current is None or _distribution_time_key(row) >= _distribution_time_key(current):
            selected[key] = row
    by_key: dict[tuple[str, str, float | None], list[Any]] = {}
    usable = [
        snap
        for snap in snapshots
        if not bool(getattr(snap, "is_live", False))
        and isinstance(getattr(snap, "observed_at", None), datetime)
    ]
    by_event: dict[str, list[Any]] = {}
    for snap in usable:
        by_event.setdefault(str(getattr(snap, "event_uid", "")), []).append(snap)
    if not by_event:
        return []
    for event_snaps in by_event.values():
        reference = max(snap.observed_at for snap in event_snaps)
        for snap in event_snaps:
            if abs((reference - snap.observed_at).total_seconds()) > SCORE_MARKET_MAX_AGE_HOURS * 3600:
                continue
            line = getattr(snap, "line", None)
            key = (str(getattr(snap, "event_uid", "")), str(getattr(snap, "market", "")), line)
            by_key.setdefault(key, []).append(snap)

    rows: list[dict[str, Any]] = []
    for (event_uid, market, line), market_snaps in by_key.items():
        dist_row = selected.get(event_uid)
        if dist_row is None or not dist_row.get("distribution"):
            continue
        try:
            probabilities = market_probabilities(dist_row["distribution"], market, line)
        except ValueError:
            continue
        best = max(market_snaps, key=lambda snap: float(getattr(snap, "odds_decimal", 0.0)))
        outcome = str(getattr(best, "outcome", ""))
        if outcome not in probabilities:
            continue
        odds = float(getattr(best, "odds_decimal", 0.0))
        model_prob = float(probabilities[outcome])
        market_prob, coverage = consensus_prob(market_snaps, outcome)
        valid = coverage >= 2 and 0.0 < market_prob < 1.0 and odds > 1.0
        rows.append(
            {
                "event_uid": event_uid,
                "market": market,
                "market_canonical": canonical_tennis_market(market),
                "line": line,
                "provider": provider,
                "outcome": outcome,
                "best_odds": odds,
                "bookmaker": getattr(best, "bookmaker", None),
                "model_prob": model_prob,
                "market_prob": market_prob if valid else None,
                "value_ev": (odds * model_prob - 1.0) if valid else None,
            }
        )
    return rows


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def tennis_only(rows: Any) -> list[Any]:
    """Keep only rows/events belonging to the single supported sport."""

    def _sport(row: Any) -> Any:
        if isinstance(row, dict):
            return row.get("sport")
        return getattr(row, "sport", None)

    return [row for row in rows if _sport(row) == TENNIS_ONLY_SPORT]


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
        from betdash.adapters.betboom import BetBoomAdapter

        adapters.append(BetBoomAdapter(settings=settings))
    except Exception:
        pass
    try:
        from betdash.adapters.json_family import JsonFamilyAdapter

        for bookmaker in ("pari", "fonbet", "bettery"):
            try:
                adapters.append(JsonFamilyAdapter(bookmaker=bookmaker, settings=settings))
            except Exception:
                continue
    except Exception:
        pass
    try:
        from betdash.adapters.marathon import MarathonAdapter

        adapters.append(MarathonAdapter(settings=settings))
    except Exception:
        pass
    try:
        from betdash.adapters.winline import WinlineAdapter

        adapters.append(WinlineAdapter(settings=settings))
    except Exception:
        pass
    return adapters


@dataclass
class StreamlitRuntime:
    """Process-local dashboard runtime owning workers and read models."""

    settings: Settings = field(default_factory=Settings)
    repository: Repository | None = None
    collector: Collector | None = None
    trainer: Trainer | None = None
    adapters: list[Any] = field(default_factory=list)
    registry: EntityRegistry = field(default_factory=lambda: EntityRegistry({}))
    risk_engine: RiskEngine | None = None
    started: bool = False
    _start_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _atexit_registered: bool = field(default=False, repr=False)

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
            self.trainer = Trainer(self.repository, self.settings)

    def start_workers(self) -> None:
        """Start collector and trainer once. Safe to call repeatedly."""

        with self._start_lock:
            if self.started:
                return
            if self.collector is not None:
                self.collector.start()
            if self.trainer is not None:
                self.trainer.start()
            self.started = True
            if not self._atexit_registered:
                atexit.register(self.stop_workers)
                self._atexit_registered = True

    def stop_workers(self) -> None:
        with self._start_lock:
            if not self.started:
                return
            try:
                if self.collector is not None:
                    self.collector.stop()
            finally:
                if self.trainer is not None:
                    self.trainer.stop()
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
            }
            for r in rows
        ]

    def training_status(self) -> dict[str, Any]:
        trainer = self.trainer
        return {
            "started": self.started,
            "last_run_id": trainer.last_run_id if trainer is not None else None,
            "features_version": getattr(trainer, "_state", {}).get("features_version") if trainer is not None else None,
            "processed_count": getattr(trainer, "_state", {}).get("processed_count", 0) if trainer is not None else 0,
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
                    text = text[len(prefix):]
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
                pass
        return label

    def _event_labels(self, events: list[Any]) -> dict[str, str]:
        return {e.event_uid: self._event_label(e) for e in events}

    @staticmethod
    def _offer_label(event: Any, market: str, line: float | None, outcome: str) -> str:
        label = StreamlitRuntime._event_label(event).split(" (", 1)[0]
        names = [part.strip() for part in label.split("—") if part.strip()]
        side = 0 if outcome in {"p1", "p1_over", "p1_under"} else 1 if outcome in {"p2", "p2_over", "p2_under"} else -1
        player = names[side] if 0 <= side < len(names) else label
        market_key = canonical_tennis_market(str(market))
        shown_line = -line if (line is not None and side == 1 and market_key in {"game_handicap", "set_handicap"}) else line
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

    def opportunity_feed(self) -> list[dict[str, Any]]:
        repo = self.repository
        if repo is None:
            return []
        try:
            from betdash.markets.consensus import consensus_prob
        except Exception:
            consensus_prob = None  # type: ignore[assignment]

        events = tennis_only(repo.events_for_resolution())
        labels = self._event_labels(events)
        feed: list[dict[str, Any]] = []

        for event in events[:80]:
            snaps = [s for s in repo.last_snapshots(event.event_uid) if getattr(s, "market", None)]
            by_market: dict[tuple[str, float | None], list[Any]] = {}
            for snap in snaps:
                line = getattr(snap, "line", None)
                key = (str(snap.market), float(line) if line is not None else None)
                by_market.setdefault(key, []).append(snap)

            for (market, line), msnaps in by_market.items():
                by_outcome: dict[str, list[Any]] = {}
                for snap in msnaps:
                    by_outcome.setdefault(str(snap.outcome), []).append(snap)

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
                            c_prob, coverage = (0.0, 0)
                    edge = (best * c_prob - 1.0) if (best is not None and c_prob > 0) else None
                    outcomes_data.append(
                        {
                            "outcome": outcome,
                            "consensus_prob": float(c_prob),
                            "coverage_books": int(coverage),
                            "best_odds": best,
                            "best_bookmaker": best_bk,
                            "edge": edge,
                        }
                    )
                market_margin = (sum(1.0 / p for p in best_prices) - 1.0) if len(best_prices) >= 2 else None

                if not outcomes_data:
                    continue

                # weighted pick: highest consensus prob when coverage is adequate; else highest best odds
                with_cov = [o for o in outcomes_data if o["coverage_books"] >= 2 and o["consensus_prob"] > 0]
                if with_cov:
                    pick = max(with_cov, key=lambda o: (o["consensus_prob"], o["edge"] or -999))
                    pick_basis = "consensus"
                else:
                    pick = max(outcomes_data, key=lambda o: (o["best_odds"] or 0.0))
                    pick_basis = "best_odds_fallback"

                best_edge = pick["edge"]
                signal = "no_edge"
                if best_edge is not None and pick["coverage_books"] >= 2:
                    if best_edge >= 0.05:
                        signal = "value"
                    elif best_edge > 0:
                        signal = "small_edge"
                elif pick["coverage_books"] < 2:
                    signal = "low_coverage"

                probs_summary = " | ".join(
                    f"{o['outcome']}: {o['consensus_prob']*100:.1f}%"
                    for o in sorted(outcomes_data, key=lambda x: x["consensus_prob"], reverse=True)
                    if o["consensus_prob"] > 0
                )
                odds_summary = " | ".join(
                    f"{o['outcome']}: {o['best_odds']:.3g}" + (f" ({o['best_bookmaker']})" if o['best_bookmaker'] else "")
                    for o in sorted(outcomes_data, key=lambda x: (x["best_odds"] or 0), reverse=True)
                    if o["best_odds"] is not None
                )

                observed_at = max((s.observed_at for s in msnaps if getattr(s, "observed_at", None)), default=None)
                movement_abs = movement_pct = None
                movement_60m_pct = None
                try:
                    hist = repo.snapshot_history(event.event_uid, market=market, outcome=pick["outcome"], line=line, limit=400)
                    if len(hist) >= 2:
                        from betdash.analytics.market_metrics import movement_delta, movement_windows
                        md = movement_delta(hist[0].odds_decimal, hist[-1].odds_decimal)
                        movement_abs, movement_pct = md["abs"], md["pct"]
                        mw = movement_windows([(h.observed_at, h.odds_decimal) for h in hist if getattr(h,"observed_at",None)], windows_min=[5,60])
                        movement_60m_pct = mw.get("60m_pct")
                except Exception:
                    movement_abs = movement_pct = movement_60m_pct = None
                feed.append(
                    {
                        "event": labels.get(event.event_uid, event.event_uid),
                        "sport": event.sport,
                        "league": event.league,
                        "start_at": event.start_at.isoformat() if event.start_at else None,
                        "market": market,
                        "line": line,
                        "offer": self._offer_label(event, str(market), line, str(pick["outcome"])),
                        "pick_outcome": pick["outcome"],
                        "pick_prob_%": round(pick["consensus_prob"] * 100, 1) if pick["consensus_prob"] > 0 else None,
                        "pick_best_odds": pick["best_odds"],
                        "pick_bookmaker": pick["best_bookmaker"],
                        "edge_%": round(pick["edge"] * 100, 2) if pick["edge"] is not None else None,
                        "market_margin_%": round(market_margin * 100, 2) if market_margin is not None else None,
                        "movement_abs": round(movement_abs, 4) if movement_abs is not None else None,
                        "movement_%": round(movement_pct * 100, 2) if movement_pct is not None else None,
                        "movement_60m_%": round(movement_60m_pct, 2) if movement_60m_pct is not None else None,
                        "signal": signal,
                        "coverage_books": pick["coverage_books"],
                        "pick_basis": pick_basis,
                        "probabilities": probs_summary or None,
                        "best_odds_by_outcome": odds_summary or None,
                        "observed_at": observed_at.isoformat() if observed_at else None,
                        "event_uid": event.event_uid,
                    }
                )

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
        repo = self.repository
        if repo is None:
            return []
        events = tennis_only(repo.events_for_resolution())
        labels = self._event_labels(events)
        if event_uid:
            events = [e for e in events if e.event_uid == event_uid]
        rows: list[dict[str, Any]] = []
        for event in events:
            by_key: dict[tuple[str, float | None], list[Any]] = {}
            for snap in repo.last_snapshots(event.event_uid):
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
                if not best_by_outcome:
                    continue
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
        repo = self.repository
        if repo is None or not hasattr(repo, "predictions"):
            return []
        try:
            rows = repo.predictions(limit=limit)
        except Exception:
            return []
        events = []
        try:
            events = repo.events_for_resolution()
        except Exception:
            events = []
        labels = self._event_labels(events)
        by_uid = {e.event_uid: e for e in events}
        out = []
        for r in rows:
            uid = str(r.get("event_uid"))
            ev = by_uid.get(uid)
            out.append({
                "event": labels.get(uid, uid),
                "sport": getattr(ev, "sport", None),
                "league": getattr(ev, "league", None),
                "start_at": getattr(ev.start_at, "isoformat", lambda: None)() if ev and ev.start_at else r.get("event_start_at"),
                "event_start_at": getattr(ev.start_at, "isoformat", lambda: None)() if ev and ev.start_at else r.get("event_start_at"),
                "market": r.get("market"),
                "outcome": r.get("outcome"),
                "model_prob_%": round(float(r.get("model_prob", 0)) * 100, 2),
                "odds_decimal": r.get("odds_decimal"),
                "model_run_id": r.get("model_run_id"),
                "observed_at": r.get("observed_at"),
                "event_uid": uid,
            })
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
            rows = []
        runs = []
        for row in rows:
            metrics = {}
            try:
                import json

                metrics = json.loads(row["metrics_json"] or "{}")
            except Exception:
                metrics = {}
            runs.append(
                {
                    "run_id": row["run_id"],
                    "features_version": row["features_version"],
                    "created_at": row["created_at"],
                    "metrics": metrics,
                }
            )
        return {"runs": runs, "training": self.training_status(), "predictions": self.model_predictions(limit=100)}

    def backtest_lab(self) -> dict[str, Any]:
        repo = self.repository
        if repo is None:
            return {"report": None, "summary": {}, "n_events": 0, "n_results": 0, "paper_only": True}
        events = tennis_only(repo.events_for_resolution())
        results = repo.results()
        result = settled_prediction_report(repo)
        return {
            "report": result["report"],
            "summary": {k: v for k, v in result.items() if k != "report"},
            "n_events": len(events),
            "n_results": len(results),
            "paper_only": True,
        }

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
                {"bookmaker": h.bookmaker, "status": h.status, "error_count": h.error_count} for h in health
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
        st.caption("Оценка сохранённых прогнозов: исторические рассчитанные исходы, не OOF. Brier, log-loss, hit rate и CLV.")
        if self.repository is None:
            st.info("Repository is not configured.")
            return
        report = forecast_quality_report(self.repository)
        if not report.get("n_settled"):
            st.info("Settled prediction outcomes are not available yet.")
            st.warning(str(report.get("warning") or "Historical predictions only, not out-of-sample."))
            return
        rows = _with_msk_times(prediction_outcomes(self.repository))
        if not rows:
            st.info("Settled prediction outcomes are not available yet.")
            return
        import pandas as pd

        df = pd.DataFrame(rows)
        st.metric("Settled", len(df))
        st.metric(
            "Paired-outcome hit rate",
            f'{float(df["actual"].mean()) * 100:.1f}%',
            help="Share of settled p1/p2 outcome rows; with two outcomes this baseline is about 50%.",
        )
        st.caption("Hit rate below ~50% on two-way outcomes is not automatically good; compare Brier/log-loss and market parity.")
        st.metric("Mean Brier", f'{float(df["brier"].mean()):.4f}')
        market = report.get("market") or {}
        if market.get("n"):
            st.metric("Market log-loss", f'{float(market["log_loss_market"]):.4f}')
            st.metric("Model log-loss", f'{float(market["log_loss_model"]):.4f}')
        st.caption(str(report.get("warning") or "Historical predictions only, not out-of-sample."))
        cols = [c for c in ["event_uid", "outcome", "model_prob", "actual", "brier", "log_loss", "clv", "settled_at_msk"] if c in df.columns]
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
            st.warning("Показаны устаревшие live-данные: последний удачный ответ сервиса всё ещё в кэше.")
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
                leader_name = home_name if leader == "home" else away_name if leader == "away" else ""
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
        cols = [c for c in [
            "start_at_msk", "tournament", "home", "away", "score_summary", "market_states", "status", "url"
        ] if c in df.columns]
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
        c2.metric("Value (edge>=5%)", int((df.get("signal") == "value").sum()) if "signal" in df else 0)
        c3.metric("Small edge", int((df.get("signal") == "small_edge").sum()) if "signal" in df else 0)
        c4.metric("Low coverage", int((df.get("signal") == "low_coverage").sum()) if "signal" in df else 0)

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

        view = df.copy()
        if "sport" in view.columns:
            view = view[view["sport"].astype(str) == TENNIS_ONLY_SPORT]
        if "edge_%" in view.columns:
            view = view[view["edge_%"].fillna(-999) >= float(min_edge)]
        if "coverage_books" in view.columns:
            view = view[view["coverage_books"].fillna(0) >= int(min_cov)]
        if "pick_best_odds" in view.columns:
            view = view[view["pick_best_odds"].fillna(0).between(float(min_odds), float(max_odds))]
        if not show_all and "signal" in view.columns:
            view = view[view["signal"].isin(["value", "small_edge", "low_coverage"])]
        if view.empty and not df.empty:
            st.info(
                "Фильтры не оставили ни одного рынка; ниже показан пример без фильтров. "
                "Ослабьте пороги или включите 'Показать все рынки', чтобы увидеть отфильтрованные строки."
            )
            view = df.head(60)

        show_cols = [c for c in [
            "event", "offer", "league", "start_at_msk", "market", "line", "pick_outcome", "pick_prob_%", "pick_best_odds",
            "pick_bookmaker", "edge_%", "signal", "coverage_books", "probabilities", "best_odds_by_outcome"
        ] if c in view.columns]
        st.dataframe(view[show_cols] if show_cols else view, width="stretch")

        if not view.empty and {"edge_%", "event"}.issubset(view.columns):
            chart_df = view.dropna(subset=["edge_%"]).copy()
            if not chart_df.empty:
                if "offer" in chart_df.columns:
                    chart_df["label"] = chart_df["event"].astype(str) + " / " + chart_df["offer"].fillna(chart_df["market"].astype(str))
                else:
                    chart_df["label"] = chart_df["event"].astype(str) + " / " + chart_df["market"].astype(str) + " " + chart_df["line"].fillna("").astype(str) + " / " + chart_df["pick_outcome"].astype(str)
                fig = px.bar(
                    chart_df.head(25),
                    x="label",
                    y="edge_%",
                    color="signal",
                    hover_data=["pick_prob_%", "pick_best_odds", "pick_bookmaker", "coverage_books", "probabilities"],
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

        df = pd.DataFrame(rows)
        if "event" in df.columns:
            options = sorted(df["event"].dropna().unique().tolist())
            selected = st.selectbox("Event", options)
            df = df[df["event"] == selected]
        if "market" in df.columns:
            mopts = ["all"] + sorted(df["market"].dropna().astype(str).unique().tolist())
            msel = st.selectbox("Market", mopts)
            if msel != "all":
                df = df[df["market"].astype(str) == msel]
        if "line" in df.columns:
            lopts = ["all"] + [str(x) for x in sorted(df["line"].dropna().unique().tolist())]
            lsel = st.selectbox("Line", lopts)
            if lsel != "all":
                try:
                    df = df[df["line"].astype(float) == float(lsel)]
                except Exception:
                    df = df[df["line"].astype(str) == lsel]
        show_cols = [
            c for c in [
                "event", "market", "line", "best_outcome", "best_odds",
                "best_bookmaker", "coverage_books", "best_odds_by_outcome", "start_at_msk", "observed_at_msk",
            ]
            if c in df.columns
        ]
        st.dataframe(df[show_cols] if show_cols else df, width="stretch")

    def _render_score_markets(self, st: Any, px: Any) -> None:
        st.header("Score markets")
        st.caption(
            "Одна строка = матч/рынок/линия. Вероятности выведены из распределения счёта; "
            "value показывается только при валидной рыночной вероятности от >=2 букмекеров."
        )
        if self.repository is None:
            st.info("Repository is not configured.")
            return
        distributions = self.repository.score_distributions()
        if not distributions:
            st.info("Score distributions are not available yet. Run the trainer first.")
            return
        provider = st.selectbox("Distribution", ["blend", "empirical", "markov"], index=0)
        snapshots: list[Any] = []
        for event_uid in sorted({str(row.get("event_uid")) for row in distributions}):
            snapshots.extend(self.repository.last_snapshots(event_uid))
        rows = score_market_rows(distributions, snapshots, provider)
        if not rows:
            st.info("No fresh market quotes for stored score distributions.")
            return
        import pandas as pd

        df = pd.DataFrame(rows)
        if all(pd.isna(value) for value in df.get("value_ev", [])):
            df = df.drop(columns=[c for c in ["market_prob", "value_ev"] if c in df.columns])
        columns = [
            c for c in [
                "event_uid", "market", "market_canonical", "line", "outcome", "model_prob",
                "best_odds", "bookmaker", "market_prob", "value_ev",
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
            import pandas as pd
            from datetime import datetime, timezone

            pdf = pd.DataFrame(preds)
            if {"event_uid","market","model_prob_%"}.issubset(pdf.columns):
                pdf["event_start_at_dt"] = pd.to_datetime(pdf.get("event_start_at"), utc=True, errors="coerce")
                now = pd.Timestamp(datetime.now(timezone.utc))
                pdf["minutes_to_start"] = ((pdf["event_start_at_dt"] - now).dt.total_seconds() / 60).round(0)

                f1, f2 = st.columns(2)
                horizon_h = f1.slider("Горизонт, часов", 1, 168, 72, key="md_horizon")
                min_prob = f2.slider("Мин. вероятность выбора, %", 50.0, 95.0, 55.0, 0.5, key="md_min_prob")

                view = pdf.copy()
                if "sport" in view.columns:
                    view = view[view["sport"].astype(str) == TENNIS_ONLY_SPORT]
                view = view[view["minutes_to_start"].isna() | (view["minutes_to_start"] <= horizon_h * 60)]

                ranked = view.sort_values(["event_uid","market","model_prob_%","outcome"], ascending=[True,True,False,True]).copy()
                top = ranked.groupby(["event_uid","market"], as_index=False).head(1).copy()
                ties = view.groupby(["event_uid","market"])["model_prob_%"].nunique().reset_index(name="prob_levels")
                top = top.merge(ties, on=["event_uid","market"], how="left")
                top["pick"] = top["outcome"].where(top["prob_levels"].fillna(1) > 1, "no_clear_pick")
                top = top[pd.to_numeric(top["model_prob_%"], errors="coerce").fillna(0) >= float(min_prob)]

                def _status(m: Any) -> str:
                    if pd.isna(m): return "unknown"
                    m = float(m)
                    if m <= 0: return "live/recent"
                    if m <= 60: return "soon_1h"
                    if m <= 360: return "soon_6h"
                    if m <= 1440: return "today_24h"
                    return "later"
                top["status"] = top["minutes_to_start"].map(_status)
                top = top.sort_values(["minutes_to_start", "model_prob_%"], ascending=[True, False], na_position="last")

                st.caption("Ближайшие теннисные матчи первыми. Расписание часто появляется поздно — прогнозы обновляются на каждом шаге trainer.")
                cols = [c for c in ["status","event","sport","league","event_start_at_msk","minutes_to_start","market","pick","model_prob_%","odds_decimal","observed_at_msk"] if c in top.columns]
                st.dataframe(top[cols].head(120), width="stretch")
                with st.expander("Все исходы (p1/p2 и др.)"):
                    raw_cols = [c for c in ["event","sport","league","event_start_at_msk","minutes_to_start","market","outcome","model_prob_%","odds_decimal","observed_at_msk"] if c in view.columns]
                    st.dataframe(view.sort_values(["minutes_to_start","model_prob_%"], ascending=[True,False], na_position="last")[raw_cols].head(400), width="stretch")
            else:
                st.dataframe(pdf, width="stretch")
        else:
            st.info("Прогнозы модели пока пусты. Collector собрал снапшоты, но для обучения нужны результаты матчей; после шага trainer появятся fallback/baseline прогнозы.")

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
        c2.metric("OOF Brier ↓", f"{m.get('oof_brier'):.4f}" if m.get("oof_brier") is not None else "n/a")
        c3.metric("OOF Logloss ↓", f"{m.get('oof_log_loss'):.4f}" if m.get("oof_log_loss") is not None else "n/a")
        c4.metric("OOF hit rate", f"{m.get('oof_hit_rate')*100:.2f}%" if m.get("oof_hit_rate") is not None else "n/a")
        c5.metric("Alpha (blend)", f"{m.get('blend_alpha'):.2f}" if m.get("blend_alpha") is not None else "n/a")
        c6.metric("ROI (sim)", f"{m.get('roi')*100:.2f}%" if m.get("roi") is not None else "n/a")
        st.caption(
            "Качество модели показывается только на out-of-fold выборке. in_sample_* остаются в JSON "
            "как диагностика и не используются как качество. ROI/CLV — симуляция; при малой выборке "
            "edge нестабилен."
        )

        if m.get("edge_warning"):
            st.warning(str(m.get("edge_warning")))
        if m.get("bad_actual"):
            st.warning(f"bad_actual={m.get('bad_actual')} — часть результатов не сопоставилась однозначно, их нельзя считать в метриках.")

        calib = m.get("calibration_bins") or []
        if calib:
            cdf = pd.DataFrame(calib)
            if {"avg_pred", "avg_actual", "count"}.issubset(cdf.columns):
                st.subheader("Калибровка (предсказанная vs фактическая вероятность)")
                fig = px.line(cdf, x="avg_pred", y="avg_actual", markers=True, hover_data=["count", "bin_lo", "bin_hi"])
                fig.add_shape(type="line", x0=0, y0=0, x1=1, y1=1, line=dict(dash="dash", color="gray"))
                fig.update_layout(xaxis_title="Avg predicted", yaxis_title="Avg actual", height=380)
                st.plotly_chart(fig, width="stretch")

        by_market = m.get("profit_by_market") or {}
        if by_market:
            mdf = pd.DataFrame([{"market": k, "profit_units": v} for k, v in by_market.items()]).sort_values("profit_units", ascending=False)
            st.subheader("Profit by market (sim, units)")
            st.plotly_chart(px.bar(mdf, x="market", y="profit_units"), width="stretch")

        if "wf_accuracy" in df.columns and df["wf_accuracy"].notna().any():
            fig = px.line(df.sort_values("created_at"), x="created_at", y="wf_accuracy", markers=True)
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
        st.write({"n_events": data["n_events"], "n_results": data["n_results"], "paper_only": data.get("paper_only", True)})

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
                    labels = self._event_labels(repo.events_for_resolution())
            except Exception:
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
            if df["clv"].notna().any():
                fig = px.histogram(df[df["clv"].notna()], x="clv", nbins=20)
                st.plotly_chart(fig, width="stretch")

    def _render_data_health(self, st: Any, px: Any) -> None:
        st.header("Data health")
        repo = self.repository
        rows = self.adapter_status()
        import pandas as pd
        from pathlib import Path

        c1, c2, c3 = st.columns(3)
        n_events = len(repo.events_for_resolution()) if repo is not None else 0
        n_results = len(repo.results()) if repo is not None else 0
        c1.metric("Canonical events", n_events)
        c2.metric("Stored results", n_results)
        c3.metric("Adapters", len(rows))

        st.subheader("Adapter health")
        if not rows:
            st.warning("No adapter health rows recorded yet.")
        else:
            df = pd.DataFrame(rows)
            cols = [c for c in ["bookmaker","status","last_success","freshness_sec","rows_last_poll","error_count","last_error","adapter_version","payload_hash"] if c in df.columns]
            st.dataframe(df[cols] if cols else df, width="stretch")
            if "freshness_sec" in df.columns:
                stale = df[df["freshness_sec"].fillna(0) > 900]
                if not stale.empty:
                    st.warning("Stale adapters (>15m): " + ", ".join(stale["bookmaker"].astype(str).tolist()))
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
        up = st.file_uploader("CSV/XLSX file", type=["csv", "xlsx"], accept_multiple_files=False, key="results_csv_upload")
        if up is not None and st.button("Импортировать файл", type="primary", key="import_results_btn"):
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
                    report = ingest_tennis_results_report(tmp_path, repo, create_missing_events=bool(create_missing))
                    st.session_state["last_ingest_report"] = report.as_dict()
                finally:
                    try:
                        Path(tmp_path).unlink(missing_ok=True)
                    except Exception:
                        pass
                st.success("Импорт завершён. См. отчёт ниже.")
                try:
                    runtime = st.session_state.get("betdash_runtime")
                    trainer = getattr(runtime, "trainer", None) if runtime is not None else None
                    if trainer is not None and hasattr(trainer, "step"):
                        trainer.step()
                        st.info("Trainer step executed after import.")
                except Exception as e:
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
        # Not in a Streamlit script context; start-only mode.
        return


def run_dashboard_cached() -> None:
    """Streamlit-friendly entrypoint that keeps one runtime per process."""

    runtime = _get_or_create_runtime()
    try:
        runtime.render()
    except Exception:
        # Render failures should not crash background workers.
        raise
