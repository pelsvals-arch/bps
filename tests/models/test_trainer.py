from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from betdash.config import Settings
from betdash.db.repository import Repository, Snapshot
from betdash.models.trainer import MAX_PROCESSED_ROWS, Trainer
from betdash.normalize.models import CanonicalEvent
from betdash.results.ingest import ResultRow

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
START = datetime(2026, 1, 10, 18, 0, tzinfo=timezone.utc)


def _add_future_event(
    repo: Repository,
    uid: str = "f1",
    *,
    p1: str = "p5",
    p2: str = "p6",
    start: datetime | None = None,
    observed_at: datetime | None = None,
    bookmakers: tuple[str, ...] = ("b1", "b2"),
    with_handicap: bool = False,
) -> datetime:
    now = datetime.now(timezone.utc)
    start = start or (now + timedelta(hours=5))
    observed_at = observed_at or (now - timedelta(minutes=5))
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid=uid,
            sport="tennis",
            league="ATP",
            participant_ids=(p1, p2),
            start_at=start,
            mapping_confidence=0.99,
        )
    )
    snapshots = []
    for index, bookmaker in enumerate(bookmakers):
        snapshots.extend(
            [
                Snapshot(
                    uid, bookmaker, "match_winner", "p1", 2.0 + index * 0.1, observed_at, "s", "v1"
                ),
                Snapshot(
                    uid, bookmaker, "match_winner", "p2", 2.0 - index * 0.1, observed_at, "s", "v1"
                ),
            ]
        )
        if with_handicap:
            # Adapters persist the p1-perspective line for both outcomes.
            snapshots.extend(
                [
                    Snapshot(
                        uid,
                        bookmaker,
                        "game_handicap",
                        "p1",
                        1.9,
                        observed_at,
                        "s",
                        "v1",
                        line=-2.5,
                    ),
                    Snapshot(
                        uid,
                        bookmaker,
                        "game_handicap",
                        "p2",
                        1.9,
                        observed_at,
                        "s",
                        "v1",
                        line=-2.5,
                    ),
                ]
            )
    repo.save_snapshots(snapshots)
    return start


def _seed_repo(tmp_path) -> Repository:
    repo = Repository(str(tmp_path / "b.sqlite"))
    event = CanonicalEvent(
        event_uid="e1",
        sport="tennis",
        league="ATP",
        participant_ids=("p1", "p2"),
        start_at=START,
        mapping_confidence=0.99,
    )
    repo.upsert_canonical_event(event)
    repo.save_snapshots(
        [
            Snapshot("e1", "b1", "match_winner", "p1", 2.0, NOW, "s1", "v1"),
            Snapshot("e1", "b1", "match_winner", "p2", 2.0, NOW, "s1", "v1"),
            Snapshot("e1", "b2", "match_winner", "p1", 1.9, NOW, "s2", "v1"),
            Snapshot("e1", "b2", "match_winner", "p2", 2.1, NOW, "s2", "v1"),
        ]
    )
    repo.save_result(
        "e1",
        ResultRow(
            participant_a="p1",
            participant_b="p2",
            date="2026-01-10",
            score="2-0",
            league="ATP",
        ),
    )
    return repo


def _add_result_event(repo, uid="e2", p1="p3", p2="p4", winner=None):
    start = START + timedelta(days=1)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid=uid,
            sport="tennis",
            league="ATP",
            participant_ids=(p1, p2),
            start_at=start,
            mapping_confidence=0.99,
        )
    )
    winner = winner or p1
    loser = p2 if winner == p1 else p1
    repo.save_result(
        uid,
        ResultRow(
            participant_a=winner,
            participant_b=loser,
            date="2026-01-11",
            score="2-0",
            league="ATP",
        ),
    )


def test_trainer_resumes_after_restart(tmp_path):
    repo = _seed_repo(tmp_path)
    t1 = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t1.step()
    t2 = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    assert t2.last_run_id == t1.last_run_id
    assert t2.step().features_version == t1.step().features_version


