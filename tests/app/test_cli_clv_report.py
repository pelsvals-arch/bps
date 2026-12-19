from __future__ import annotations

import json

from typer.testing import CliRunner

from betdash.app import cli


def test_clv_report_passes_days_option(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(cli, "_repo", lambda: "repo")
    monkeypatch.setattr(
        cli,
        "clv_report",
        lambda repo, min_samples=20, days=None: (
            calls.append((repo, min_samples, days))
            or {"overall": {"n": 0}, "by_market": {}, "by_odds_bucket": {}}
        ),
    )

    result = CliRunner().invoke(cli.app, ["clv-report", "--days", "7"])

    assert result.exit_code == 0
    assert calls == [("repo", 20, 7)]
    assert json.loads(result.output) == {
        "overall": {"n": 0},
        "by_market": {},
        "by_odds_bucket": {},
    }


def test_clv_report_defaults_to_thirty_days(monkeypatch):
    calls: list[int | None] = []
    monkeypatch.setattr(cli, "_repo", lambda: "repo")
    monkeypatch.setattr(
        cli,
        "clv_report",
        lambda repo, min_samples=20, days=None: calls.append(days) or {"overall": {"n": 0}},
    )

    result = CliRunner().invoke(cli.app, ["clv-report"])

    assert result.exit_code == 0
    assert calls == [30]
