from __future__ import annotations

import json
import sys
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

from betdash.config import Settings
from betdash.db.repository import Repository, Snapshot
from betdash.models import trainer as trainer_module
from betdash.models.trainer import (
    FEATURES_VERSION,
    MAX_PROCESSED_ROWS,
    MAX_SCORE_CACHE_ENTRIES,
    Trainer,
)
from betdash.normalize.models import CanonicalEvent
from betdash.results.ingest import ResultRow

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
START = datetime(2026, 1, 10, 18, 0, tzinfo=timezone.utc)


def _install_fake_tabpfn(
    monkeypatch: pytest.MonkeyPatch,
    classifier_cls: type,
    *,
    cuda_available: bool = False,
    model_version: object | None = None,
) -> None:
    """Provide fake optional tabpfn/torch modules so tests need no extra install."""
    tabpfn = types.ModuleType("tabpfn")
    tabpfn.__path__ = []  # type: ignore[attr-defined]
    tabpfn.TabPFNClassifier = classifier_cls
    constants = types.ModuleType("tabpfn.constants")
    constants.ModelVersion = model_version or types.SimpleNamespace(
        V3_5_FAST=object(),
        V3_5=object(),
    )
    tabpfn.constants = constants
    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: cuda_available)
    monkeypatch.setitem(sys.modules, "tabpfn", tabpfn)
    monkeypatch.setitem(sys.modules, "tabpfn.constants", constants)
    monkeypatch.setitem(sys.modules, "torch", torch)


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
def test_trainer_fit_model_returns_tabpfn_backend(
    tmp_path, monkeypatch, cuda_available, expected_device
):
    from types import SimpleNamespace

    class FakeTabPFNClassifier:
        @classmethod
        def create_default_for_version(cls, version, device=None, **kwargs):
            cls.version = version
            cls.device = device
            cls.kwargs = kwargs
            return cls()

        def fit(self, X, y):
            return self

    version = SimpleNamespace(V3_5_FAST=object())
    _install_fake_tabpfn(
        monkeypatch,
        FakeTabPFNClassifier,
        cuda_available=cuda_available,
        model_version=version,
    )

    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(
            checkpoint_dir=str(tmp_path / "ckpt"),
            model_backend="tabpfn",
            enable_tabpfn=True,
            tabpfn_model_path="/tmp/model.ckpt",
        ),
    )
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6, "elo_p2": 0.4}},
        {"actual": 1, "features": {"elo_p1": 0.4, "elo_p2": 0.6}},
    ]

    model = trainer._fit_model(rows)

    assert model is not None
    assert model["type"] == "tabpfn"
    assert model["model"] is not None
    assert model["features"] == ["elo_p1", "elo_p2"]
    assert FakeTabPFNClassifier.version is version.V3_5_FAST
    assert FakeTabPFNClassifier.device == expected_device
    assert FakeTabPFNClassifier.kwargs["model_path"] == "/tmp/model.ckpt"


def test_trainer_fit_model_falls_back_to_logreg_when_tabpfn_fails(tmp_path, monkeypatch, caplog):
    class FailingTabPFNClassifier:
        @classmethod
        def create_default_for_version(cls, *args, **kwargs):
            return cls()

        def fit(self, X, y):
            raise RuntimeError("tabpfn unavailable")

    _install_fake_tabpfn(monkeypatch, FailingTabPFNClassifier)

    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(
            checkpoint_dir=str(tmp_path / "ckpt"),
            model_backend="tabpfn",
            enable_tabpfn=True,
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


def test_restart_loads_persisted_model(tmp_path):
    repo = _seed_repo(tmp_path)
    first = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    first.step()

    restarted = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    assert restarted._model is not None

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

    def fake_oof(rows, names, window=5, embargo=None, **kwargs):
        good = [(0.9, 1, {}), (0.1, 0, {})] * 100
        weak = [(0.5, 1, {}), (0.5, 0, {})] * 100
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


def test_build_metrics_records_tabpfn_backend_metadata(tmp_path, monkeypatch):
    class FakeTabPFNModel:
        def fit(self, X, y):
            return self

        def predict_proba(self, X):
            return [[0.3, 0.7]]

    class FakeTabPFNClassifier:
        @classmethod
        def create_default_for_version(cls, *args, **kwargs):
            return FakeTabPFNModel()

    _install_fake_tabpfn(monkeypatch, FakeTabPFNClassifier)

    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(
            checkpoint_dir=str(tmp_path / "ckpt"),
            model_backend="tabpfn",
            enable_tabpfn=True,
        ),
    )
    rows = [
        {"actual": 0, "features": {"elo_p1": 0.6, "elo_p2": 0.4}},
        {"actual": 1, "features": {"elo_p1": 0.4, "elo_p2": 0.6}},
    ]

    metrics = trainer._build_metrics(rows, rows, {}, oof_rows=[])

    assert metrics["tabpfn_enabled"] is True
    assert metrics["model_type"] == "tabpfn"


