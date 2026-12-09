from __future__ import annotations

import pytest

import betdash.app as app_pkg


def test_lazy_exports_dashboard_members() -> None:
    from betdash.app.dashboard import StreamlitRuntime, run_dashboard

    assert app_pkg.StreamlitRuntime is StreamlitRuntime
    assert app_pkg.run_dashboard is run_dashboard


def test_lazy_export_tray_controller() -> None:
    from betdash.app.tray import TrayController

    assert app_pkg.TrayController is TrayController


def test_unknown_attribute_raises() -> None:
    with pytest.raises(AttributeError):
        app_pkg.unknown_thing
