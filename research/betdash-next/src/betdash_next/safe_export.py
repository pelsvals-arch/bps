"""Manifest-gated command-line entry point for BetDash Next SQLite exports."""

from __future__ import annotations

import argparse
import json

from .export_sqlite import export_sqlite
from .snapshot_sqlite import verify_snapshot_manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Path to a verified research snapshot")
    parser.add_argument("--snapshot-manifest", help="Snapshot provenance manifest; defaults beside --db")
    parser.add_argument("--output", required=True, help="Output canonical CSV path")
    parser.add_argument("--manifest", help="Output export manifest path")
    parser.add_argument("--source", help="Optional result source substring filter")
    args = parser.parse_args(argv)

    snapshot_manifest = verify_snapshot_manifest(args.db, args.snapshot_manifest)
    export_manifest = export_sqlite(args.db, args.output, args.manifest, args.source)
    export_manifest["snapshot_manifest_sha256"] = snapshot_manifest["snapshot_sha256"]
    export_manifest_path = (
        __import__("pathlib").Path(args.manifest).expanduser().resolve()
        if args.manifest
        else __import__("pathlib").Path(args.output).expanduser().resolve().with_suffix(".manifest.json")
    )
    export_manifest_path.write_text(
        json.dumps(export_manifest, indent=2, ensure_ascii=False) + "\\n",
        encoding="utf-8",
    )
    print(json.dumps(export_manifest, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