def test_trainer_predict_with_model_returns_catboost_probability(tmp_path):
    trainer = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    class FakeCatBoostModel:
        def predict_proba(self, X):
            return [[0.35, 0.65]]

    model = {"type": "catboost", "model": FakeCatBoostModel(), "features": ["a", "b"]}

    assert trainer._predict_with_model(model, {"a": 1.0, "b": 0.0}) == 0.65


def test_trainer_predict_with_model_returns_tabpfn_probability(tmp_path):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    class FakeTabPFNModel:
        def predict_proba(self, X):
            return [[0.2, 0.8]]

    model = {"type": "tabpfn", "model": FakeTabPFNModel(), "features": ["a", "b"]}
    assert t._predict_with_model(model, {"a": 1.0, "b": 0.0}) == 0.8


def test_trainer_walk_forward_metrics_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(trainer_module, "MIN_OOF_TRAIN_ROWS", 0)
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


def test_walk_forward_oof_returns_only_test_fold_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(trainer_module, "MIN_OOF_TRAIN_ROWS", 0)
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    rows = [{"event_uid": str(i), "actual": i % 2, "features": {"f": i % 2}} for i in range(10)]
    oof = t._walk_forward_oof(rows, window=2)
    assert len(oof) == 9
    assert all(0.0 <= p <= 1.0 for p, _ in oof)


