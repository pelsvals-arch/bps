from betdash.models.simulation_comparison import (
    compare_backends_by_simulation,
    summarize_backend_simulation,
)


def _rows():
    return [
        {
            "event_uid": "e1",
            "event_start_at": "2026-01-01T10:00:00+00:00",
            "actual": 1,
            "actual_score": "6-4 6-3",
            "features": {
                "p1_srv_win": 0.68,
                "p2_srv_win": 0.55,
                "p1_ret_win": 0.45,
                "p2_ret_win": 0.32,
                "best_of": 3,
            },
        },
        {
            "event_uid": "e2",
            "event_start_at": "2026-01-02T10:00:00+00:00",
            "actual": 0,
            "actual_score": "4-6 3-6",
            "features": {
                "p1_srv_win": 0.58,
                "p2_srv_win": 0.66,
                "p1_ret_win": 0.34,
                "p2_ret_win": 0.42,
                "best_of": 3,
            },
        },
        {
            "event_uid": "e3",
            "event_start_at": "2026-01-03T10:00:00+00:00",
            "actual": 1,
            "actual_score": "7-6 6-4",
            "features": {
                "p1_srv_win": 0.70,
                "p2_srv_win": 0.60,
                "p1_ret_win": 0.40,
                "p2_ret_win": 0.30,
                "best_of": 3,
            },
        },
        {
            "event_uid": "e4",
            "event_start_at": "2026-01-04T10:00:00+00:00",
            "actual": 0,
            "actual_score": "6-7 4-6",
            "features": {
                "p1_srv_win": 0.60,
                "p2_srv_win": 0.67,
                "p1_ret_win": 0.33,
                "p2_ret_win": 0.40,
                "best_of": 3,
            },
        },
    ]


def test_compare_backends_by_simulation_reports_all_markets():
    oof_by_backend = {
        "logreg": [
            (0.75, 1, _rows()[0]),
            (0.35, 0, _rows()[1]),
            (0.72, 1, _rows()[2]),
            (0.40, 0, _rows()[3]),
        ],
        "hist_gb": [
            (0.55, 1, _rows()[0]),
            (0.45, 0, _rows()[1]),
            (0.52, 1, _rows()[2]),
            (0.48, 0, _rows()[3]),
        ],
    }

    report = compare_backends_by_simulation(oof_by_backend)

    assert set(report) == {"logreg", "hist_gb"}
    for backend, metrics in report.items():
        assert metrics["samples"] == 4
        assert "engines" in metrics
        assert "markov" in metrics["engines"]
        assert "exact_dp" in metrics["engines"]
        for engine_report in metrics["engines"].values():
            assert "winner" in engine_report
            assert "score" in engine_report
            assert "markets" in engine_report
            assert "total_games" in engine_report["markets"]
            assert "game_handicap" in engine_report["markets"]


def test_trainer_backend_comparison_includes_simulation(monkeypatch, tmp_path):
    from betdash.config import Settings
    from betdash.db.repository import Repository
    from betdash.models.trainer import Trainer

    trainer = Trainer(Repository(str(tmp_path / "sim.sqlite")), Settings(model_backend="auto"))
    rows = [
        {
            "event_uid": f"e{i}",
            "event_start_at": f"2026-01-0{i + 1}T10:00:00+00:00",
            "actual": i % 2,
            "actual_score": "6-4 6-3" if i % 2 else "4-6 3-6",
            "features": {
                "p1_srv_win": 0.67,
                "p2_srv_win": 0.58,
                "p1_ret_win": 0.42,
                "p2_ret_win": 0.33,
                "best_of": 3,
            },
        }
        for i in range(4)
    ]
    rows = rows * 8  # 32 rows

    def fake_oof(rows, names, window=5, embargo=None, **kwargs):
        return {
            name: [(0.7 if r["actual"] == 1 else 0.3, r["actual"], r) for r in rows[:32]]
            for name in names
        }

    monkeypatch.setattr("betdash.models.trainer.collect_backend_oof", fake_oof)
    monkeypatch.setattr(
        "betdash.models.trainer.fit_backend",
        lambda name, X, y, **kwargs: {"type": name, "model": object()},
    )

    fitted = trainer._fit_model(rows)
    comparison = trainer._state.get("backend_comparison", {})

    assert fitted["type"] in comparison or comparison
    for name, metrics in comparison.items():
        assert "simulation" in metrics
        sim = metrics["simulation"]
        assert sim["samples"] > 0
        assert "engines" in sim
        assert "markov" in sim["engines"]
        assert "exact_dp" in sim["engines"]
    cfg = trainer._state.get("backend_simulation_config") or {}
    assert cfg.get("simulations") == 2000
    assert cfg.get("seed") == 7


