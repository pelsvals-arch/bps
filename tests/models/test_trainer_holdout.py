from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from betdash.config import Settings
from betdash.db.repository import Repository, Snapshot
from betdash.models.baseline import EloRating, GlickoRating
from betdash.models.trainer import FEATURES_VERSION, Trainer
from betdash.normalize.models import CanonicalEvent


def _trainer(tmp_path, **settings) -> Trainer:
    return Trainer(
        Repository(str(tmp_path / "holdout.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), **settings),
    )


def _row(
    uid: str,
    start: datetime,
    actual: int,
    *,
    model: float = 0.5,
    market: float = 0.5,
    coverage: int = 2,
    market_name: str = "match_winner",
) -> dict:
    return {
        "event_uid": uid,
        "event_start_at": start.isoformat(),
        "observed_at": (start - timedelta(hours=2)).isoformat(),
        "features": {"x": float(actual)},
        "actual": actual,
        "market_p1": market,
        "market_coverage": coverage,
        "offered_odds": 2.0,
        "model_prob": model,
        "market": market_name,
    }


def test_backend_selection_receives_only_pre_holdout_rows(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    now = datetime.now(timezone.utc)
    rows = [
        _row("old", now - timedelta(days=90), 0),
        _row("recent", now - timedelta(days=5), 1),
    ]
    seen: list[str] = []

    def fake_oof(rows, names, window=5, embargo=None, **kwargs):
        seen.extend(str(row["event_uid"]) for row in rows)
        return {}

    monkeypatch.setattr(trainer_module, "collect_backend_oof", fake_oof)
    trainer = _trainer(tmp_path)

    trainer._fit_model(rows)

    assert seen == ["old"]


def test_calibration_is_fitted_without_holdout_rows(tmp_path):
    now = datetime.now(timezone.utc)
    old_rows = [_row(f"old{i}", now - timedelta(days=90), 1) for i in range(20)]
    recent_rows = [_row(f"new{i}", now - timedelta(days=5), 0, model=0.9) for i in range(20)]
    oof_rows = [(0.5, row["actual"], row) for row in old_rows]
    oof_rows += [(0.9, row["actual"], row) for row in recent_rows]
    trainer = _trainer(tmp_path, calibration_min_samples=1)

    metrics = trainer._build_metrics(old_rows + recent_rows, [], {"folds": []}, oof_rows=oof_rows)

    entry = metrics["calibration_breakpoints"]["match_winner"]
    assert entry["n"] == 20
    # The holdout rows (0.9 predicted, always wrong) would drag the curve to
    # 0.5 if they leaked into the fit.
    assert all(block[2] >= 0.9 for block in entry["breakpoints"])
    assert metrics["calibration_market_groups"] == {"match_winner": 20}
    assert metrics["holdout"]["n"] == 20
    assert metrics["holdout_days"] == 60


def test_holdout_quality_is_reported_per_market(tmp_path):
    now = datetime.now(timezone.utc)
    rows = [
        _row(
            f"r{i}",
            now - timedelta(days=10) + timedelta(days=i),
            i % 2,
            market_name="match_winner" if i % 2 == 0 else "total_games",
        )
        for i in range(10)
    ]
    trainer = _trainer(tmp_path, calibration_min_samples=1)
    oof_rows = [(0.5, int(row["actual"]), row) for row in rows]

    metrics = trainer._build_metrics(rows, [], {"folds": []}, oof_rows=oof_rows)

    by_market = metrics["holdout_by_market"]
    assert set(by_market) == {"match_winner", "total_games"}
    assert by_market["match_winner"]["n"] == 1
    assert by_market["total_games"]["n"] == 1
    assert by_market["match_winner"]["log_loss"] is not None


def test_short_span_holdout_describes_its_actual_split(tmp_path):
    now = datetime.now(timezone.utc)
    rows = [
        _row(f"d{i}", now - timedelta(days=10) + timedelta(days=i), i % 2)
        for i in range(11)
    ]
    trainer = _trainer(tmp_path, calibration_min_samples=1)

    metrics = trainer._build_metrics(rows, [], {"folds": []}, oof_rows=[])

    assert metrics["holdout_split_mode"] == "fraction_20pct_time_ordered"
    assert metrics["holdout_span_days"] == pytest.approx(10.0, abs=0.05)
    assert metrics["holdout_days_effective"] == pytest.approx(2.0, abs=0.11)
    assert metrics["holdout_start_at"] == rows[8]["event_start_at"]


def test_checkpoint_migrates_legacy_calibration_breakpoints(tmp_path):
    checkpoint = tmp_path / "ckpt"
    checkpoint.mkdir()
    payload = {
        "features_version": FEATURES_VERSION,
        "calibration_breakpoints": [[0.0, 0.5, 0.4], [0.5, 1.0, 0.6]],
    }
    (checkpoint / "trainer_checkpoint.json").write_text(json.dumps(payload), encoding="utf-8")

    trainer = Trainer(
        Repository(str(tmp_path / "migrate.sqlite")),
        Settings(checkpoint_dir=str(checkpoint)),
    )

    assert trainer._state["calibration_breakpoints"] == {
        "match_winner": {"breakpoints": [(0.0, 0.5, 0.4), (0.5, 1.0, 0.6)], "n": None}
    }


def _future_repo(tmp_path, bookmakers: tuple[str, ...] = ("b1", "b2")) -> Repository:
    repo = Repository(str(tmp_path / "future.sqlite"))
    now = datetime.now(timezone.utc)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="f1",
            sport="tennis",
            league="ATP",
            participant_ids=("p1", "p2"),
            start_at=now + timedelta(hours=3),
            mapping_confidence=0.99,
        )
    )
    observed = now - timedelta(minutes=5)
    snaps: list[Snapshot] = []
    for bookmaker in bookmakers:
        snaps.extend(
            [
                Snapshot("f1", bookmaker, "match_winner", "p1", 2.0, observed, "s", "v"),
                Snapshot("f1", bookmaker, "match_winner", "p2", 2.0, observed, "s", "v"),
            ]
        )
    repo.save_snapshots(snaps)
    return repo


def _predict(repo: Repository, tmp_path, calibration):
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    trainer._score_distribution_rows = lambda *args, **kwargs: []  # type: ignore[method-assign]
    return trainer._generate_predictions(
        "run",
        None,
        {"tennis": EloRating()},
        {"tennis": GlickoRating()},
        calibration_breaks=calibration,
    )


def test_predictions_expose_calibration_group_and_samples(tmp_path):
    repo = _future_repo(tmp_path)

    preds = _predict(
        repo,
        tmp_path,
        {"match_winner": {"breakpoints": [[0.0, 1.0, 0.9]], "n": 150}},
    )

    winner = [p for p in preds if p["market"] == "match_winner" and p["outcome"] == "p1"]
    assert winner
    assert winner[0]["model_prob"] == pytest.approx(0.9)
    assert winner[0]["calibration_group"] == "match_winner"
    assert winner[0]["calibration_samples"] == 150


def test_single_source_market_prior_keeps_confidence(tmp_path):
    repo = _future_repo(tmp_path, bookmakers=("b1",))

    preds = _predict(
        repo,
        tmp_path,
        {"match_winner": {"breakpoints": [[0.0, 1.0, 0.9]], "n": 150}},
    )

    winner = [p for p in preds if p["market"] == "match_winner" and p["outcome"] == "p1"]
    assert winner
    # One independent source is enough for the market prior, so no shrink is applied.
    assert winner[0]["model_prob"] == pytest.approx(0.9)
