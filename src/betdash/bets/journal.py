"""Personal bet journal: records, settles, and reports real money bets."""

from __future__ import annotations

import json
import logging
import math
import statistics
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from betdash.bets.errors import RiskBlocked
from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.markets.de_vig import implied_probs
from betdash.risk.engine import ExposureState, RiskEngine

logger = logging.getLogger(__name__)

DEFAULT_CONFIDENCE_Z = 1.96
# Effective sample size used for the lower confidence bound when neither the
# caller nor the latest model run provides one. Conservative on purpose: a
# smaller n widens the interval and shrinks the recommended stake.
DEFAULT_EFFECTIVE_SAMPLES = 100.0


def wilson_lower_bound(p: float, n: float, z: float = DEFAULT_CONFIDENCE_Z) -> float:
    """Lower bound of the Wilson score interval for ``p`` estimated from ``n`` samples."""
    prob = min(max(float(p), 0.0), 1.0)
    samples = float(n)
    if not math.isfinite(samples) or samples <= 0:
        return 0.0
    z2 = z * z
    denom = 1.0 + z2 / samples
    center = (prob + z2 / (2.0 * samples)) / denom
    margin = (z / denom) * math.sqrt(prob * (1.0 - prob) / samples + z2 / (4.0 * samples * samples))
    return max(0.0, min(prob, center - margin))


