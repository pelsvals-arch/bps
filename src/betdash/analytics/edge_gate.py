"""Shared edge/CLV gate logic for reports and CLI."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def summarize_clv(clvs: object, *, min_n: int = 30) -> dict[str, Any]:
    total_n = 0
    weighted = 0.0
    by_market: dict[str, dict[str, Any]] = {}
    if isinstance(clvs, Mapping):
        for market, v in clvs.items():
            if not isinstance(v, Mapping):
                continue
            n = int(v.get("n") or 0)
            avg = v.get("avg_clv")
            avg_f = float(avg) if avg is not None else None
            by_market[str(market)] = {"n": n, "avg_clv": avg_f}
            if avg_f is not None and n > 0:
                total_n += n
                weighted += avg_f * n
    overall_avg = (weighted / total_n) if total_n > 0 else None
    positive = bool(overall_avg is not None and overall_avg > 0)
    sufficient_n = total_n >= min_n
    return {
        "min_n": min_n,
        "total_n": total_n,
        "overall_avg_clv": overall_avg,
        "positive": positive,
        "sufficient_n": sufficient_n,
        "pass": bool(positive and sufficient_n),
        "by_market": by_market,
    }


def gate_reasons(edge_verdict: object, clv_gate: Mapping[str, Any]) -> list[str]:
    reasons: list[str] = []
    verdict = edge_verdict if isinstance(edge_verdict, Mapping) else {}
    suspicious = bool(verdict.get("market_sanity_suspicious"))
    inversion = bool(verdict.get("market_inversion_suspected"))
    sane_flag = verdict.get("market_baseline_sane")
    if sane_flag is None:
        sane = not (suspicious or inversion)
    else:
        sane = bool(sane_flag) and not (suspicious or inversion)
    if suspicious or inversion:
        reasons.append("market_baseline_sanity_suspect")
    if not verdict.get("market_baseline_available") or not sane:
        reasons.append("market_baseline_insufficient_or_not_sane")
    if not verdict.get("model_beats_market_log_loss"):
        reasons.append("model_not_beating_market_log_loss")
    if not verdict.get("bootstrap_excludes_zero_log_loss"):
        reasons.append("bootstrap_ci_does_not_exclude_zero")
    if not clv_gate.get("sufficient_n"):
        reasons.append("settled_clv_sample_too_small")
    if not clv_gate.get("positive"):
        reasons.append("settled_clv_not_positive")
    return reasons


def gate_payload(edge_verdict: object, settled_clv: object, *, min_n: int = 30) -> dict[str, Any]:
    clv_gate = summarize_clv(settled_clv, min_n=min_n)
    reasons = gate_reasons(edge_verdict, clv_gate)
    return {
        "clv_gate": clv_gate,
        "gate": "GO_CANDIDATE" if not reasons else "NO_GO",
        "gate_reasons": reasons,
    }
