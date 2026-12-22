#!/usr/bin/env python3
"""Paper-trade live tennis value signals from the local Flashscore sidecar.

Examples:
  python scripts/paper_trade.py record --prob 0.5 --limit 5
  python scripts/paper_trade.py settle
  python scripts/paper_trade.py report

Signals are stored in data/paper_signals.jsonl. Every settled signal risks
kelly_fraction * --bankroll, so reports are comparable across runs.
"""

# ruff: noqa: E402

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from betdash.config import Settings
from betdash.live.flashscore import FlashscoreClient, FlashscoreError
from betdash.live.live_odds import (
    OddsQuote,
    normalize_odds,
    quote_probabilities,
    value_signals,
)
from betdash.live.paper_trade import (
    PaperSignal,
    append_signals,
    final_match_from_entry,
    load_signals,
    settle_records,
    summarize,
)
from betdash.markets.de_vig import is_sane_book
from betdash.tennis.live import live_state_from_flashscore
from betdash.tennis.live_markets import forecast_from_flashscore

DEFAULT_LOG = Path("data/paper_signals.jsonl")


def _safe(call: Any, *args: Any) -> Any:
    try:
        return call(*args)
    except FlashscoreError:
        return {}


def _walk_matches(node: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(node, dict):
        if node.get("id") and ("periods" in node or "status" in node):
            out.append(node)
            return
        for value in node.values():
            _walk_matches(value, out)
    elif isinstance(node, list):
        for value in node:
            _walk_matches(value, out)


def _flashscore_client() -> FlashscoreClient:
    return FlashscoreClient()


def _entries(client: FlashscoreClient, *, days_back: int = 0) -> dict[str, dict[str, Any]]:
    found: list[dict[str, Any]] = []
    payloads = [_safe(client.live_matches, "tennis"), _safe(client.matches, "tennis")]
    payloads.extend(_safe(client.matches, "tennis", offset) for offset in range(1, days_back + 1))
    for payload in payloads:
        _walk_matches(payload, found)
    return {str(entry["id"]): entry for entry in found}


def _match_prior(prob: float | None, quotes: list[OddsQuote]) -> tuple[float | None, str]:
    """Use the explicit probability, else the de-vigged live match-winner market."""
    if prob is not None:
        return prob, "manual"
    winners = [
        quote
        for quote in quotes
        if quote.market == "match_winner"
        and quote.live
        and is_sane_book([quote.odds1, quote.odds2])
    ]
    if not winners:
        return None, "none"
    fair = [quote.fair_probabilities()[0] for quote in winners]
    return sum(fair) / len(fair), "market"


def record(args: argparse.Namespace) -> int:
    client = _flashscore_client()
    settings = Settings()
    entries = _entries(client)
    existing = {
        (signal.match_id, signal.market, signal.line, signal.side)
        for signal in load_signals(args.log)
    }
    recorded: list[PaperSignal] = []
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for match_id, entry in list(entries.items())[: args.limit]:
        state = live_state_from_flashscore(entry, best_of=args.best_of)
        if state is None or state.decided:
            continue
        quotes = normalize_odds(_safe(client.match_odds, match_id))
        if not quotes:
            continue
        prior, prior_source = _match_prior(args.prob, quotes)
        if prior is None:
            continue
        points = _safe(client.match_point_by_point, match_id)
        report = forecast_from_flashscore(entry, points, prior, best_of=args.best_of)
        serve = report.get("serve_point_probability") or {}
        probabilities = quote_probabilities(
            state,
            float(serve.get("p1", 0.62)),
            float(serve.get("p2", 0.62)),
            quotes,
        )
        signals = value_signals(
            quotes,
            probabilities,
            min_edge=args.min_edge,
            kelly_fraction=settings.kelly_fraction,
        )
        for signal in signals:
            item = PaperSignal(
                recorded_at=stamp,
                match_id=match_id,
                player1=str((entry.get("home") or {}).get("name") or ""),
                player2=str((entry.get("away") or {}).get("name") or ""),
                market=signal.market,
                line=signal.line,
                side=signal.side,
                odds=signal.odds,
                model_probability=signal.model_probability,
                market_probability=signal.market_probability,
                edge=signal.edge,
                kelly_fraction=signal.kelly_fraction,
                set_index=state.sets_p1 + state.sets_p2,
                state={
                    "sets": [state.sets_p1, state.sets_p2],
                    "games": [state.games_p1, state.games_p2],
                    "points": [state.points_p1, state.points_p2],
                    "prior": round(prior, 4),
                    "prior_source": prior_source,
                },
            )
            key = (item.match_id, item.market, item.line, item.side)
            if key in existing:
                continue
            existing.add(key)
            recorded.append(item)
    written = append_signals(args.log, recorded)
    print(json.dumps({"ok": True, "recorded": written, "log": str(args.log)}, ensure_ascii=False))
    return 0


def _write_records(path: Path | str, records: list[PaperSignal]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record.as_dict(), ensure_ascii=False, default=str) + "\n")
    os.replace(tmp, target)


def settle(args: argparse.Namespace) -> int:
    client = _flashscore_client()
    records = load_signals(args.log)
    open_ids = {record.match_id for record in records if record.status == "open"}
    finals = {}
    if open_ids:
        entries = _entries(client, days_back=getattr(args, "days_back", 0))
        for match_id in open_ids:
            entry = entries.get(match_id)
            if entry is None:
                continue
            final = final_match_from_entry(entry)
            if final is not None:
                finals[match_id] = final
    updated = settle_records(records, finals)
    _write_records(args.log, updated)
    print(
        json.dumps(
            {
                "ok": True,
                "open": len(open_ids),
                "settled": sum(1 for record in updated if record.status != "open"),
                "log": str(args.log),
            },
            ensure_ascii=False,
        )
    )
    return 0


def report(args: argparse.Namespace) -> int:
    summary = summarize(load_signals(args.log), bankroll=args.bankroll)
    print(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
    return 0


def cycle(args: argparse.Namespace) -> int:
    """Record, settle and report in one timer-friendly run."""
    record(args)
    settle(args)
    return report(args)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", default=str(DEFAULT_LOG), help="signal JSONL path")
    sub = parser.add_subparsers(dest="command", required=True)

    rec = sub.add_parser("record", help="record live value signals")
    rec.add_argument(
        "--prob",
        type=float,
        default=None,
        help="pre-match P(player 1 wins); default: live match-winner market",
    )
    rec.add_argument("--best-of", type=int, default=3, choices=(3, 5))
    rec.add_argument("--limit", type=int, default=5)
    rec.add_argument("--min-edge", type=float, default=0.03)
    rec.set_defaults(func=record)

    stl = sub.add_parser("settle", help="settle open signals against final scores")
    stl.add_argument("--days-back", type=int, default=0)
    stl.set_defaults(func=settle)

    rep = sub.add_parser("report", help="staking summary")
    rep.add_argument("--bankroll", type=float, default=1000.0)
    rep.set_defaults(func=report)

    cyc = sub.add_parser("cycle", help="record, settle and report once")
    cyc.add_argument("--prob", type=float, default=None)
    cyc.add_argument("--best-of", type=int, default=3, choices=(3, 5))
    cyc.add_argument("--limit", type=int, default=5)
    cyc.add_argument("--min-edge", type=float, default=0.03)
    cyc.add_argument("--bankroll", type=float, default=1000.0)
    cyc.add_argument("--days-back", type=int, default=0)
    cyc.set_defaults(func=cycle)

    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