def test_trainer_writes_model_run(tmp_path):
    repo = _seed_repo(tmp_path)
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    run = t.step()
    with repo._connect() as conn:
        row = conn.execute(
            "SELECT run_id, features_version FROM model_runs WHERE run_id=?", (run.run_id,)
        ).fetchone()
    assert row is not None
    assert row["features_version"] == run.features_version


def test_trainer_start_stop(tmp_path):
    repo = _seed_repo(tmp_path)
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt"), poll_seconds=1))
    t.start()
    try:
        deadline = time.time() + 3
        while t.last_run_id is None and time.time() < deadline:
            time.sleep(0.05)
        assert t.last_run_id is not None
    finally:
        t.stop()
    # checkpoint should be valid JSON
    ckpt = (tmp_path / "ckpt" / "trainer_checkpoint.json").read_text(encoding="utf-8")
    data = json.loads(ckpt)
    assert data["last_run_id"] == t.last_run_id


def test_trainer_step_is_idempotent_no_new_data(tmp_path):
    repo = _seed_repo(tmp_path)
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    r1 = t.step()
    state1 = json.loads((tmp_path / "ckpt" / "trainer_checkpoint.json").read_text(encoding="utf-8"))
    elo1 = {s: dict(r.ratings) for s, r in t._elo.items()}
    g1 = {s: {k: (v.rating, v.rd) for k, v in r.ratings.items()} for s, r in t._glicko.items()}

    r2 = t.step()
    state2 = json.loads((tmp_path / "ckpt" / "trainer_checkpoint.json").read_text(encoding="utf-8"))
    elo2 = {s: dict(r.ratings) for s, r in t._elo.items()}
    g2 = {s: {k: (v.rating, v.rd) for k, v in r.ratings.items()} for s, r in t._glicko.items()}

    assert elo1 == elo2
    assert g1 == g2
    assert state1.get("processed_event_uids") == state2.get("processed_event_uids")
    # model runs may differ in run_id/created_at, but no drift in processed state
    with repo._connect() as conn:
        m1 = conn.execute(
            "SELECT metrics_json FROM model_runs WHERE run_id=?", (r1.run_id,)
        ).fetchone()
        m2 = conn.execute(
            "SELECT metrics_json FROM model_runs WHERE run_id=?", (r2.run_id,)
        ).fetchone()
    assert json.loads(m1["metrics_json"])["samples"] == json.loads(m2["metrics_json"])["samples"]


@pytest.mark.parametrize(
    ("cuda_available", "expected_device"),
    [(True, "cuda"), (False, "cpu")],
)
def test_trainer_fit_model_returns_tabpfn_v2_backend(
    tmp_path, monkeypatch, cuda_available, expected_device
):
    from types import SimpleNamespace

    import tabpfn
    import tabpfn.constants
    import torch

    class FakeTabPFNClassifier:
        @classmethod
        def create_default_for_version(cls, version, device=None, **kwargs):
            cls.version = version
            cls.device = device
            cls.kwargs = kwargs
            return cls()

        def fit(self, X, y):
            return self

    version = SimpleNamespace(V2=object())
    monkeypatch.setattr(tabpfn, "TabPFNClassifier", FakeTabPFNClassifier)
    monkeypatch.setattr(tabpfn.constants, "ModelVersion", version)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: cuda_available)

    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(
            checkpoint_dir=str(tmp_path / "ckpt"),
            enable_tabpfn_v2=True,
            tabpfn_v2_model_path="/tmp/model.ckpt",
        ),
    )
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6, "elo_p2": 0.4}},
        {"actual": 1, "features": {"elo_p1": 0.4, "elo_p2": 0.6}},
    ]

    model = trainer._fit_model(rows)

    assert model is not None
    assert model["type"] == "tabpfn_v2"
    assert model["model"] is not None
    assert model["features"] == ["elo_p1", "elo_p2"]
    assert FakeTabPFNClassifier.version is version.V2
    assert FakeTabPFNClassifier.device == expected_device
    assert FakeTabPFNClassifier.kwargs["model_path"] == "/tmp/model.ckpt"