@dataclass(frozen=True, slots=True)
class BetRecommendation:
    """Stake sizing decision with the reasons behind it."""

    accepted: bool
    stake: float
    fraction: float
    reasons: tuple[str, ...]
    odds_decimal: float
    model_prob: float
    model_prob_lower: float
    market_prob: float | None
    edge: float | None
    kelly_full: float
    kelly_stake: float
    effective_samples: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class BetJournal:
    def __init__(self, repo: Repository, settings: Settings | None = None):
        self.repo = repo
        self.settings = settings or Settings()

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def current_bankroll(self) -> float:
        with self.repo.connection() as conn:
            row = conn.execute("SELECT amount FROM bankroll WHERE id = 1").fetchone()
        return float(row["amount"]) if row else 0.0

    def set_bankroll(self, amount: float) -> None:
        """Set bankroll to an explicit amount (for initialization/correction)."""
        if amount < 0:
            raise ValueError("bankroll must be >= 0")
        with self.repo.connection() as conn:
            conn.execute(
                "UPDATE bankroll SET amount = ?, updated_at = ? WHERE id = 1",
                (float(amount), self._now()),
            )
            conn.commit()

    def _set_bankroll(self, amount: float) -> None:
        # Backward-compatible alias for internal callers.
        self.set_bankroll(amount)

    def open_positions(self) -> list[dict[str, Any]]:
        with self.repo.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM bets WHERE settled_at IS NULL ORDER BY placed_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def _risk_state(self) -> ExposureState:
        with self.repo.connection() as conn:
            rows = conn.execute(
                """
                SELECT b.event_uid, b.market, b.stake, e.league, e.sport
                FROM bets b
                LEFT JOIN predictions p ON p.prediction_id = b.prediction_id
                LEFT JOIN canonical_events e ON e.event_uid = b.event_uid
                WHERE b.settled_at IS NULL
                """
            ).fetchall()
            losses = conn.execute(
                """
                SELECT pnl FROM bets
                WHERE settled_at IS NOT NULL
                  AND date(settled_at, 'localtime') = date('now', 'localtime')
                """
            ).fetchall()

        event_exposure: dict[str, float] = defaultdict(float)
        league_exposure: dict[str, float] = defaultdict(float)
        sport_exposure: dict[str, float] = defaultdict(float)
        correlated_exposure: dict[str, float] = defaultdict(float)
        for row in rows:
            stake = float(row["stake"] or 0.0)
            event_uid = str(row["event_uid"] or "")
            market = str(row["market"] or "")
            event_exposure[event_uid] += stake
            league_exposure[str(row["league"] or "")] += stake
            sport_exposure[str(row["sport"] or "")] += stake
            correlated_exposure[f"{event_uid}:{market}"] += stake
        daily_loss = -sum(
            float(row["pnl"] or 0.0) for row in losses if float(row["pnl"] or 0.0) < 0
        )
        return ExposureState(
            event_exposure=dict(event_exposure),
            league_exposure=dict(league_exposure),
            sport_exposure=dict(sport_exposure),
            daily_loss=max(0.0, daily_loss),
            correlated_exposure=dict(correlated_exposure),
        )

    def _risk_decision(self, pred: Any, stake: float, odds_taken: float) -> Any:
        engine = RiskEngine()
        signal = {
            "stake": float(stake),
            "odds_decimal": float(odds_taken),
            "event_uid": pred["event_uid"],
            "market": pred["market"],
        }
        return engine.evaluate(
            signal,
            state=self._risk_state(),
            adapter_health=self.repo.list_adapter_health(),
        )

    def _effective_samples(self) -> float:
        """Sample size behind a model probability, from the latest model run."""
        try:
            runs = self.repo.model_runs(limit=1)
        except Exception:
            logger.debug("journal: model run lookup failed", exc_info=True)
            return DEFAULT_EFFECTIVE_SAMPLES
        for run in runs:
            metrics = run.get("metrics") or {}
            for key in ("oof_samples", "samples"):
                raw = metrics.get(key)
                if raw is None:
                    continue
                try:
                    value = float(raw)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(value) and value > 0:
                    return value
        return DEFAULT_EFFECTIVE_SAMPLES

    def _event_exposure(self, event_uid: str) -> float:
        """Stake currently at risk on one event (open bets only)."""
        if not event_uid:
            return 0.0
        with self.repo.connection() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(stake), 0) FROM bets "
                "WHERE settled_at IS NULL AND event_uid = ?",
                (event_uid,),
            ).fetchone()
        return float(row[0] or 0.0) if row else 0.0

    def _daily_exposure(self) -> float:
        """Stake placed today (local date), settled or not, as daily turnover."""
        with self.repo.connection() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(stake), 0) FROM bets
                WHERE date(placed_at, 'localtime') = date('now', 'localtime')
                """
            ).fetchone()
        return float(row[0] or 0.0) if row else 0.0

    def recommend(
        self,
        model_prob: float,
        odds_decimal: float,
        *,
        market_prob: float | None = None,
        market_odds: Mapping[str, float] | None = None,
        outcome: str | None = None,
        model_prob_lower: float | None = None,
        effective_samples: float | None = None,
        z: float = DEFAULT_CONFIDENCE_Z,
        event_uid: str = "",
        bankroll: float | None = None,
        kelly_fraction: float | None = None,
        min_edge: float | None = None,
        max_event_exposure: float | None = None,
        max_daily_exposure: float | None = None,
    ) -> BetRecommendation:
        """Size a bet with fractional Kelly on the model's lower confidence bound.

        The edge is measured against the de-vigged market probability, never
        against the raw implied price. ``market_odds`` may be given as an
        outcome -> decimal odds mapping instead of ``market_prob``; it is
        de-vigged here. Exposure caps reject (stake 0) with a reason instead of
        silently reducing the stake.
        """
        odds = float(odds_decimal)
        if not math.isfinite(odds) or odds <= 1.0:
            raise ValueError("odds must be > 1.0")
        prob = float(model_prob)
        if not math.isfinite(prob) or not 0.0 < prob < 1.0:
            raise ValueError("model_prob must be in (0, 1)")

        if market_prob is None and market_odds:
            prices = [float(value) for value in market_odds.values()]
            devigged = implied_probs(prices)
            if outcome is not None and outcome in market_odds:
                market_prob = devigged[list(market_odds).index(outcome)]
            elif len(devigged) == 1:
                market_prob = devigged[0]

        samples = float(effective_samples) if effective_samples is not None else None
        if samples is None or not math.isfinite(samples) or samples <= 0:
            samples = self._effective_samples()
        lower = (
            float(model_prob_lower)
            if model_prob_lower is not None
            else wilson_lower_bound(prob, samples, z)
        )
        lower = min(max(lower, 0.0), prob)

        market = None
        edge: float | None = None
        if market_prob is not None:
            market = min(max(float(market_prob), 1e-6), 1.0 - 1e-6)
            edge = lower - market

        settings = self.settings
        fraction_setting = (
            float(settings.kelly_fraction) if kelly_fraction is None else float(kelly_fraction)
        )
        min_edge_setting = float(settings.min_edge) if min_edge is None else float(min_edge)
        event_cap = (
            float(settings.max_event_exposure)
            if max_event_exposure is None
            else float(max_event_exposure)
        )
        daily_cap = (
            float(settings.max_daily_exposure)
            if max_daily_exposure is None
            else float(max_daily_exposure)
        )
        br = float(bankroll) if bankroll is not None else self.current_bankroll()
        if not math.isfinite(br):
            # NaN/inf would slip past both the ``br <= 0`` guard and the
            # ``kelly_stake > 0`` exposure checks and yield a NaN stake.
            br = 0.0

        b = odds - 1.0
        kelly_full = (lower * odds - 1.0) / b if b > 0 else 0.0
        fraction = min(max(kelly_full, 0.0) * max(fraction_setting, 0.0), 1.0)
        kelly_stake = fraction * max(br, 0.0)

        reasons: list[str] = []
        if market is None:
            reasons.append("market_prob_missing")
        elif edge is not None and edge < min_edge_setting:
            reasons.append("edge_below_min_edge")
        if br <= 0.0:
            reasons.append("no_bankroll")
        if kelly_full <= 0.0:
            reasons.append("negative_kelly")
        if kelly_stake > 0.0:
            if event_uid and self._event_exposure(event_uid) + kelly_stake > event_cap:
                reasons.append("max_event_exposure")
            if self._daily_exposure() + kelly_stake > daily_cap:
                reasons.append("max_daily_exposure")

        accepted = not reasons
        return BetRecommendation(
            accepted=accepted,
            stake=kelly_stake if accepted else 0.0,
            fraction=fraction if accepted else 0.0,
            reasons=("accepted",) if accepted else tuple(reasons),
            odds_decimal=odds,
            model_prob=prob,
            model_prob_lower=lower,
            market_prob=market,
            edge=edge,
            kelly_full=kelly_full,
            kelly_stake=kelly_stake,
            effective_samples=samples,
        )

    def recommend_for_prediction(
        self,
        prediction_id: str,
        *,
        odds_taken: float | None = None,
        **kwargs: Any,
    ) -> BetRecommendation:
        """Size a bet for a stored prediction (market_prob is already de-vigged)."""
        with self.repo.connection() as conn:
            row = conn.execute(
                """
                SELECT event_uid, market, outcome, model_prob, market_prob, odds_decimal
                FROM predictions WHERE prediction_id = ?
                """,
                (prediction_id,),
            ).fetchone()
        if row is None:
            raise ValueError(f"prediction_id {prediction_id} not found")
        odds = odds_taken if odds_taken is not None else row["odds_decimal"]
        if odds is None:
            raise ValueError(f"prediction_id {prediction_id} has no odds")
        kwargs.setdefault("event_uid", str(row["event_uid"] or ""))
        kwargs.setdefault("outcome", str(row["outcome"] or ""))
        return self.recommend(
            float(row["model_prob"]),
            float(odds),
            market_prob=row["market_prob"],
            **kwargs,
        )

    def place(
        self,
        prediction_id: str,
        stake: float,
        odds_taken: float,
        bookmaker: str | None = None,
        notes: str | None = None,
        risk_override: bool = False,
    ) -> dict[str, Any]:
        """Record a real bet. Stake is subtracted from bankroll immediately."""
        if math.isnan(stake) or stake <= 0:
            raise ValueError("stake must be a finite number > 0")
        if math.isnan(odds_taken) or odds_taken <= 1.0:
            raise ValueError("odds must be a finite number > 1.0")

        with self.repo.connection() as conn:
            pred = conn.execute(
                """
                SELECT prediction_id, event_uid, market, line, outcome, bookmaker
                FROM predictions WHERE prediction_id = ?
                """,
                (prediction_id,),
            ).fetchone()
        if pred is None:
            raise ValueError(f"prediction_id {prediction_id} not found")

        decision = self._risk_decision(pred, stake, odds_taken)
        downgrade_unknown_health = decision.status == "kill_switch" and decision.reasons == (
            "kill_switch_adapter_health_unknown",
        )
        if decision.status == "kill_switch" and (not downgrade_unknown_health or not risk_override):
            raise RiskBlocked(decision)
        if decision.status == "skipped" and not risk_override:
            raise RiskBlocked(decision)
        risk_status = "skipped" if decision.status != "allowed" else "allowed"
        if risk_status == "skipped":
            reason_note = "risk: " + ", ".join(decision.reasons)
            notes = f"{notes} | {reason_note}" if notes else reason_note

        with self.repo.connection() as conn:
            row = conn.execute("SELECT amount FROM bankroll WHERE id = 1").fetchone()
            bankroll_before = float(row["amount"]) if row else 0.0
            if stake > bankroll_before:
                raise ValueError(f"stake {stake} exceeds bankroll {bankroll_before}")
            bankroll_after = bankroll_before - stake

            bet = {
                "bet_id": str(uuid4()),
                "prediction_id": prediction_id,
                "event_uid": pred["event_uid"],
                "market": pred["market"],
                "line": pred["line"],
                "outcome": pred["outcome"],
                "stake": float(stake),
                "odds_taken": float(odds_taken),
                "bookmaker": bookmaker or pred["bookmaker"],
                "placed_at": self._now(),
                "settled_at": None,
                "result": None,
                "pnl": None,
                "bankroll_before": bankroll_before,
                "bankroll_after": bankroll_after,
                "notes": notes,
                "risk_status": risk_status,
                "risk_reasons": decision.reasons,
            }
            conn.execute(
                """
                INSERT INTO bets(bet_id, prediction_id, event_uid, market, line, outcome,
                                 stake, odds_taken, bookmaker, placed_at, settled_at, result,
                                 pnl, bankroll_before, bankroll_after, notes, risk_status, risk_reasons)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?, ?, ?, ?, ?)
                """,
                (
                    bet["bet_id"],
                    bet["prediction_id"],
                    bet["event_uid"],
                    bet["market"],
                    bet["line"],
                    bet["outcome"],
                    bet["stake"],
                    bet["odds_taken"],
                    bet["bookmaker"],
                    bet["placed_at"],
                    bet["bankroll_before"],
                    bet["bankroll_after"],
                    bet["notes"],
                    bet["risk_status"],
                    json.dumps(list(bet["risk_reasons"])),
                ),
            )
            conn.execute(
                "UPDATE bankroll SET amount = ?, updated_at = ? WHERE id = 1",
                (bankroll_after, self._now()),
            )
            conn.commit()
        return bet

    def settle(self, bet_id: str, won: bool, notes: str | None = None) -> dict[str, Any]:
        settled_at = self._now()
        with self.repo.connection() as conn:
            row = conn.execute("SELECT * FROM bets WHERE bet_id = ?", (bet_id,)).fetchone()
            if row is None:
                raise ValueError(f"bet {bet_id} not found")
            if row["settled_at"] is not None:
                raise ValueError(f"bet {bet_id} already settled")

            stake = float(row["stake"])
            odds = float(row["odds_taken"])
            pnl = (odds - 1.0) * stake if won else -stake
            br = conn.execute("SELECT amount FROM bankroll WHERE id = 1").fetchone()
            bankroll_before = float(br["amount"]) if br else 0.0
            bankroll_after = bankroll_before + (stake + pnl if won else 0.0)

            conn.execute(
                """
                UPDATE bets SET settled_at = ?, result = ?, pnl = ?,
                                bankroll_after = ?, notes = COALESCE(?, notes)
                WHERE bet_id = ?
                """,
                (settled_at, 1 if won else 0, pnl, bankroll_after, notes, bet_id),
            )
            conn.execute(
                "UPDATE bankroll SET amount = ?, updated_at = ? WHERE id = 1",
                (bankroll_after, settled_at),
            )
            conn.commit()
        return {
            **dict(row),
            "settled_at": settled_at,
            "result": 1 if won else 0,
            "pnl": pnl,
            "bankroll_after": bankroll_after,
        }

    def report(self) -> dict[str, Any]:
        with self.repo.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM bets WHERE settled_at IS NOT NULL ORDER BY settled_at"
            ).fetchall()

        n = len(rows)
        if n == 0:
            return {"n_bets": 0, "bankroll": self.current_bankroll(), "message": "no settled bets"}

        total_stake = sum(float(r["stake"]) for r in rows)
        total_pnl = sum(float(r["pnl"] or 0) for r in rows)
        wins = sum(1 for r in rows if r["result"] == 1)
        losses = n - wins
        roi = total_pnl / total_stake if total_stake > 0 else None

        equity = [float(rows[0]["bankroll_before"])]
        for r in rows:
            equity.append(float(r["bankroll_after"]))
        peak = equity[0]
        max_dd = 0.0
        max_dd_amount = 0.0
        for v in equity:
            peak = max(peak, v)
            if peak > 0:
                max_dd = max(max_dd, (peak - v) / peak)
            max_dd_amount = max(max_dd_amount, peak - v)

        with self.repo.connection() as conn:
            clv_rows = conn.execute(
                """
                SELECT p.clv FROM bets b
                JOIN predictions p ON p.prediction_id = b.prediction_id
                WHERE b.settled_at IS NOT NULL AND p.clv IS NOT NULL
                """
            ).fetchall()
        clvs = [float(r["clv"]) for r in clv_rows if r["clv"] is not None]
        avg_clv = sum(clvs) / len(clvs) if clvs else None
        median_clv = statistics.median(clvs) if clvs else None
        pos_clv_pct = sum(1 for c in clvs if c > 0) / len(clvs) if clvs else None

        return {
            "n_bets": n,
            "wins": wins,
            "losses": losses,
            "hit_rate": wins / n,
            "total_staked": total_stake,
            "total_pnl": total_pnl,
            "roi": roi,
            "max_drawdown": max_dd,
            "max_drawdown_amount": max_dd_amount,
            "avg_clv": avg_clv,
            "median_clv": median_clv,
            "positive_clv_pct": pos_clv_pct,
            "clv_n": len(clvs),
            "bankroll": self.current_bankroll(),
        }
