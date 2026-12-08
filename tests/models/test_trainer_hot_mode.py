from datetime import datetime, timezone

from tests.models.test_trainer import _add_future_event, _seed_repo

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models import trainer as trainer_module
from betdash.models.model_artifact import write_maintenance_report
from betdash.models.trainer import Trainer


def _trainer(tmp_path, **kwargs) -> Trainer:
    return Trainer(
        Repository(str(tmp_path / "b.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt")),
        **kwargs,
    )


def test_comparison_disabled_in_hot_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(Trainer, "_should_compare_backends", staticmethod(lambda runs, backend: True))
    assert _trainer(tmp_path, heavy_work=False)._comparison_enabled() is False
    assert _trainer(tmp_path, heavy_work=True)._comparison_enabled() is True


def test_hot_step_skips_backend_comparison(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")), heavy_work=False)
    t._state["last_run_id"] = "base"
    calls = []
    monkeypatch.setattr(trainer_module, "compare_backends_by_simulation", lambda *a, **k: calls.append(1) or {})
    monkeypatch.setattr(Trainer, "_should_compare_backends", staticmethod(lambda runs, backend: True))
    t.step()
    assert calls == []


def test_predictions_stay_on_last_run_id(tmp_path):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")), heavy_work=False)
    t.step()
    run_id = t._state["last_run_id"]
    assert repo.predictions_for_run(run_id)
    t.step()
    assert t._state["last_run_id"] == run_id
    assert repo.predictions_for_run(run_id)


def test_backend_comparison_meta_marks_maintenance_source(tmp_path):
    t = _trainer(tmp_path)
    write_maintenance_report(t.checkpoint_dir, {"created_at": "2026-12-08T04:30:00+00:00"})
    tagged = t._tag_backend_comparison({"best": "logreg"}, datetime.now(timezone.utc))
    assert tagged["_meta"]["source"] == "maintenance"
    assert tagged["_meta"]["stale"] is False


def test_backend_comparison_meta_is_stale_without_report(tmp_path):
    t = _trainer(tmp_path)
    tagged = t._tag_backend_comparison({"best": "logreg"}, datetime.now(timezone.utc))
    assert tagged["_meta"] == {"source": "worker", "generated_at": None, "stale": True}