def test_trainer_fit_model_falls_back_to_logreg_when_tabpfn_fails(tmp_path, monkeypatch, caplog):
    import tabpfn

    class FailingTabPFNClassifier:
        @classmethod
        def create_default_for_version(cls, *args, **kwargs):
            return cls()

        def fit(self, X, y):
            raise RuntimeError("tabpfn unavailable")

    monkeypatch.setattr(tabpfn, "TabPFNClassifier", FailingTabPFNClassifier)

    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(
            checkpoint_dir=str(tmp_path / "ckpt"),
            enable_tabpfn_v2=True,
        ),
    )
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6, "elo_p2": 0.4}},
        {"actual": 1, "features": {"elo_p1": 0.4, "elo_p2": 0.6}},
    ]

    model = trainer._fit_model(rows)

    assert model is not None
    assert model["type"] == "logreg"
    assert "falling back to available backend" in caplog.text


def test_trainer_fit_model_ignores_tabpfn_when_disabled(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    class UnexpectedTabPFNClassifier:
        @classmethod
        def create_default_for_version(cls, *args, **kwargs):
            raise AssertionError("tabpfn must not be used when disabled")

    monkeypatch.setitem(
        sys.modules,
        "tabpfn",
        SimpleNamespace(TabPFNClassifier=UnexpectedTabPFNClassifier),
    )

    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt")),
    )
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6, "elo_p2": 0.4}},
        {"actual": 1, "features": {"elo_p1": 0.4, "elo_p2": 0.6}},
    ]

    model = trainer._fit_model(rows)

    assert model is not None
    assert model["type"] == "logreg"


def test_fit_model_skips_comparison_and_uses_preferred_backend(tmp_path, monkeypatch):
    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="auto"),
    )
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6}},
        {"actual": 1, "features": {"elo_p1": 0.4}},
    ]
    calls: list[str] = []

    def fail_comparison(*args, **kwargs):
        raise AssertionError("collect_backend_oof must not run")

    def fake_fit(name, X, y, **kwargs):
        calls.append(name)
        return "fake-model"

    monkeypatch.setattr("betdash.models.trainer.collect_backend_oof", fail_comparison)
    monkeypatch.setattr("betdash.models.trainer.fit_backend", fake_fit)

    model = trainer._fit_model(rows, skip_comparison=True, preferred_backend="hist_gb")

    assert model == {
        "type": "hist_gb",
        "model": "fake-model",
        "features": ["elo_p1"],
    }
    assert calls == ["hist_gb"]
    assert trainer._state["model_backend"] == "hist_gb"


def test_fit_model_falls_back_to_logreg_when_preferred_backend_fails(tmp_path, monkeypatch):
    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="auto"),
    )
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6}},
        {"actual": 1, "features": {"elo_p1": 0.4}},
    ]

    def fake_fit(name, X, y, **kwargs):
        if name == "hist_gb":
            raise RuntimeError("backend unavailable")
        return "fake-logreg"

    monkeypatch.setattr("betdash.models.trainer.fit_backend", fake_fit)

    model = trainer._fit_model(rows, skip_comparison=True, preferred_backend="hist_gb")

    assert model is not None
    assert model["type"] == "logreg"
    assert trainer._state["model_backend"] == "logreg"


def test_fit_model_returns_none_for_empty_rows(tmp_path):
    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="auto"),
    )

    assert trainer._fit_model([]) is None


def test_step_reuses_model_when_no_new_rows(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    trainer.step()
    assert trainer._model is not None

    monkeypatch.setattr(
        trainer,
        "_fit_model",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("_fit_model must not run when a model exists and no rows arrived")
        ),
    )

    trainer.step()


