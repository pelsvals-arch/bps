"""Legacy app entry point - delegates to canonical betdash.app.cli."""

from __future__ import annotations

from betdash.app.cli import app, main
from betdash.config import Settings
from betdash.db.repository import Repository

__all__ = ["app", "main", "Settings", "Repository"]


if __name__ == "__main__":
    raise SystemExit(main())
