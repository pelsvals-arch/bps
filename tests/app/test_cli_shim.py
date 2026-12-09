from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

import betdash.app.__main__ as app_main
import betdash.cli as shim
from betdash.app import cli as cli_impl
from betdash.cli import app, main


def _run_as_main(path: Path | str) -> None:
    """Execute a shim file as ``__main__`` without runpy's sys.modules warning."""
    spec = importlib.util.spec_from_file_location("__main__", path)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(importlib.util.module_from_spec(spec))


def test_cli_shim_exports():
    assert app is not None
    assert callable(main)


def test_cli_shim_main_guard(monkeypatch):
    monkeypatch.setattr(cli_impl, "main", lambda: 3)
    with pytest.raises(SystemExit) as exc:
        _run_as_main(shim.__file__)
    assert exc.value.code == 3


def test_app_main_guard(monkeypatch):
    monkeypatch.setattr(cli_impl, "main", lambda: 5)
    with pytest.raises(SystemExit) as exc:
        _run_as_main(app_main.__file__)
    assert exc.value.code == 5