def test_step_fits_when_model_is_not_loaded_after_restart(tmp_path):
    repo = _seed_repo(tmp_path)
    first = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    first.step()

    restarted = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    assert restarted._model is None

    restarted.step()

    assert restarted._model is not None


def test_should_compare_backends_cadence(tmp_path):
    trainer = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    assert trainer._should_compare_backends(0, None) is True
    assert trainer._should_compare_backends(1, "logreg") is False
    assert trainer._should_compare_backends(10, "logreg") is True


def test_step_skips_comparison_between_intervals(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    trainer = Trainer(
        repo,
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="logreg"),
    )
    _add_result_event(repo, uid="e2", p1="p3", p2="p4", winner="p4")
    trainer.step()
    _add_result_event(repo, uid="e3", p1="p5", p2="p6")

    seen: dict[str, object] = {}
    original = trainer._fit_model

    def spy(rows, **kwargs):
        seen.update(kwargs)
        return original(rows, **kwargs)

    monkeypatch.setattr(trainer, "_fit_model", spy)
    trainer.step()

    assert seen["skip_comparison"] is True
    assert seen["preferred_backend"] == "logreg"


def test_step_auto_reuses_backend_selected_by_comparison(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    repo = _seed_repo(tmp_path)
    _add_result_event(repo, uid="e2", p1="p3", p2="p4", winner="p4")

    def fake_oof(rows, names, window=5, embargo=None):
        good = [(0.9, 1, {}), (0.1, 0, {})] * 15
        weak = [(0.5, 1, {}), (0.5, 0, {})] * 15
        return {"hist_gb": good, "logreg": weak}

    monkeypatch.setattr(trainer_module, "collect_backend_oof", fake_oof)
    monkeypatch.setattr(
        trainer_module,
        "compare_backends_by_simulation",
        lambda *args, **kwargs: {},
    )
    trainer = Trainer(
        repo,
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="auto"),
    )

    trainer.step()

    checkpoint = json.loads((tmp_path / "ckpt" / "trainer_checkpoint.json").read_text())
    assert checkpoint["model_backend"] == "hist_gb"

    _add_result_event(repo, uid="e3", p1="p5", p2="p6")
    calls: list[dict[str, object]] = []
    original = trainer._fit_model

    def spy(rows, **kwargs):
        calls.append(kwargs)
        return original(rows, **kwargs)

    monkeypatch.setattr(trainer, "_fit_model", spy)
    trainer.step()

    assert any(
        call.get("preferred_backend") == "hist_gb" and call.get("skip_comparison") is True
        for call in calls
    )
    checkpoint = json.loads((tmp_path / "ckpt" / "trainer_checkpoint.json").read_text())
    assert checkpoint["model_backend"] == "hist_gb"


def test_build_metrics_does_not_overwrite_selected_backend(tmp_path):
    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="auto"),
    )
    trainer._state["model_backend"] = "hist_gb"
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6, "elo_p2": 0.4}},
        {"actual": 1, "features": {"elo_p1": 0.4, "elo_p2": 0.6}},
    ]

    trainer._build_metrics(rows, rows, {}, oof_rows=[])

    assert trainer._state["model_backend"] == "hist_gb"


def test_build_metrics_records_tabpfn_v2_backend_metadata(tmp_path, monkeypatch):
    import tabpfn

    class FakeTabPFNModel:
        def fit(self, X, y):
            return self

        def predict_proba(self, X):
            return [[0.3, 0.7]]

    class FakeTabPFNClassifier:
        @classmethod
        def create_default_for_version(cls, *args, **kwargs):
            return FakeTabPFNModel()

    monkeypatch.setattr(tabpfn, "TabPFNClassifier", FakeTabPFNClassifier)

    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), enable_tabpfn_v2=True),
    )
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6, "elo_p2": 0.4}},
        {"actual": 1, "features": {"elo_p1": 0.4, "elo_p2": 0.6}},
    ]

    metrics = trainer._build_metrics(rows, rows, {}, oof_rows=[])

    assert metrics["tabpfn_v2_enabled"] is True
    assert metrics["model_type"] == "tabpfn_v2"


