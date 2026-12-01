"""Streamlit dashboard and tray controller."""

from __future__ import annotations

from typing import TYPE_CHECKING

__all__ = ["StreamlitRuntime", "TrayController", "run_dashboard"]

if TYPE_CHECKING:
    from betdash.app.dashboard import StreamlitRuntime, run_dashboard
    from betdash.app.tray import TrayController


def __getattr__(name: str):
    if name in {"StreamlitRuntime", "run_dashboard"}:
        from betdash.app.dashboard import StreamlitRuntime, run_dashboard

        return {"StreamlitRuntime": StreamlitRuntime, "run_dashboard": run_dashboard}[name]
    if name == "TrayController":
        from betdash.app.tray import TrayController

        return TrayController
    raise AttributeError(name)
