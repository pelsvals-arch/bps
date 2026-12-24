"""Matched-subset pre-match betting-training report and hard NO_GO gate."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from betdash.analytics.edge_gate import summarize_clv
from betdash.analytics.holdout import bootstrap_delta_ci, evaluate_holdout

MIN_MATCHED_MATCHES = 500
MIN_MATCHED_PAIRS = 1000
MIN_MATCH_CLUSTERS = 100
MIN_SETTLED_CLV = 30


def betting_training_gate(report: Mapping[str, Any]) -> dict[str, Any]:
    """Return GO_CANDIDATE only when every matched-subset quality condition passes."""
    reasons: list[str] = []
    matched_matches = int(report.get("matched_matches") or 0)
    matched_pairs = int(report.get("matched_pairs") or 0)
    cluster_count = int(report.get("cluster_count") or 0)

    if matched_matches < MIN_MATCHED_MATCHES:
        reasons.append("matched_matches_below_minimum")
    if matched_pairs < MIN_MATCHED_PAIRS:
        reasons.append("matched_pairs_below_minimum")
    if cluster_count < MIN_MATCH_CLUSTERS:
        reasons.append("matched_match_clusters_below_minimum")

    market_raw = report.get("market")
    model_raw = report.get("model")
    bootstrap_raw = report.get("bootstrap")
    market: Mapping[str, Any] = market_raw if isinstance(market_raw, Mapping) else {}
    model: Mapping[str, Any] = model_raw if isinstance(model_raw, Mapping) else {}
    bootstrap: Mapping[str, Any] = bootstrap_raw if isinstance(bootstrap_raw, Mapping) else {}

    market_ll = market.get("log_loss")
    model_ll = model.get("log_loss")
    if market_ll is None or model_ll is None:
        reasons.append("model_or_market_log_loss_unavailable")
    elif not float(model_ll) < float(market_ll):
        reasons.append("model_not_beating_market_log_loss")

    favors_raw = bootstrap.get("favors_model")
    favors: Mapping[str, Any] = favors_raw if isinstance(favors_raw, Mapping) else {}
    if not bool(favors.get("log_loss")):
        reasons.append("bootstrap_ci_does_not_exclude_zero")

    clv_gate = summarize_clv(report.get("settled_clv"), min_n=MIN_SETTLED_CLV)
    if not clv_gate["sufficient_n"]:
        reasons.append("settled_clv_sample_too_small")
    if not clv_gate["positive"]:
        reasons.append("settled_clv_not_positive")

    market_sanity_raw = report.get("market_sanity")
    market_sanity: Mapping[str, Any] = (
        market_sanity_raw if isinstance(market_sanity_raw, Mapping) else {}
    )
    if market_sanity.get("n", 0) and (
        bool(market_sanity.get("inversion_suspected")) or bool(market_sanity.get("suspicious"))
    ):
        reasons.append("market_baseline_sanity_suspect")

    return {
        "gate": "NO_GO" if reasons else "GO_CANDIDATE",
        "gate_reasons": sorted(set(reasons)),
        "clv_gate": clv_gate,
    }


def matched_subset_report(
    repo: Any,
    *,
    rows: list[dict[str, Any]] | None = None,
    excluded_by_reason: Mapping[str, int] | None = None,
    holdout_days: int = 60,
) -> dict[str, Any]:
    """Evaluate a matched pre-match subset and always return a hard gate."""
    if rows is None:
        if repo is None:
            rows = []
        else:
            from betdash.analytics.matched_subset import build_matched_subset

            subset = build_matched_subset(repo, holdout_days=holdout_days)
            rows = subset["rows"]
            excluded_by_reason = subset["excluded_by_reason"]

    if rows is None:
        rows = []
    matched_rows = [dict(row) for row in rows]
    clusters: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in matched_rows:
        clusters[str(row.get("event_uid") or "")].append(row)
    cluster_count = len(clusters)

    holdout = evaluate_holdout(matched_rows)
    bootstrap = bootstrap_delta_ci(matched_rows, n=2000, seed=7)

    settled_clv: dict[str, dict[str, Any]] = {}
    clvs: dict[str, list[float]] = defaultdict(list)
    for row in matched_rows:
        try:
            clv = float(row["clv"])
        except KeyError, TypeError, ValueError:
            continue
        if math.isfinite(clv):
            clvs[str(row.get("market") or "match_winner")].append(clv)
    for market, values in clvs.items():
        settled_clv[market] = {
            "n": len(values),
            "avg_clv": sum(values) / len(values) if values else None,
        }

    matched_matches = cluster_count
    matched_pairs = len(matched_rows)

    report: dict[str, Any] = {
        "sample_type": "matched_pre_match_holdout_not_oof",
        "holdout_days": holdout_days,
        "matched_matches": matched_matches,
        "matched_pairs": matched_pairs,
        "cluster_count": cluster_count,
        "bootstrap_unit": "match",
        "bootstrap_samples": 2000,
        "excluded_by_reason": dict(excluded_by_reason or {}),
        "model": {
            "log_loss": holdout.get("log_loss"),
            "brier": holdout.get("brier"),
        },
        "market": {
            "n": holdout.get("market_n"),
            "log_loss": holdout.get("market_log_loss"),
            "brier": holdout.get("market_brier"),
        },
        "market_sanity": holdout.get("market_sanity"),
        "closing": {"n": 0, "beats_closing_log_loss": None},
        "bootstrap": bootstrap,
        "settled_clv": settled_clv,
    }
    gate = betting_training_gate(report)
    report.update(gate)
    return report
