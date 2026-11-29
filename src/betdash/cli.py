"""CLI entrypoint shim - canonical implementation lives in betdash.app.cli."""

from __future__ import annotations

from betdash.app.cli import app, main

__all__ = ["app", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
