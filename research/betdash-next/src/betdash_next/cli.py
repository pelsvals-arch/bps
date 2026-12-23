"""Command-line entry point for BetDash Next experiments."""

from __future__ import annotations

import argparse
import json
import sys

from .runner import run, write_predictions, write_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Canonical match CSV; see DATA_CONTRACT.md")
    parser.add_argument("--output", default="artifacts/report.json")
    parser.add_argument("--predictions", default="artifacts/predictions.csv")
    parser.add_argument("--min-train", type=int, default=250)
    parser.add_argument("--test-days", type=int, default=90)
    parser.add_argument("--holdout-days", type=int, default=180)
    parser.add_argument("--embargo-days", type=int, default=0)
    parser.add_argument("--logistic-c", type=float, default=0.1)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    args = parser.parse_args(argv)
    try:
        report, predictions = run(
            args.input,
            min_train=args.min_train,
            test_days=args.test_days,
            holdout_days=args.holdout_days,
            embargo_days=args.embargo_days,
            c=args.logistic_c,
            seed=args.seed,
            bootstrap_samples=args.bootstrap_samples,
        )
        write_report(args.output, report)
        write_predictions(args.predictions, predictions)
        print(
            json.dumps(
                {
                    "status": "ok" if predictions else "insufficient_data",
                    "split_status": report["walk_forward"]["split_info"].get("status", "ok"),
                    "holdout_status": report["walk_forward"]["split_info"].get("holdout", {}).get("status"),
                    "oof": report["walk_forward"]["oof_predictions"],
                    "holdout": report["walk_forward"]["holdout_predictions"],
                    "report": args.output,
                    "predictions": args.predictions,
                },
                indent=2,
            )
        )
        return 0 if predictions else 2
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"betdash-next: {exc}", file=sys.stderr)
        return 1