def test_trainer_predict_with_model_returns_tabpfn_v2_probability(tmp_path):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    class FakeTabPFNModel:
        def predict_proba(self, X):
            return [[0.2, 0.8]]

    model = {"type": "tabpfn_v2", "model": FakeTabPFNModel(), "features": ["a", "b"]}
    assert t._predict_with_model(model, {"a": 1.0, "b": 0.0}) == 0.8


def test_trainer_walk_forward_metrics_recorded(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    # two chronological events -> one walk-forward fold (train on first, test on second)
    for i, uid in enumerate(["e1", "e2"], start=1):
        start = datetime(2026, 1, 10 + i, 18, 0, tzinfo=timezone.utc)
        obs = datetime(2026, 1, 10 + i, 12, 0, tzinfo=timezone.utc)
        event = CanonicalEvent(uid, "tennis", "ATP", ("p1", "p2"), start, 0.99)
        repo.upsert_canonical_event(event)
        repo.save_snapshots(
            [
                Snapshot(uid, "b1", "match_winner", "p1", 2.0, obs, "s1", "v1"),
                Snapshot(uid, "b1", "match_winner", "p2", 2.0, obs, "s1", "v1"),
                Snapshot(uid, "b2", "match_winner", "p1", 1.9, obs, "s2", "v1"),
                Snapshot(uid, "b2", "match_winner", "p2", 2.1, obs, "s2", "v1"),
            ]
        )
        repo.save_result(
            uid,
            ResultRow(
                participant_a="p1",
                participant_b="p2",
                date=f"2026-01-{10 + i}",
                score="2-0",
                league="ATP",
            ),
        )

    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    run = t.step()
    with repo._connect() as conn:
        row = conn.execute(
            "SELECT metrics_json FROM model_runs WHERE run_id=?", (run.run_id,)
        ).fetchone()
    metrics = json.loads(row["metrics_json"])
    wf = metrics["walk_forward"]
    assert wf["predictions"] == 1
    assert len(wf["folds"]) == 1
    assert wf["folds"][0]["train_size"] == 1
    assert wf["folds"][0]["test_event_uids"] == ["e2"]


def test_trainer_step_rolls_back_on_failure(tmp_path):
    repo = _seed_repo(tmp_path)
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    # baseline clean run for expected ratings
    clean = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "clean")))
    clean.step()
    expected_elo = {s: dict(r.ratings) for s, r in clean._elo.items()}
    expected_glicko = {
        s: {k: (v.rating, v.rd) for k, v in r.ratings.items()} for s, r in clean._glicko.items()
    }

    original_write = t._write_model_run

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    t._write_model_run = boom  # type: ignore[assignment]
    try:
        t.step()
    except RuntimeError:
        pass
    finally:
        t._write_model_run = original_write  # type: ignore[assignment]

    # failure before commit must not leave mutated in-memory ratings/state
    assert {s: dict(r.ratings) for s, r in t._elo.items()} == {}
    assert {
        s: {k: (v.rating, v.rd) for k, v in r.ratings.items()} for s, r in t._glicko.items()
    } == {}
    assert t._state.get("processed_event_uids") == []

    # next step should apply exactly once
    t.step()
    assert {s: dict(r.ratings) for s, r in t._elo.items()} == expected_elo
    assert {
        s: {k: (v.rating, v.rd) for k, v in r.ratings.items()} for s, r in t._glicko.items()
    } == expected_glicko
    assert t._state.get("processed_event_uids") == ["e1"]


