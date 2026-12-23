from __future__ import annotations

import sys
import types

from typer.testing import CliRunner

from betdash.app import cli as cli_impl


def test_api_command_invokes_uvicorn(monkeypatch):
    calls = []

    class FakeUvicorn:
        @staticmethod
        def run(app, host, port, log_level):
            calls.append((host, port, log_level))

    fake_uvicorn = types.ModuleType("uvicorn")
    fake_uvicorn.run = staticmethod(FakeUvicorn.run)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)

    runner = CliRunner()
    result = runner.invoke(cli_impl.app, ["api", "--host", "127.0.0.1", "--port", "9999"])
    assert result.exit_code == 0, result.output
    assert calls == [("127.0.0.1", 9999, "info")]


def test_api_command_defaults(monkeypatch):
    calls = []

    class FakeUvicorn:
        @staticmethod
        def run(app, host, port, log_level):
            calls.append((host, port, log_level))

    fake_uvicorn = types.ModuleType("uvicorn")
    fake_uvicorn.run = staticmethod(FakeUvicorn.run)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)

    runner = CliRunner()
    result = runner.invoke(cli_impl.app, ["api"])
    assert result.exit_code == 0, result.output
    assert calls == [("127.0.0.1", 8000, "info")]


def test_api_command_missing_uvicorn(monkeypatch):
    monkeypatch.delitem(sys.modules, "uvicorn", raising=False)
    real_import = (
        __builtins__.__import__
        if not isinstance(__builtins__, dict)
        else __builtins__["__import__"]
    )

    def fake_import(name, *args, **kwargs):
        if name == "uvicorn":
            raise ImportError("no uvicorn")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)

    runner = CliRunner()
    result = runner.invoke(cli_impl.app, ["api"])
    assert result.exit_code != 0


def test_api_command_passes_db_path(monkeypatch):
    import os

    calls = []
    seen = {}

    class FakeUvicorn:
        @staticmethod
        def run(app, host, port, log_level):
            seen["db_path"] = os.environ.get("DB_PATH")
            seen["betdash_db_path"] = os.environ.get("BETDASH_DB_PATH")
            calls.append((host, port, log_level))

    fake_uvicorn = types.ModuleType("uvicorn")
    fake_uvicorn.run = staticmethod(FakeUvicorn.run)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.delenv("DB_PATH", raising=False)
    monkeypatch.delenv("BETDASH_DB_PATH", raising=False)

    runner = CliRunner()
    result = runner.invoke(cli_impl.app, ["api", "--db-path", "/tmp/custom.sqlite"])
    assert result.exit_code == 0, result.output
    assert calls == [("127.0.0.1", 8000, "info")]
    assert seen["db_path"] == "/tmp/custom.sqlite"
    assert seen["betdash_db_path"] is None
