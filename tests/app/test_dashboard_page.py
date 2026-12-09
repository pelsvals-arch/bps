from __future__ import annotations

import importlib
import runpy
import sys
from pathlib import Path

import betdash.app.dashboard as dashboard

PAGE = Path(__file__).resolve().parents[2] / "src" / "betdash" / "app" / "dashboard_page.py"
MODULE = "betdash.app.dashboard_page"


def _calls(monkeypatch) -> list[bool]:
    calls: list[bool] = []
    monkeypatch.setattr(dashboard, "run_dashboard_cached", lambda: calls.append(True))
    return calls


def _import_page():
    sys.modules.pop(MODULE, None)
    try:
        return importlib.import_module(MODULE)
    finally:
        sys.modules.pop(MODULE, None)


def test_dashboard_page_runs_dashboard_when_imported(monkeypatch):
    calls = _calls(monkeypatch)

    module = _import_page()

    assert module is not None
    assert calls == [True]


def test_dashboard_page_main_guard_runs_dashboard(monkeypatch):
    calls = _calls(monkeypatch)

    runpy.run_path(str(PAGE), run_name="__main__")

    assert calls == [True]


def test_dashboard_page_inserts_src_on_path(monkeypatch):
    calls = _calls(monkeypatch)
    src = str(PAGE.resolve().parents[2])
    monkeypatch.setattr(
        sys, "path", [entry for entry in sys.path if str(Path(entry).resolve()) != src]
    )

    _import_page()

    assert src in sys.path
    assert calls == [True]
