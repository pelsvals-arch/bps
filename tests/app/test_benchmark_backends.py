import json
import sqlite3

from betdash.app import cli


def test_benchmark_backends_reports_unavailable_database(monkeypatch, capsys):
    class BrokenRepo:
        def __init__(self, path, init=True):
            pass

        def model_runs(self, limit=1):
            raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(cli, "Repository", BrokenRepo)

    cli.benchmark_backends(limit=1)

    output = json.loads(capsys.readouterr().out)
    assert output["backend_comparison"] == {}
    assert "unable to open database file" in output["error"]


def test_benchmark_backends_opens_repository_read_only(monkeypatch, capsys):
    captured = {}

    class FakeRepo:
        def __init__(self, path, init=True):
            captured["init"] = init

        def model_runs(self, limit=1):
            captured["limit"] = limit
            return [
                {
                    "run_id": "r1",
                    "created_at": "now",
                    "metrics_json": json.dumps(
                        {
                            "backend_comparison": {
                                "hist_gb": {"n": 30, "brier": 0.2, "log_loss": 0.5}
                            }
                        }
                    ),
                }
            ]

    monkeypatch.setattr(cli, "Repository", FakeRepo)

    cli.benchmark_backends(limit=1)

    assert captured["init"] is False
    assert captured["limit"] == 1
    output = json.loads(capsys.readouterr().out)
    assert output["backend_comparison"]["hist_gb"]["n"] == 30
