from __future__ import annotations

from betdash.cli import app, main


def test_cli_shim_exports():
    assert app is not None
    assert callable(main)
