from __future__ import annotations

import json
from datetime import datetime, timezone

from betdash import ingest
from betdash.config import Settings
from betdash.db.repository import AdapterHealth, Repository
from betdash.ingest.collector import Collector, emit_alert
from betdash.normalize import EntityRegistry
from betdash.normalize.models import RawOdd

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


class ToggleAdapter:
    bookmaker = "pari"
    adapter_version = "fake/1"

    def __init__(self) -> None:
        self.fail = True

    def fetch_snapshot(self):
        if self.fail:
            raise RuntimeError("boom")
        return [
            RawOdd(
                bookmaker="pari",
                source_event_id="ev1",
                sport="tennis",
                league="ATP",
                participants=("Djokovic N.", "Sinner J."),
                market="match_winner",
                outcome="p1",
                odds_decimal=2.0,
                observed_at=NOW,
                is_live=False,
                start_at=NOW,
            )
        ]

    def health(self):
        return AdapterHealth(
            bookmaker=self.bookmaker,
            status="degraded" if self.fail else "ok",
            last_success=None,
            error_count=0,
            adapter_version=self.adapter_version,
        )


def _settings(tmp_path, **overrides) -> Settings:
    return Settings(db_path=str(tmp_path / "betdash.sqlite"), **overrides)


def _alert_lines(tmp_path) -> list[dict]:
    path = tmp_path / "alerts.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_degraded_alert_fires_once_per_consecutive_streak(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest.collector, "_sleep", lambda seconds: None, raising=False)
    settings = _settings(tmp_path, alert_degraded_polls=2)
    repo = Repository(str(tmp_path / "b.sqlite"))
    adapter = ToggleAdapter()
    collector = Collector(settings, repo, [adapter], EntityRegistry({}))

    collector.poll_once()
    assert _alert_lines(tmp_path) == []  # one degraded poll is below the threshold

    collector.poll_once()
    lines = _alert_lines(tmp_path)
    assert len(lines) == 1
    assert lines[0]["kind"] == "adapter_degraded"
    assert lines[0]["bookmaker"] == "pari"
    assert lines[0]["consecutive"] == 2
    assert lines[0]["last_error"].startswith("RuntimeError: boom")

    collector.poll_once()  # still degraded: no duplicate alert for the same streak
    assert len(_alert_lines(tmp_path)) == 1

    adapter.fail = False
    assert collector.poll_once() == 1  # recovery resets the streak

    adapter.fail = True
    collector.poll_once()
    collector.poll_once()
    assert len(_alert_lines(tmp_path)) == 2


def test_emit_alert_posts_webhook_best_effort(tmp_path, monkeypatch):
    captured: dict = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"ok"

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(ingest.collector.urlrequest, "urlopen", fake_urlopen)
    settings = _settings(tmp_path, alert_webhook_url="https://alerts.example/hook")

    emit_alert(settings, "test_kind", "hello", value=7)

    request = captured["request"]
    assert request.full_url == "https://alerts.example/hook"
    assert request.get_method() == "POST"
    payload = json.loads(request.data)
    assert payload["kind"] == "test_kind"
    assert payload["value"] == 7
    assert captured["timeout"] == ingest.collector._ALERT_WEBHOOK_TIMEOUT_SECONDS


def test_emit_alert_never_raises(tmp_path, monkeypatch):
    def broken_urlopen(*args, **kwargs):
        raise OSError("network down")

    monkeypatch.setattr(ingest.collector.urlrequest, "urlopen", broken_urlopen)
    settings = _settings(tmp_path, alert_webhook_url="https://alerts.example/hook")
    emit_alert(settings, "test_kind", "webhook fails")

    # A directory cannot be opened for appending: the file path must fail quietly too.
    monkeypatch.setattr(ingest.collector, "alerts_path", lambda settings: tmp_path)
    emit_alert(settings, "test_kind", "file fails")
    assert ingest.collector.alerts_path(settings) == tmp_path