def test_trainer_restart_step_no_new_data_no_drift(tmp_path):
    repo = _seed_repo(tmp_path)
    t1 = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t1.step()
    elo1 = {s: dict(r.ratings) for s, r in t1._elo.items()}
    g1 = {s: {k: (v.rating, v.rd) for k, v in r.ratings.items()} for s, r in t1._glicko.items()}

    t2 = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t2.step()
    elo2 = {s: dict(r.ratings) for s, r in t2._elo.items()}
    g2 = {s: {k: (v.rating, v.rd) for k, v in r.ratings.items()} for s, r in t2._glicko.items()}

    assert elo1 == elo2
    assert g1 == g2
    assert t2._state.get("processed_event_uids") == ["e1"]


def test_tennis_total_and_spread_markets_keep_working(tmp_path):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    total = t._market_probs(
        "total_points", 2.5, {"over": (0.55, None), "under": (0.45, None)}, 0.55, None
    )
    assert set(total) == {"over", "under"}
    spread = t._market_probs("spread", 1.5, {"p1": (0.55, None), "p2": (0.45, None)}, 0.6, None)
    assert set(spread) == {"p1", "p2"}


def test_map_markets_are_ignored(tmp_path):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    assert t._market_probs("map_winner", None, {}, 0.5, None) == {}
    assert t._market_probs("total_maps", None, {}, 0.5, None) == {}
    assert t._market_probs("map_handicap", None, {}, 0.5, None) == {}


def test_walk_forward_oof_returns_only_test_fold_rows(tmp_path):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    rows = [{"event_uid": str(i), "actual": i % 2, "features": {"f": i % 2}} for i in range(10)]
    oof = t._walk_forward_oof(rows, window=2)
    assert len(oof) == 9
    assert all(0.0 <= p <= 1.0 for p, _ in oof)


def test_walk_forward_oof_works_with_tabpfn_v2_backend(tmp_path, monkeypatch):
    t = Trainer(
        _seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt"), enable_tabpfn_v2=True)
    )

    class FakeTabPFNModel:
        def fit(self, X, y):
            return self

        def predict_proba(self, X):
            return [[0.3, 0.7]]

    class FakeTabPFNClassifier:
        @classmethod
        def create_default_for_version(cls, *args, **kwargs):
            return FakeTabPFNModel()

    import tabpfn

    monkeypatch.setattr(tabpfn, "TabPFNClassifier", FakeTabPFNClassifier)
    rows = [
        {"event_uid": str(i), "actual": i % 2, "features": {"f": float(i % 2)}} for i in range(10)
    ]
    oof = t._walk_forward_oof(rows, window=2)
    assert len(oof) == 9
    assert all(0.0 <= p <= 1.0 for p, _ in oof)


def test_noop_refresh_keeps_prediction_ids_when_snapshots_change(tmp_path):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t.step()
    run_id = t.last_run_id
    assert run_id is not None
    first = {
        (r["event_uid"], r["market"], r["outcome"]): r["prediction_id"]
        for r in repo.predictions_for_run(run_id)
    }
    assert first

    # A new snapshot triggers a refresh of f1, but its prediction ids must not move.
    _add_future_event(repo, "f1", observed_at=datetime.now(timezone.utc))
    t.step()

    second = {
        (r["event_uid"], r["market"], r["outcome"]): r["prediction_id"]
        for r in repo.predictions_for_run(run_id)
    }
    assert second == first


def test_noop_refresh_clears_predictions_for_started_events(tmp_path):
    repo = _seed_repo(tmp_path)
    now = datetime.now(timezone.utc)
    _add_future_event(repo, "f1", start=now + timedelta(hours=5))
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t.step()
    run_id = t.last_run_id
    assert run_id is not None
    assert repo.predictions_for_run(run_id)

    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="f1",
            sport="tennis",
            league="ATP",
            participant_ids=("p5", "p6"),
            start_at=now - timedelta(hours=1),
            mapping_confidence=0.99,
        )
    )
    t.step()

    assert repo.predictions_for_run(run_id) == []


