from pathlib import Path

from betdash.db.repository import Repository, init_db


def test_save_score_distributions_batches_and_prunes(tmp_path: Path):
    db = tmp_path / "sd.db"
    init_db(str(db))
    repo = Repository(str(db))
    rows = [
        {
            "event_uid": "e1",
            "model_run_id": f"run-{i}",
            "provider": "empirical",
            "observed_at": f"2026-01-0{i + 1}T00:00:00+00:00",
            "distribution": {(6, 4): 1.0},
            "p1_prob": 0.6,
        }
        for i in range(5)
    ]

    saved = repo.save_score_distributions(rows, retention_per_event=2)
    stored = repo.score_distributions(event_uid="e1")

    assert saved == 5
    assert len(stored) == 2
    assert {row["model_run_id"] for row in stored} == {"run-3", "run-4"}


def test_trainer_uses_batch_score_distribution_writer():
    source = (Path(__file__).resolve().parents[2] / "src/betdash/models/trainer.py").read_text()
    assert "self.repo.save_score_distributions(" in source
    assert "self.repo.save_score_distribution(" not in source
