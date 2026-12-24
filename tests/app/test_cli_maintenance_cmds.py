from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from betdash.app import cli
from betdash.db.repository import Repository, Snapshot
from betdash.models.model_artifact import write_maintenance_report
from betdash.normalize.models import CanonicalEvent


def _invoke(args: list[str]):
    return CliRunner().invoke(cli.app, args)


def _fake_settings(tmp_path, monkeypatch) -> SimpleNamespace:
    settings = SimpleNamespace(
        db_path=str(tmp_path / "t.sqlite"),
        checkpoint_dir=str(tmp_path / "ckpt"),
    )
    monkeypatch.setattr(cli, "Settings", lambda *a, **kw: settings)
    return settings


def _seed_edge_status_db(tmp_path) -> Repository:
    repo = Repository(str(tmp_path / "t.sqlite"))
    repo.save_snapshots(
        [
            Snapshot(
                "e1", "b1", "match_winner", "p1", 2.0, "2026-12-20T10:00:00+00:00", "s1", "v1"
            ),
            Snapshot(
                "e1", "b1", "match_winner", "p2", 2.0, "2026-12-20T10:00:00+00:00", "s1", "v1"
            ),
        ]
    )
    return repo


def test_betting_training_cmd_prints_gate(tmp_path, monkeypatch):
    _fake_settings(tmp_path, monkeypatch)
    Repository(str(tmp_path / "t.sqlite"))

    result = _invoke(["betting-training", "--holdout-days", "60"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["gate"] == "NO_GO"
    assert "matched_matches_below_minimum" in payload["gate_reasons"]


def test_edge_status_reports_checkpoint_snapshots_and_artifact(tmp_path, monkeypatch):
    settings = _fake_settings(tmp_path, monkeypatch)
    _seed_edge_status_db(tmp_path)
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "trainer_checkpoint.json").write_text(
        json.dumps(
            {
                "processed_rows": [
                    {
                        "event_uid": "e1",
                        "market_p1": 0.55,
                        "event_start_at": "2026-12-20T12:00:00+00:00",
                    },
                    {"event_uid": "e2", "event_start_at": "2026-12-21T12:00:00+00:00"},
                ],
                "processed_event_uids": ["e1", "e2"],
            }
        )
    )
    (ckpt / "trainer_model.json").write_text(
        json.dumps(
            {
                "backend_type": "blend_top2",
                "source": "maintenance",
                "created_at": "2026-12-22T00:00:00+00:00",
                "rows_count": 2000,
                "features_version": "baseline-v3",
            }
        )
    )
    write_maintenance_report(
        ckpt,
        {
            "artifact_written": True,
            "backend_type": "blend_top2",
            "backend_selection": {"selected": "blend_top2"},
            "settled_clv": {"match_winner": {"n": 12, "avg_clv": 0.01}},
            "metrics": {"holdout": {"n": 400}, "edge_verdict": {"verdict": "NO_GO"}},
        },
    )

    result = _invoke(["edge-status"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["processed_rows"] == {
        "total": 2,
        "with_market_p1": 1,
        "min_time": "2026-12-20T12:00:00+00:00",
        "max_time": "2026-12-21T12:00:00+00:00",
    }
    assert payload["odds_snapshots"]["count"] == 2
    assert payload["eligible_snapshot_candidates"]["snapshot_uids"] == 1
    assert payload["model_artifact"]["backend_type"] == "blend_top2"
    assert payload["report_backend_type"] == "blend_top2"
    # DB has no settled CLV rows; report's settled_clv is the fallback.
    assert payload["settled_clv"] == {"match_winner": {"n": 12, "avg_clv": 0.01}}
    assert payload["holdout"]["n"] == 400
    assert settings.checkpoint_dir == str(ckpt)


def test_edge_status_tolerates_broken_checkpoint_json(tmp_path, monkeypatch):
    _fake_settings(tmp_path, monkeypatch)
    _seed_edge_status_db(tmp_path)
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "trainer_checkpoint.json").write_text("{broken json")
    (ckpt / "trainer_model.json").write_text("{also broken")

    result = _invoke(["edge-status"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["processed_rows"]["total"] == 0
    assert payload["model_artifact"] == {"error": "unreadable"}


def test_prune_players_cmd_exit_codes(tmp_path, monkeypatch):
    _fake_settings(tmp_path, monkeypatch)
    calls: list[dict[str, object]] = []

    def fake_prune(db_path, **kwargs):
        calls.append(kwargs)
        return {"ok": kwargs["inactive_days"] > 1}

    monkeypatch.setattr("betdash.db.maintenance.prune_inactive_players", fake_prune)

    ok = _invoke(["prune-players", "--source", str(tmp_path / "t.sqlite")])
    assert ok.exit_code == 0, ok.output
    assert json.loads(ok.output)["ok"] is True

    bad = _invoke(["prune-players", "--inactive-days", "1", "--source", str(tmp_path / "t.sqlite")])
    assert bad.exit_code == 1


def test_repair_db_cmd_reports_all_sections(tmp_path, monkeypatch):
    _fake_settings(tmp_path, monkeypatch)
    seen: list[str] = []
    for name in (
        "normalize_timestamps",
        "cleanup_orphans",
        "prune_old_snapshots",
        "prune_prediction_artifacts",
    ):
        monkeypatch.setattr(
            f"betdash.db.maintenance.{name}",
            lambda db_path, _name=name, **kw: seen.append(_name) or {_name: True},
        )

    result = _invoke(["repair-db", "--source", str(tmp_path / "t.sqlite")])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["apply"] is False
    assert set(seen) == {
        "normalize_timestamps",
        "cleanup_orphans",
        "prune_old_snapshots",
        "prune_prediction_artifacts",
    }


def test_dedup_and_rebuild_exit_on_failure(tmp_path, monkeypatch):
    _fake_settings(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "betdash.db.canonical_dedup.dedup_canonical_events",
        lambda db_path, dry_run=True: {"ok": False, "error": "boom"},
    )
    monkeypatch.setattr(
        "betdash.db.maintenance.rebuild_db",
        lambda src, output, overwrite=False: {"ok": False, "error": "boom"},
    )

    dedup = _invoke(["dedup-events", "--source", str(tmp_path / "t.sqlite")])
    assert dedup.exit_code == 1

    rebuild = _invoke(
        ["rebuild-db", str(tmp_path / "out.sqlite"), "--source", str(tmp_path / "t.sqlite")]
    )
    assert rebuild.exit_code == 1


def test_db_audit_and_compact_and_prune_artifacts_cmds(tmp_path, monkeypatch):
    _fake_settings(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "betdash.db.maintenance.audit_db", lambda db: {"ok": True, "integrity_check": "ok"}
    )
    monkeypatch.setattr(
        "betdash.db.maintenance.compact_snapshots",
        lambda db_path, **kw: {"ok": False},
    )
    monkeypatch.setattr(
        "betdash.db.maintenance.prune_prediction_artifacts",
        lambda db_path, **kw: {"ok": True},
    )

    audit = _invoke(["db-audit", "--source", str(tmp_path / "t.sqlite")])
    assert audit.exit_code == 0, audit.output
    assert json.loads(audit.output)["integrity_check"] == "ok"

    compact = _invoke(["compact-snapshots", "--source", str(tmp_path / "t.sqlite")])
    assert compact.exit_code == 1

    prune = _invoke(["prune-artifacts", "--source", str(tmp_path / "t.sqlite")])
    assert prune.exit_code == 0, prune.output


def test_edge_status_db_error_fallback(tmp_path, monkeypatch):
    settings = SimpleNamespace(
        db_path=str(tmp_path / "no-such-dir" / "x.sqlite"),
        checkpoint_dir=str(tmp_path / "ckpt"),
    )
    monkeypatch.setattr(cli, "Settings", lambda *a, **kw: settings)

    result = _invoke(["edge-status"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert "error" in payload["odds_snapshots"]
    assert "error" in payload["settled_clv"]


def test_prune_artifacts_cmd_exits_1_when_not_ok(tmp_path, monkeypatch):
    _fake_settings(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "betdash.db.maintenance.prune_prediction_artifacts",
        lambda db_path, **kw: {"ok": False, "error": "boom"},
    )

    result = _invoke(["prune-artifacts", "--source", str(tmp_path / "t.sqlite")])

    assert result.exit_code == 1


def test_db_audit_cmd_exits_1_when_not_ok(tmp_path, monkeypatch):
    _fake_settings(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "betdash.db.maintenance.audit_db", lambda db: {"ok": False, "integrity_check": "FAIL"}
    )

    result = _invoke(["db-audit", "--source", str(tmp_path / "t.sqlite")])

    assert result.exit_code == 1


class _FakeFlashscoreClient:
    def __init__(self) -> None:
        self.live_calls = 0

    def live_matches(self, sport: str) -> dict:
        self.live_calls += 1
        return {
            "competitions": [
                {
                    "matches": [
                        {"id": "m1"},
                        {"id": "m1"},
                        {"id": ""},
                        {"id": "ghost"},
                    ]
                }
            ]
        }

    def matches(self, sport: str) -> dict:
        return {"competitions": []}

    def search(self, query: str) -> dict:
        return {"results": [{"id": "m1"}, {"nested": [{"id": "m2"}]}]}


def _patch_flashscore_import(monkeypatch, tmp_path, confidence: float):
    settings = _fake_settings(tmp_path, monkeypatch)
    # import-matches does a local `from betdash.config import Settings`.
    monkeypatch.setattr("betdash.config.Settings", lambda *a, **kw: settings)
    Repository(str(tmp_path / "t.sqlite"))
    client = _FakeFlashscoreClient()
    monkeypatch.setattr(cli, "_flashscore_client", lambda: client)
    entry = {
        "home": {"name": "Alpha"},
        "away": {"name": "Beta"},
        "status": "live",
        "start_time": "2026-12-24T15:00:00Z",
    }

    def fake_find_match(payload, match_id):
        return entry if match_id == "m1" else None

    def fake_normalize(raw, registry):
        return CanonicalEvent(
            event_uid=f"fs-{raw.source_event_id}",
            sport="tennis",
            league="ATP",
            participant_ids=("a", "b"),
            start_at=raw.start_at.isoformat() if raw.start_at else "2026-12-24T15:00:00+00:00",
            mapping_confidence=confidence,
        )

    monkeypatch.setattr(cli, "find_match", fake_find_match)
    monkeypatch.setattr("betdash.normalize.registry.normalize_event", fake_normalize)
    return client


def test_flashscore_import_requires_ids_live_or_search(tmp_path, monkeypatch):
    _patch_flashscore_import(monkeypatch, tmp_path, confidence=0.9)

    result = _invoke(["import-matches", "--dry-run"])

    assert result.exit_code == 2
    assert "pass --ids, --live or --search" in result.output


def test_flashscore_import_live_dry_run_dedup_and_skip(tmp_path, monkeypatch):
    _patch_flashscore_import(monkeypatch, tmp_path, confidence=0.9)

    result = _invoke(["import-matches", "--live", "--dry-run"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    # m1 imported once, duplicate m1 dedup-skipped, ghost not found skipped.
    assert payload == {"imported": 1, "skipped": 2, "ids_requested": 3, "dry_run": True}


def test_flashscore_import_low_confidence_skips(tmp_path, monkeypatch):
    _patch_flashscore_import(monkeypatch, tmp_path, confidence=0.1)

    result = _invoke(["import-matches", "--ids", "m1", "--dry-run"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["imported"] == 0
    assert payload["skipped"] == 1


def test_flashscore_import_search_and_non_dict_entry(tmp_path, monkeypatch):
    _patch_flashscore_import(monkeypatch, tmp_path, confidence=0.9)

    searched = _invoke(["import-matches", "--search", "Alpha", "--dry-run"])
    assert searched.exit_code == 0, searched.output
    payload = json.loads(searched.output)
    assert payload["ids_requested"] == 2

    monkeypatch.setattr(cli, "find_match", lambda payload, mid: "oops")
    bad = _invoke(["import-matches", "--ids", "m1", "--dry-run"])
    assert bad.exit_code == 2
    assert "expected dict" in bad.output


def test_flashscore_import_persists_when_not_dry_run(tmp_path, monkeypatch):
    _patch_flashscore_import(monkeypatch, tmp_path, confidence=0.9)

    result = _invoke(["import-matches", "--ids", "m1"])

    assert result.exit_code == 0, result.output
    repo = Repository(str(tmp_path / "t.sqlite"))
    with repo.connection(read_only=True) as conn:
        rows = conn.execute("SELECT event_uid FROM canonical_events").fetchall()
    assert [r[0] for r in rows] == ["fs-m1"]


def test_flatten_matches_and_parse_start_helpers():
    assert cli._flatten_matches({"id": "x", "home": {}}) == [{"id": "x", "home": {}}]
    nested = {"a": [{"id": "1"}], "b": {"c": [{"id": "2"}, {"no_id": 1}]}}
    assert {m["id"] for m in cli._flatten_matches(nested)} == {"1", "2"}
    assert cli._flatten_matches("nope") == []
    assert cli._flatten_matches(None) == []

    assert cli._parse_start(None) is None
    assert cli._parse_start("") is None
    assert cli._parse_start("garbage") is None
    parsed = cli._parse_start("2026-12-24T15:00:00Z")
    assert parsed is not None and parsed.hour == 15
    assert cli._registry() is not None


@pytest.mark.parametrize(
    "args,expected_exit",
    [
        (["edge-status"], 0),
    ],
)
def test_edge_status_smoke(args, expected_exit, tmp_path, monkeypatch):
    _fake_settings(tmp_path, monkeypatch)
    Repository(str(tmp_path / "t.sqlite"))
    result = _invoke(args)
    assert result.exit_code == expected_exit