def test_handicap_p2_keeps_p1_perspective_line(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_future_event(repo, "f1", with_handicap=True)
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    preds = t._generate_predictions("run-1", None, {}, {})

    handicap = [p for p in preds if p["market"] == "game_handicap"]
    assert {p["outcome"] for p in handicap} == {"p1", "p2"}
    assert {p["line"] for p in handicap} == {-2.5}
    assert all(p["odds_decimal"] == 1.9 for p in handicap)


def test_snapshot_freshness_uses_wall_clock_not_time_to_start(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(timezone.utc)
    _add_future_event(
        repo,
        "f1",
        start=now + timedelta(hours=7),
        observed_at=now - timedelta(minutes=5),
        with_handicap=True,
    )
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    preds = t._generate_predictions("run-1", None, {}, {})

    handicap = [p for p in preds if p["market"] == "game_handicap"]
    assert handicap
    assert all(p["odds_decimal"] == 1.9 for p in handicap)
    winner = [p for p in preds if p["market"] == "match_winner"]
    assert winner
    assert all(p["odds_decimal"] is not None for p in winner)


def test_stop_shuts_scheduler_down_without_waiting(tmp_path):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    waits: list[bool] = []

    class FakeScheduler:
        def shutdown(self, wait: bool = True) -> None:
            waits.append(wait)

    t._scheduler = FakeScheduler()  # type: ignore[assignment]
    t.stop()

    assert waits == [False]
    assert t._scheduler is None
    assert t._stop_event.is_set()


def test_step_exits_between_phases_when_stopped(tmp_path, monkeypatch):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    def stop_during_oof(rows, window=None):
        t.stop()
        return []

    monkeypatch.setattr(t, "_walk_forward_oof_rows", stop_during_oof)
    monkeypatch.setattr(
        t,
        "_fit_model",
        lambda *args, **kwargs: pytest.fail("must not fit after stop"),
    )

    run = t.step()

    assert run.run_id


def test_collect_new_rows_stops_before_inspecting_backlog(tmp_path, monkeypatch):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    class ExplodingEvent:
        def __getattr__(self, name: str) -> object:
            raise AssertionError(f"must not inspect events after stop ({name})")

    monkeypatch.setattr(t.repo, "events_for_resolution", lambda: [ExplodingEvent()])
    t._stop_event.set()

    assert t._collect_new_rows({}, {}, set()) == []


def test_checkpoint_compacts_processed_rows(tmp_path):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t._state["processed_rows"] = [
        {
            "event_uid": f"e{i}",
            "event_start_at": (base + timedelta(days=i)).isoformat(),
            "features": {"x": i},
            "actual": i % 2,
        }
        for i in range(MAX_PROCESSED_ROWS + 5)
    ]

    t._atomic_write_checkpoint()

    data = json.loads((tmp_path / "ckpt" / "trainer_checkpoint.json").read_text())
    assert len(data["processed_rows"]) == MAX_PROCESSED_ROWS
    assert data["processed_rows"][-1]["event_uid"] == f"e{MAX_PROCESSED_ROWS + 4}"


def test_checkpoint_skips_unchanged_rewrite(tmp_path, monkeypatch):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t._atomic_write_checkpoint()
    calls: list[object] = []
    monkeypatch.setattr(
        "betdash.models.trainer.os.replace", lambda *args, **kwargs: calls.append(args)
    )

    t._atomic_write_checkpoint()

    assert calls == []


def test_metrics_model_version_uses_current_run_id(tmp_path):
    repo = _seed_repo(tmp_path)
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    run = t.step()

    with repo._connect() as conn:
        row = conn.execute(
            "SELECT metrics_json FROM model_runs WHERE run_id=?", (run.run_id,)
        ).fetchone()
    metrics = json.loads(row["metrics_json"])
    assert metrics["model_version"].endswith(run.run_id[:8])


def test_walk_forward_oof_reuses_cached_prefix(tmp_path, monkeypatch):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [
        {
            "event_uid": f"e{i}",
            "event_start_at": (base + timedelta(days=i)).isoformat(),
            "actual": i % 2,
            "features": {"f": float(i % 2)},
        }
        for i in range(60)
    ]
    first = t._walk_forward_oof_rows(rows, window=5)

    fits: list[int] = []
    original = t._fit_fold_model

    def counting_fit(train_rows):
        fits.append(len(train_rows))
        return original(train_rows)

    monkeypatch.setattr(t, "_fit_fold_model", counting_fit)
    rows.extend(
        {
            "event_uid": f"e{i}",
            "event_start_at": (base + timedelta(days=i)).isoformat(),
            "actual": i % 2,
            "features": {"f": float(i % 2)},
        }
        for i in range(60, 70)
    )
    second = t._walk_forward_oof_rows(rows, window=5)

    assert [p for p, _, _ in second[: len(first)]] == [p for p, _, _ in first]
    # Only the partially cached tail window and the two new windows need fits.
    assert len(fits) == 3
    fresh = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "fresh")))
    assert [p for p, _, _ in second] == [
        p for p, _, _ in fresh._walk_forward_oof_rows(rows, window=5)
    ]