def test_trainer_records_empty_simulation_state_when_comparison_fails(monkeypatch, tmp_path):
    from betdash.config import Settings
    from betdash.db.repository import Repository
    from betdash.models.trainer import Trainer

    trainer = Trainer(Repository(str(tmp_path / "sim.sqlite")), Settings(model_backend="auto"))
    rows = [
        {
            "event_uid": "e1",
            "event_start_at": "2026-01-01T10:00:00+00:00",
            "actual": 1,
            "features": {"f": 1.0},
        }
    ]
    monkeypatch.setattr("betdash.models.trainer.collect_backend_oof", lambda *a, **k: {})
    monkeypatch.setattr(
        "betdash.models.trainer.compare_backends_by_simulation",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("simulation broke")),
    )
    monkeypatch.setattr(
        "betdash.models.trainer.fit_backend",
        lambda name, X, y, **kwargs: {"type": name, "model": object()},
    )

    assert trainer._fit_model(rows) is not None
    assert trainer._state["backend_simulation_summary"] == {}
    assert trainer._state["backend_simulation_config"] == {}


def test_bo5_uses_markov_not_exact_dp():
    oof = {
        "logreg": [
            (
                0.7,
                1,
                {
                    "event_uid": "b1",
                    "event_start_at": "2026-01-01T10:00:00+00:00",
                    "actual_score": "6-4 6-3 6-4",
                    "features": {
                        "p1_srv_win": 0.67,
                        "p2_srv_win": 0.58,
                        "p1_ret_win": 0.42,
                        "p2_ret_win": 0.33,
                        "best_of": 5,
                    },
                },
            ),
            (
                0.3,
                0,
                {
                    "event_uid": "b2",
                    "event_start_at": "2026-01-02T10:00:00+00:00",
                    "actual_score": "4-6 3-6 4-6",
                    "features": {
                        "p1_srv_win": 0.58,
                        "p2_srv_win": 0.67,
                        "p1_ret_win": 0.33,
                        "p2_ret_win": 0.42,
                        "best_of": 5,
                    },
                },
            ),
        ]
    }
    report = compare_backends_by_simulation(oof)
    engines = report["logreg"]["engines"]
    assert "markov" in engines
    assert "exact_dp" not in engines


def test_conditioning_makes_backends_differ():
    rows = _rows()
    oof = {
        "strong": [(0.9, 1, rows[0]), (0.1, 0, rows[1])],
        "weak": [(0.55, 1, rows[0]), (0.45, 0, rows[1])],
    }
    report = compare_backends_by_simulation(oof)
    strong_winner = report["strong"]["engines"]["markov"]["winner"]["log_loss"]
    weak_winner = report["weak"]["engines"]["markov"]["winner"]["log_loss"]
    assert strong_winner != weak_winner


def test_simulation_includes_empirical_and_blend_when_repo_available(monkeypatch):
    from betdash.tennis.empirical_provider import empirical_provider_distribution  # noqa: F401

    monkeypatch.setattr(
        "betdash.tennis.empirical_provider.empirical_provider_distribution",
        lambda repo, p1, p2, target: {((6, 4), (6, 3)): 0.6, ((4, 6), (3, 6)): 0.4},
    )
    rows = [dict(r, p1="name:A", p2="name:B") for r in _rows()[:2]]
    oof = {"logreg": [(0.7, 1, rows[0]), (0.3, 0, rows[1])]}
    report = compare_backends_by_simulation(oof, repo=object(), blend_weight=0.5)
    engines = report["logreg"]["engines"]
    assert "empirical" in engines
    assert "blend" in engines
    assert "markov" in engines


def test_summarize_backend_simulation_picks_best_metric():
    rows = _rows()
    oof = {
        "strong": [(0.9, 1, rows[0]), (0.1, 0, rows[1])],
        "weak": [(0.55, 1, rows[0]), (0.45, 0, rows[1])],
    }
    report = compare_backends_by_simulation(oof)
    summary = summarize_backend_simulation(report)
    assert summary["winner_log_loss"]["backend"] == "strong"
    assert summary["winner_log_loss"]["engine"] in report["strong"]["engines"]
    assert summary["winner_log_loss"]["samples"] == 2
    assert "score_log_loss" in summary
    assert summary["score_log_loss"]["samples"] == 2


def test_compare_backends_by_simulation_skips_bad_rows():
    rows = _rows()
    bad = {
        "event_uid": "bad",
        "event_start_at": "not-a-date",
        "actual": 1,
        "actual_score": "6-4 6-3",
        "features": {"p1_srv_win": "oops", "p2_srv_win": None, "best_of": "x"},
    }
    oof = {"logreg": [(0.7, 1, rows[0]), (0.8, 1, bad), (0.3, 0, rows[1])]}
    report = compare_backends_by_simulation(oof)
    assert report["logreg"]["samples"] == 3
    markov = report["logreg"]["engines"]["markov"]
    # bad row should not prevent good rows from being evaluated
    assert markov["winner"]["samples"] >= 2