def test_walk_forward_oof_works_with_tabpfn_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(trainer_module, "MIN_OOF_TRAIN_ROWS", 0)
    t = Trainer(
        _seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt"), enable_tabpfn=True)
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

    _install_fake_tabpfn(monkeypatch, FakeTabPFNClassifier)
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


def test_noop_refresh_keeps_predictions_for_started_events(tmp_path):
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

    assert {row["event_uid"] for row in repo.predictions_for_run(run_id)} == {"f1"}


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


def test_walk_forward_oof_waits_for_warmup_rows(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    monkeypatch.setattr(trainer_module, "MIN_OOF_TRAIN_ROWS", 20)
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

    oof = t._walk_forward_oof_rows(rows, window=5)

    assert len(oof) == 39
    assert oof[0][2]["event_uid"] == "e21"


def test_walk_forward_oof_reuses_cached_prefix(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    monkeypatch.setattr(trainer_module, "MIN_OOF_TRAIN_ROWS", 0)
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

    def fake_oof(rows, names, window=5, embargo=None, **kwargs):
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


def test_processed_rows_store_market_prior_from_a_single_source(tmp_path):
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
    assert row["market_p1"] == pytest.approx(0.5)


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


def test_to_dt_rejects_unparseable_values_and_assumes_utc_for_naive():
    from betdash.models.trainer import _to_dt

    assert _to_dt("not-a-date") is None
    assert _to_dt(datetime(2026, 1, 2, 3, 4)) == datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)


def test_calibration_exposure_treats_non_numeric_sample_count_as_zero():
    from betdash.models.trainer import _calibration_exposure

    group, samples = _calibration_exposure({"total_games": {"n": "many"}}, "total_games")

    assert group == "total_games"
    assert samples == 0


def test_norm_pid_strips_known_prefixes():
    assert Trainer._norm_pid("name:Alice Smith") == Trainer._norm_pid("Alice Smith")
    assert Trainer._norm_pid("unresolved:Bob Jones") == Trainer._norm_pid("Bob Jones")


def test_actual_for_event_rejects_unusable_inputs():
    from types import SimpleNamespace

    two_players = SimpleNamespace(participant_ids=("p1", "p2"))

    assert Trainer._actual_for_event(SimpleNamespace(participant_ids=("p1",)), {}) is None
    assert (
        Trainer._actual_for_event(two_players, {"participant_a": "p1", "participant_b": "p2"})
        is None
    )
    assert (
        Trainer._actual_for_event(
            two_players,
            {"participant_a": "", "participant_b": "p2", "score": "6-4 6-4"},
        )
        is None
    )
    assert (
        Trainer._actual_for_event(
            two_players,
            {"participant_a": "q1", "participant_b": "q2", "score": "6-4 6-4"},
        )
        is None
    )


def test_event_decision_time_skips_live_and_unusable_snapshots(tmp_path):
    repo = Repository(str(tmp_path / "decision.sqlite"))
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    start = datetime(2026, 1, 10, 18, tzinfo=timezone.utc)
    rows = [
        ("not-a-date", 0),
        ((start + timedelta(hours=1)).isoformat(), 0),
        ((start - timedelta(hours=1)).isoformat(), 1),
    ]
    with repo.connection() as conn:
        for observed_at, is_live in rows:
            conn.execute(
                """
                INSERT INTO odds_snapshots(
                    event_uid, bookmaker, market, outcome, odds_decimal,
                    observed_at, adapter_version, is_live
                ) VALUES ('e1', 'b', 'match_winner', 'p1', 2.0, ?, 'v1', ?)
                """,
                (observed_at, is_live),
            )
        conn.commit()

    assert trainer._event_decision_time("e1", start) is None

    with repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO odds_snapshots(
                event_uid, bookmaker, market, outcome, odds_decimal,
                observed_at, adapter_version, is_live
            ) VALUES ('e1', 'b', 'match_winner', 'p1', 2.0, ?, 'v1', 0)
            """,
            ((start - timedelta(hours=2)).isoformat(),),
        )
        conn.commit()
    assert trainer._event_decision_time("e1", start) == start - timedelta(hours=2)


def test_collect_new_rows_batches_event_decision_time_without_changing_output(tmp_path):
    repo = _seed_repo(tmp_path)
    _add_result_event(repo, "e2", "p3", "p4")
    settings = Settings(checkpoint_dir=str(tmp_path / "ckpt"))
    expected_trainer = Trainer(repo, settings)
    expected = expected_trainer._collect_new_rows({}, {}, set())

    actual_trainer = Trainer(repo, settings)

    def fail_per_event_query(*args, **kwargs):
        raise AssertionError("event decision time must be batched")

    actual_trainer._event_decision_time = fail_per_event_query
    actual = actual_trainer._collect_new_rows({}, {}, set())

    assert actual == expected


def test_collect_new_rows_batches_only_candidates_needed_for_limit(tmp_path):
    repo = _seed_repo(tmp_path)
    _add_result_event(repo, "e2", "p3", "p4")
    _add_result_event(repo, "e3", "p5", "p6")
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    requested_batches = []

    def empty_decision_times(event_starts):
        requested_batches.append(set(event_starts))
        return {}

    trainer._event_decision_times = empty_decision_times
    rows = trainer._collect_new_rows({}, {}, set(), limit=1)

    assert len(rows) == 1
    assert requested_batches == [{rows[0]["event_uid"]}]


def test_market_p1_from_snapshots_skips_unusable_observations():
    from types import SimpleNamespace

    start = datetime(2026, 1, 10, 18, tzinfo=timezone.utc)
    snapshots = [
        SimpleNamespace(is_live=False, observed_at=None),
        SimpleNamespace(is_live=False, observed_at="not-a-date"),
        SimpleNamespace(is_live=False, observed_at=start + timedelta(hours=1)),
    ]

    assert Trainer._market_p1_from_snapshots(snapshots, start) == (None, 0)


def test_fit_fold_model_returns_none_for_empty_rows(tmp_path):
    trainer = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    assert trainer._fit_fold_model([]) is None


def test_fit_fold_model_degrades_when_logreg_fails(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    trainer = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(
        trainer_module,
        "fit_backend",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("backend down")),
    )

    single_class = [
        {"actual": 1, "features": {"f": 1.0}},
        {"actual": 1, "features": {"f": 2.0}},
    ]
    assert trainer._fit_fold_model(single_class) == {
        "type": "constant",
        "p": 1.0,
        "features": ["f"],
    }

    mixed = [
        {"actual": 0, "features": {"f": 1.0}},
        {"actual": 1, "features": {"f": 2.0}},
    ]
    assert trainer._fit_fold_model(mixed) is None


def test_fit_model_returns_constant_when_tabpfn_import_fails_for_single_class(
    tmp_path, monkeypatch
):
    import sys

    monkeypatch.setitem(sys.modules, "tabpfn", None)
    trainer = Trainer(
        _seed_repo(tmp_path),
        Settings(
            checkpoint_dir=str(tmp_path / "ckpt"),
            model_backend="tabpfn",
            enable_tabpfn=True,
        ),
    )
    rows = [
        {"actual": 1, "features": {"f": 1.0}},
        {"actual": 1, "features": {"f": 2.0}},
    ]

    model = trainer._fit_model(rows)

    assert model == {"type": "constant", "p": 1.0, "features": ["f"]}


def test_load_checkpoint_starts_fresh_for_invalid_json(tmp_path, caplog):
    checkpoint_dir = tmp_path / "ckpt"
    checkpoint_dir.mkdir()
    (checkpoint_dir / "trainer_checkpoint.json").write_text("{not json", encoding="utf-8")
    trainer = Trainer(
        Repository(str(tmp_path / "a.sqlite")), Settings(checkpoint_dir=str(checkpoint_dir))
    )

    trainer._load_checkpoint()

    assert trainer._state["processed_count"] == 0
    assert "starting fresh" in caplog.text


def test_load_checkpoint_starts_fresh_for_non_dict_payload(tmp_path, caplog):
    checkpoint_dir = tmp_path / "ckpt"
    checkpoint_dir.mkdir()
    (checkpoint_dir / "trainer_checkpoint.json").write_text("[]", encoding="utf-8")
    trainer = Trainer(
        Repository(str(tmp_path / "a.sqlite")), Settings(checkpoint_dir=str(checkpoint_dir))
    )

    trainer._load_checkpoint()

    assert trainer._state["processed_count"] == 0
    assert "not a dict" in caplog.text


def test_load_checkpoint_resets_state_on_features_version_mismatch(tmp_path, caplog):
    checkpoint_dir = tmp_path / "ckpt"
    checkpoint_dir.mkdir()
    (checkpoint_dir / "trainer_checkpoint.json").write_text(
        json.dumps(
            {"features_version": "old", "processed_count": 42, "processed_event_uids": ["e1"]}
        ),
        encoding="utf-8",
    )
    trainer = Trainer(
        Repository(str(tmp_path / "a.sqlite")), Settings(checkpoint_dir=str(checkpoint_dir))
    )

    trainer._load_checkpoint()

    assert trainer._state["features_version"] == FEATURES_VERSION
    assert trainer._state["processed_count"] == 0
    assert trainer._state["processed_event_uids"] == []
    assert "will be reset" in caplog.text


def test_load_checkpoint_resets_ratings_when_restore_fails(tmp_path, monkeypatch):
    checkpoint_dir = tmp_path / "ckpt"
    checkpoint_dir.mkdir()
    (checkpoint_dir / "trainer_checkpoint.json").write_text("{}", encoding="utf-8")
    trainer = Trainer(
        Repository(str(tmp_path / "a.sqlite")), Settings(checkpoint_dir=str(checkpoint_dir))
    )
    trainer._elo = {"tennis": object()}  # type: ignore[dict-item]
    trainer._glicko = {"tennis": object()}  # type: ignore[dict-item]
    monkeypatch.setattr(
        trainer,
        "_restore_ratings",
        lambda: (_ for _ in ()).throw(RuntimeError("bad checkpoint ratings")),
    )

    trainer._load_checkpoint()

    assert trainer._elo == {}
    assert trainer._glicko == {}


def test_collect_new_rows_skips_candidates_without_actual(tmp_path):
    repo = Repository(str(tmp_path / "collect.sqlite"))
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="e-no-actual",
            sport="tennis",
            league="ATP",
            participant_ids=("p1", "p2"),
            start_at=START,
            mapping_confidence=0.99,
        )
    )
    repo.save_result(
        "e-no-actual",
        ResultRow(
            participant_a="other1",
            participant_b="other2",
            date="2026-01-01",
            score="2-0",
            league="ATP",
        ),
    )
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    assert trainer._collect_new_rows({}, {}, set()) == []


def test_collect_new_rows_skips_events_without_usable_start(tmp_path, monkeypatch):
    from types import SimpleNamespace

    repo = Repository(str(tmp_path / "collect.sqlite"))
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(
        repo,
        "events_for_resolution",
        lambda: [SimpleNamespace(event_uid="e1", participant_ids=("p1", "p2"), start_at=None)],
    )
    monkeypatch.setattr(
        repo,
        "results",
        lambda: [
            {
                "event_uid": "e1",
                "participant_a": "p1",
                "participant_b": "p2",
                "score": "6-4 6-4",
            }
        ],
    )

    assert trainer._collect_new_rows({}, {}, set()) == []


def test_collect_new_rows_skips_non_tennis_events(tmp_path):
    repo = Repository(str(tmp_path / "collect.sqlite"))
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="e-football",
            sport="football",
            league="League",
            participant_ids=("p1", "p2"),
            start_at=START,
            mapping_confidence=0.99,
        )
    )
    repo.save_result(
        "e-football",
        ResultRow(
            participant_a="p1", participant_b="p2", date="2026-01-01", score="2-0", league="League"
        ),
    )
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    assert trainer._collect_new_rows({}, {}, set()) == []


def test_collect_new_rows_stops_between_candidates(tmp_path, monkeypatch):
    from types import SimpleNamespace

    repo = Repository(str(tmp_path / "collect.sqlite"))
    _add_result_event(repo, uid="e1", p1="p1", p2="p2")
    _add_result_event(repo, uid="e2", p1="p3", p2="p4")
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    calls = iter([False, False, False, True])
    monkeypatch.setattr(trainer, "_stop_event", SimpleNamespace(is_set=lambda: next(calls, True)))

    rows = trainer._collect_new_rows({}, {}, set())

    assert [row["event_uid"] for row in rows] == ["e1"]


def test_predict_with_model_raises_on_degenerate_models(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module
    from betdash.models.estimators import BackendPredictionError

    with pytest.raises(BackendPredictionError):
        Trainer._predict_with_model({"type": "blend_top2", "models": []}, {})
    monkeypatch.setattr(
        trainer_module,
        "predict_backend",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("model broke")),
    )
    with pytest.raises(BackendPredictionError):
        Trainer._predict_with_model(
            {"type": "logreg", "features": ["f"], "model": object()}, {"f": 1.0}
        )
    with pytest.raises(BackendPredictionError):
        Trainer._predict_with_model({"type": "mystery"}, {})
    with pytest.raises(BackendPredictionError):
        Trainer._predict_with_model(None, {})


def test_predict_with_model_supports_constant_and_blend():
    assert Trainer._predict_with_model({"type": "constant", "p": 0.42}, {}) == pytest.approx(0.42)
    model = {
        "type": "blend_top2",
        "models": [{"type": "constant", "p": 0.4}, {"type": "constant", "p": 0.8}],
    }
    assert Trainer._predict_with_model(model, {}) == pytest.approx(0.6)


def test_generate_predictions_falls_back_on_model_error(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    repo = Repository(str(tmp_path / "fallback.sqlite"))
    event = CanonicalEvent(
        event_uid="e_future",
        sport="tennis",
        league="ATP",
        participant_ids=("p1", "p2"),
        start_at=START,
        mapping_confidence=0.99,
    )
    repo.upsert_canonical_event(event)
    repo.save_snapshots(
        [
            Snapshot("e_future", "b1", "match_winner", "p1", 2.0, NOW, "s1", "v1"),
            Snapshot("e_future", "b1", "match_winner", "p2", 2.0, NOW, "s1", "v1"),
        ]
    )
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(
        trainer_module,
        "predict_backend",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("model broke")),
    )
    monkeypatch.setattr(trainer_module.EloRating, "probability", lambda *args, **kwargs: 0.7)
    monkeypatch.setattr(trainer_module.GlickoRating, "probability", lambda *args, **kwargs: 0.7)

    preds = trainer._generate_predictions(
        "run-1",
        {"type": "logreg", "features": ["f"], "model": object()},
        {},
        {},
        alpha=0.5,
        now=NOW,
    )
    winner = [p for p in preds if p["market"] == "match_winner" and p["outcome"] == "p1"]

    assert len(winner) == 1
    assert winner[0]["model_prob"] == pytest.approx(0.7)
    assert any("обученная модель недоступна" in r for r in winner[0]["reasons"])


def test_walk_forward_oof_rows_skips_prediction_error(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    repo = Repository(str(tmp_path / "oof_err.sqlite"))
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(
        trainer,
        "_fit_fold_model",
        lambda rows: {"type": "logreg", "features": ["f"], "model": object()},
    )
    monkeypatch.setattr(
        trainer_module,
        "predict_backend",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("model broke")),
    )
    rows = [
        {
            "event_uid": f"e{i}",
            "event_start_at": (NOW + timedelta(days=i)).isoformat(),
            "features": {"f": float(i)},
            "actual": i % 2,
        }
        for i in range(10)
    ]

    oof = trainer._walk_forward_oof_rows(rows, window=2)

    assert oof == []
    assert trainer._state["oof_cache_probs"] == []


def test_implied_probs_from_outcomes_skips_unparseable_odds():
    assert Trainer._implied_probs_from_outcomes({"p1": ("oops", None)}) == {}
    assert Trainer._implied_probs_from_outcomes({"p1": (2.0, None), "p2": (4.0, None)}) == {
        "p1": pytest.approx(2.0 / 3.0),
        "p2": pytest.approx(1.0 / 3.0),
    }


def test_write_model_run_falls_back_to_empty_metrics_when_unserializable(tmp_path, caplog):
    from betdash.models.trainer import ModelRun

    class Unserializable:
        def __str__(self) -> str:
            raise RuntimeError("no string form")

    repo = Repository(str(tmp_path / "runs.sqlite"))
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    trainer._write_model_run(
        ModelRun(run_id="run-x", features_version=FEATURES_VERSION, created_at="2026-01-01"),
        {"broken": Unserializable()},
    )

    with repo.connection() as conn:
        row = conn.execute("SELECT metrics_json FROM model_runs WHERE run_id='run-x'").fetchone()
    assert row["metrics_json"] == "{}"
    assert "Failed to serialize metrics" in caplog.text


def test_settled_prediction_feedback_returns_empty_when_report_fails(tmp_path, monkeypatch):
    import betdash.analytics.forecast_quality as forecast_quality

    trainer = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(
        forecast_quality,
        "forecast_quality_report",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("report broke")),
    )

    assert trainer._settled_prediction_feedback() == {}


def test_count_bad_actual_counts_unusable_results_and_ignores_unknown_events(tmp_path, monkeypatch):
    from types import SimpleNamespace

    trainer = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    event = SimpleNamespace(event_uid="e1", participant_ids=("p1", "p2"))
    monkeypatch.setattr(trainer.repo, "events_for_resolution", lambda: [event])
    monkeypatch.setattr(
        trainer.repo,
        "results",
        lambda: [
            {"event_uid": "missing"},
            {
                "event_uid": "e1",
                "participant_a": "p1",
                "participant_b": "p2",
                "score": "",
            },
        ],
    )

    assert trainer._count_bad_actual() == 1


def test_count_bad_actual_returns_zero_when_repository_fails(tmp_path, monkeypatch):
    trainer = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(
        trainer.repo,
        "events_for_resolution",
        lambda: (_ for _ in ()).throw(RuntimeError("db down")),
    )

    assert trainer._count_bad_actual() == 0


def _add_resolved_event(repo, uid, start, p1="p7", p2="p8", score="2-0"):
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
    repo.save_result(
        uid,
        ResultRow(
            participant_a=p1,
            participant_b=p2,
            date="2026-01-11",
            score=score,
            league="ATP",
        ),
    )


def test_generate_predictions_skips_ineligible_events(tmp_path, monkeypatch, caplog):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(timezone.utc)
    _add_future_event(repo, "eligible", start=now + timedelta(hours=5))
    _add_future_event(repo, "resolved", start=now + timedelta(hours=5))
    repo.save_result(
        "resolved",
        ResultRow(
            participant_a="p5",
            participant_b="p6",
            date="2026-01-09",
            score="2-0",
            league="ATP",
        ),
    )
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="solo",
            sport="tennis",
            league="ATP",
            participant_ids=("p5",),
            start_at=now + timedelta(hours=5),
            mapping_confidence=0.99,
        )
    )
    _add_future_event(repo, "badstart", start=now + timedelta(hours=5))
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="football",
            sport="football",
            league="NFL",
            participant_ids=("p5", "p6"),
            start_at=now + timedelta(hours=5),
            mapping_confidence=0.99,
        )
    )
    _add_future_event(repo, "far", start=now + timedelta(hours=1000))
    _add_future_event(repo, "broken", start=now + timedelta(hours=5))

    from dataclasses import replace

    events = repo.events_for_resolution()
    monkeypatch.setattr(
        repo,
        "events_for_resolution",
        lambda: [
            replace(event, start_at=None) if event.event_uid == "badstart" else event
            for event in events
        ],
    )

    original = trainer_module.build_features

    def flaky(event, repo, **kwargs):
        if event.event_uid == "broken":
            raise RuntimeError("boom")
        return original(event, repo, **kwargs)

    monkeypatch.setattr(trainer_module, "build_features", flaky)

    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    preds = t._generate_predictions("run-1", None, {}, {}, now=now)

    assert {p["event_uid"] for p in preds} == {"eligible", "broken"}
    assert "build_features failed for event broken" in caplog.text


def test_generate_predictions_stops_between_events(tmp_path):
    from types import SimpleNamespace

    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t._stop_event = SimpleNamespace(is_set=lambda: True)  # type: ignore[assignment]

    assert t._generate_predictions("run-1", None, {}, {}) == []


def test_generate_predictions_uses_sackmann_fallback_when_elo_is_neutral(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_future_event(repo, "f1")
    monkeypatch.setattr(
        trainer_module,
        "build_features",
        lambda *args, **kwargs: {
            "p1_elo_blend": 1600.0,
            "p2_elo_blend": 1500.0,
            "best_of": 3,
        },
    )
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    preds = t._generate_predictions("run-1", None, {}, {})

    winner_p1 = next(p for p in preds if p["market"] == "match_winner" and p["outcome"] == "p1")
    assert winner_p1["raw_model_prob"] == pytest.approx(1.0 / (1.0 + 10**-0.25))


def test_generate_predictions_ignores_unparseable_sackmann_elo(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_future_event(repo, "f1")
    monkeypatch.setattr(
        trainer_module,
        "build_features",
        lambda *args, **kwargs: {
            "p1_elo_blend": "bad",
            "p2_elo_blend": 1500.0,
            "best_of": 3,
        },
    )
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    preds = t._generate_predictions("run-1", None, {}, {})

    winner_p1 = next(p for p in preds if p["market"] == "match_winner" and p["outcome"] == "p1")
    assert winner_p1["raw_model_prob"] == pytest.approx(0.5)


def test_generate_predictions_reuses_and_bounds_score_cache(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(timezone.utc)
    _add_future_event(repo, "f1", start=now + timedelta(hours=5))
    _add_future_event(repo, "f2", start=now + timedelta(hours=5))
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    calls: list[str] = []
    original = t._score_distribution_rows

    def counting(event, *args, **kwargs):
        calls.append(event.event_uid)
        return original(event, *args, **kwargs)

    monkeypatch.setattr(t, "_score_distribution_rows", counting)

    first = t._generate_predictions("run-1", None, {}, {}, now=now)
    second = t._generate_predictions("run-1", None, {}, {}, now=now)

    assert sorted(calls) == ["f1", "f2"]
    assert len(first) == len(second) > 0

    t._score_cache = {f"dummy-{index}": [] for index in range(MAX_SCORE_CACHE_ENTRIES)}
    third = t._generate_predictions("run-2", None, {}, {}, now=now)

    assert len(calls) == 4
    assert len(t._score_cache) == 2
    assert third


def test_generate_predictions_survives_score_distribution_failure(tmp_path, monkeypatch, caplog):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    def boom(*args, **kwargs):
        raise RuntimeError("no distribution")

    monkeypatch.setattr(t, "_score_distribution_rows", boom)

    preds = t._generate_predictions("run-1", None, {}, {})

    assert preds
    assert all(p["market"] == "match_winner" for p in preds)
    assert "score distribution failed for event f1" in caplog.text


def test_generate_predictions_keeps_predictions_when_score_save_fails(
    tmp_path, monkeypatch, caplog
):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    def fail(rows):
        raise RuntimeError("disk full")

    monkeypatch.setattr(t.repo, "save_score_distributions", fail)

    preds = t._generate_predictions("run-1", None, {}, {})

    assert preds
    assert "score distribution batch failed" in caplog.text


def test_generate_predictions_skips_markets_without_probabilities(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(t, "_market_probs", lambda *args, **kwargs: {})

    assert t._generate_predictions("run-1", None, {}, {}) == []


def test_generate_predictions_ignores_consensus_failure(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    original = trainer_module.consensus_prob
    calls: list[str] = []

    def flaky(snaps, outcome):
        calls.append(outcome)
        if len(calls) == 1:
            return original(snaps, outcome)
        raise RuntimeError("bad book")

    monkeypatch.setattr(trainer_module, "consensus_prob", flaky)

    preds = t._generate_predictions("run-1", None, {}, {})

    assert preds
    # one outcome's consensus failed; it must not crash generation and the
    # failed outcome should have no market probability.
    assert any(p["market_prob"] is None for p in preds)


def test_generate_predictions_caps_rows_per_event(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(timezone.utc)
    _add_future_event(repo, "f1", start=now + timedelta(hours=5), with_handicap=True)
    observed = now - timedelta(minutes=5)
    repo.save_snapshots(
        [
            Snapshot("f1", "b1", "game_handicap", "p1", 1.9, observed, "s", "v1", line=-3.5),
            Snapshot("f1", "b1", "game_handicap", "p2", 1.9, observed, "s", "v1", line=-3.5),
        ]
    )
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt"), max_predictions=100))

    preds = t._generate_predictions("run-1", None, {}, {}, now=now)

    assert len(preds) == 4
    assert {p["event_uid"] for p in preds} == {"f1"}


def test_build_metrics_skips_unparseable_offered_odds(tmp_path):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    metrics = t._build_metrics(
        [{"event_uid": "e1", "market_coverage": 2, "offered_odds": "bad", "market_p1": 0.5}],
        [],
        {"folds": []},
        oof_rows=[],
    )

    assert metrics["suggested_stake"] == 0.0


def test_step_returns_stopped_run_when_stop_requested(tmp_path):
    t = Trainer(_seed_repo(tmp_path), Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t._stop_event.set()

    run = t.step()

    assert run.run_id
    assert run.features_version == FEATURES_VERSION


def test_start_is_idempotent(tmp_path):
    t = Trainer(
        _seed_repo(tmp_path),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), poll_seconds=3600),
    )
    t.start()
    try:
        scheduler = t._scheduler
        t.start()
        assert t._scheduler is scheduler
    finally:
        t.stop()


def test_step_rebuilds_when_earlier_result_arrives_late(tmp_path, monkeypatch, caplog):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(timezone.utc)
    _add_resolved_event(repo, "e-later", now + timedelta(hours=1))
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t.step()
    t._state["oof_cache_uids"] = ["stale"]
    _add_resolved_event(repo, "e-earlier", now - timedelta(hours=10), p1="p9", p2="p10")
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="e-bad",
            sport="tennis",
            league="ATP",
            participant_ids=("p11", "p12"),
            start_at=now - timedelta(hours=5),
            mapping_confidence=0.99,
        )
    )
    repo.save_result(
        "e-bad",
        ResultRow(
            participant_a="q1",
            participant_b="q2",
            date="2026-01-11",
            score="6-4 6-4",
            league="ATP",
        ),
    )
    events = repo.events_for_resolution()
    order = {"e-bad": 0, "e-earlier": 1, "e-later": 2}
    monkeypatch.setattr(
        repo, "events_for_resolution", lambda: sorted(events, key=lambda e: order[e.event_uid])
    )
    caplog.set_level("INFO")
    caplog.clear()

    t.step()

    assert "late-arriving earlier result detected" in caplog.text
    uids = {r["event_uid"] for r in t._state["processed_rows"]}
    assert {"e-earlier", "e-later"} <= uids


def test_step_persists_watermarks_when_backlog_drains_without_changes(tmp_path):
    repo = _seed_repo(tmp_path)
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    first = t.step()
    t._state["backlog"] = True

    second = t.step()

    assert second.run_id == first.run_id
    assert t._state["backlog"] is False
    checkpoint = json.loads(
        (tmp_path / "ckpt" / "trainer_checkpoint.json").read_text(encoding="utf-8")
    )
    assert checkpoint["backlog"] is False


def test_noop_refresh_logs_failure_and_keeps_run(tmp_path, monkeypatch, caplog):
    repo = _seed_repo(tmp_path)
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    first = t.step()
    monkeypatch.setattr(
        t.repo,
        "event_uids_with_snapshots_after",
        lambda snapshot_id: (_ for _ in ()).throw(RuntimeError("db down")),
    )

    second = t.step()

    assert second.run_id == first.run_id
    assert "No-op prediction refresh failed" in caplog.text


def test_step_exits_after_collection_when_stopped(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_resolved_event(repo, "e1", datetime.now(timezone.utc) + timedelta(hours=1))
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    def stop_collect(*args, **kwargs):
        t._stop_event.set()
        return []

    monkeypatch.setattr(t, "_collect_new_rows", stop_collect)

    run = t.step()

    assert run.features_version == FEATURES_VERSION


def test_initial_noop_step_exits_when_stopped_during_predictions(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    def stop_predict(*args, **kwargs):
        t._stop_event.set()
        return []

    monkeypatch.setattr(t, "_generate_predictions", stop_predict)

    run = t.step()

    assert run.features_version == FEATURES_VERSION


def test_noop_refresh_exits_when_stopped_after_generation(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t.step()
    _add_future_event(repo, "f1", start=datetime.now(timezone.utc) + timedelta(hours=5))

    def stop_predict(*args, **kwargs):
        t._stop_event.set()
        return []

    monkeypatch.setattr(t, "_generate_predictions", stop_predict)

    run = t.step()

    assert run.run_id == t.last_run_id


def test_step_exits_when_stopped_after_fit(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_resolved_event(repo, "e1", datetime.now(timezone.utc) + timedelta(hours=1))
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    def stop_fit(*args, **kwargs):
        t._stop_event.set()
        return None

    monkeypatch.setattr(t, "_fit_model", stop_fit)

    run = t.step()

    assert run.features_version == FEATURES_VERSION


def test_step_exits_when_stopped_after_generation(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_resolved_event(repo, "e1", datetime.now(timezone.utc) + timedelta(hours=1))
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    def stop_predict(*args, **kwargs):
        t._stop_event.set()
        return []

    monkeypatch.setattr(t, "_generate_predictions", stop_predict)

    run = t.step()

    assert run.features_version == FEATURES_VERSION


def test_noop_refresh_prunes_started_predictions(tmp_path):
    repo = _seed_repo(tmp_path)
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t.step()
    run_id = t.last_run_id
    assert run_id is not None
    now = datetime.now(timezone.utc)
    repo.replace_predictions(
        run_id,
        [
            {
                "prediction_id": "old",
                "model_run_id": run_id,
                "event_uid": "f1",
                "market": "match_winner",
                "outcome": "p1",
                "event_start_at": (now - timedelta(hours=1)).isoformat(),
            }
        ],
    )
    _add_future_event(repo, "f1", start=now + timedelta(hours=5))
    repo.save_snapshots([Snapshot("f1", "b9", "match_winner", "p1", 2.0, now, "s", "v9")])

    t.step()

    assert all(row["prediction_id"] != "old" for row in repo.predictions_for_run(run_id))


def test_step_deduplicates_processed_rows(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _add_resolved_event(repo, "e1", datetime.now(timezone.utc) + timedelta(hours=1))
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    t.step()
    duplicate = dict(t._state["processed_rows"][0])
    t._state["processed_rows"] = [duplicate, dict(duplicate)]
    _add_resolved_event(
        repo, "e2", datetime.now(timezone.utc) + timedelta(hours=2), p1="p9", p2="p10"
    )

    t.step()

    uids = [r["event_uid"] for r in t._state["processed_rows"]]
    assert uids.count("e1") == 1
    assert "e2" in uids


def test_generate_predictions_stops_at_max_predictions(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(timezone.utc)
    for index in range(25):
        _add_future_event(
            repo,
            f"f{index}",
            start=now + timedelta(hours=5),
            with_handicap=True,
        )
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt"), max_predictions=100))

    preds = t._generate_predictions("run-1", None, {}, {}, now=now)

    assert len(preds) == 100


def test_collect_new_rows_uses_linked_result_actuals(tmp_path):
    repo = Repository(str(tmp_path / "linked.sqlite"))
    start = NOW - timedelta(hours=2)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="e-linked",
            sport="tennis",
            league="ATP",
            participant_ids=("name:кравченко г", "name:ринкон д"),
            start_at=start,
            mapping_confidence=0.99,
        )
    )
    observed = start - timedelta(minutes=30)
    with repo.connection() as conn:
        for bookmaker, odds in (("winline", 1.8), ("marathon", 1.85)):
            conn.execute(
                """
                INSERT INTO odds_snapshots(
                    event_uid, bookmaker, market, outcome, odds_decimal,
                    observed_at, adapter_version, is_live
                ) VALUES ('e-linked', ?, 'match_winner', 'p1', ?, ?, 'v1', 0)
                """,
                (bookmaker, odds, observed.isoformat()),
            )
            conn.execute(
                """
                INSERT INTO odds_snapshots(
                    event_uid, bookmaker, market, outcome, odds_decimal,
                    observed_at, adapter_version, is_live
                ) VALUES ('e-linked', ?, 'match_winner', 'p2', ?, ?, 'v1', 0)
                """,
                (bookmaker, round(odds + 0.2, 2), observed.isoformat()),
            )
    with repo.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO prediction_result_links "
            "(prediction_event_uid, result_event_uid, confidence) VALUES (?,?,?)",
            ("e-linked", "espn:linked", 1.0),
        )
        conn.execute(
            """
            INSERT INTO predictions(
                prediction_id, event_uid, market, outcome, model_prob, observed_at,
                actual_outcome
            ) VALUES ('pred-linked', 'e-linked', 'match_winner', 'p1', 0.6, ?, 1)
            """,
            (observed.isoformat(),),
        )
        conn.execute(
            "INSERT INTO results(event_uid, participant_a, participant_b, score, event_date) "
            "VALUES ('espn:linked', 'Kravchenko G', 'Rincon D', '6-4 4-6 6-3', '2026-01-10')"
        )

    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    rows = trainer._collect_new_rows({}, {}, set())

    assert [row["event_uid"] for row in rows] == ["e-linked"]
    assert rows[0]["actual"] == 1
    assert rows[0]["market_p1"] is not None
    assert rows[0]["market_coverage"] >= 1