def test_step_processes_new_rows_in_bounded_batches(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    monkeypatch.setattr(trainer_module, "MAX_NEW_ROWS_PER_STEP", 2)
    repo = Repository(str(tmp_path / "b.sqlite"))
    for i in range(5):
        _add_result_event(repo, uid=f"e{i}", p1=f"p{i}a", p2=f"p{i}b")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    t.step()
    assert len(t._state["processed_event_uids"]) == 2
    assert t._state["backlog"] is True
    t.step()
    assert len(t._state["processed_event_uids"]) == 4
    assert t._state["backlog"] is True
    t.step()
    assert len(t._state["processed_event_uids"]) == 5
    assert t._state["backlog"] is False


def test_fit_model_passes_trainer_embargo_to_backend_oof(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="auto"),
    )
    trainer.embargo = timedelta(hours=4)
    seen: dict[str, object] = {}

    def fake_oof(rows, names, window=5, embargo=None):
        seen["embargo"] = embargo
        return {}

    monkeypatch.setattr(trainer_module, "collect_backend_oof", fake_oof)
    monkeypatch.setattr(
        trainer_module, "compare_backends_by_simulation", lambda *args, **kwargs: {}
    )
    rows = [
        {"actual": 0, "features": {"f": 1.0}},
        {"actual": 1, "features": {"f": 0.0}},
    ]

    trainer._fit_model(rows)

    assert seen["embargo"] == timedelta(hours=4)


def test_processed_rows_store_none_for_missing_market_prior(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.upsert_canonical_event(CanonicalEvent("e1", "tennis", "ATP", ("p1", "p2"), START, 0.99))
    repo.save_snapshots(
        [
            Snapshot("e1", "b1", "match_winner", "p1", 2.0, NOW, "s1", "v1"),
            Snapshot("e1", "b1", "match_winner", "p2", 2.0, NOW, "s1", "v1"),
        ]
    )
    repo.save_result(
        "e1",
        ResultRow(
            participant_a="p1",
            participant_b="p2",
            date="2026-01-10",
            score="2-0",
            league="ATP",
        ),
    )
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    t.step()

    row = next(r for r in t._state["processed_rows"] if r["event_uid"] == "e1")
    assert row["market_coverage"] == 1
    assert row["market_p1"] is None


def test_restart_without_training_rows_skips_prediction_rewrite(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_future_event(repo, "f1")
    first = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    first.step()
    run_id = first.last_run_id
    ids = [r["prediction_id"] for r in repo.predictions_for_run(run_id)]

    restarted = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(
        restarted,
        "_generate_predictions",
        lambda *args, **kwargs: pytest.fail("nothing changed; predictions must not be rebuilt"),
    )
    restarted.step()

    assert restarted.last_run_id == run_id
    assert [r["prediction_id"] for r in repo.predictions_for_run(run_id)] == ids
