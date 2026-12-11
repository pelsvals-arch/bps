from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path

import pytest

from betdash.models.elo_tuning import (
    EloConfig,
    current_elo_config,
    elo_probability,
    evaluate_elo_config,
    load_elo_config,
    save_elo_config,
    tune_elo,
)


def _match_rows(n: int = 60) -> list[dict[str, object]]:
    start = date(2023, 1, 2)
    rows: list[dict[str, object]] = []
    for i in range(n):
        day = start + timedelta(days=3 * i)
        rows.append(
            {
                "tourney_date": day.strftime("%Y%m%d"),
                "surface": "hard" if i % 2 else "clay",
                "winner_name": "Alpha",
                "loser_name": f"Rival{i % 4}",
            }
        )
    return rows


def test_elo_probability_is_symmetric_and_centered() -> None:
    assert elo_probability(1500.0, 1500.0) == pytest.approx(0.5)
    assert elo_probability(1600.0, 1500.0) > 0.5
    assert elo_probability(1600.0, 1500.0) == pytest.approx(1.0 - elo_probability(1500.0, 1600.0))


def test_evaluate_elo_config_scores_only_validation_window() -> None:
    rows = _match_rows(40)
    split = str(rows[30]["tourney_date"])

    report = evaluate_elo_config(rows, EloConfig(), validation_start=split)

    assert report["matches"] == 10
    assert 0.0 <= report["brier"] <= 1.0
    assert report["config"] == EloConfig()


def test_higher_k_lowers_brier_on_separated_history() -> None:
    rows = _match_rows(60)
    split = str(rows[20]["tourney_date"])

    slow = evaluate_elo_config(rows, EloConfig(k=8.0), validation_start=split)
    fast = evaluate_elo_config(rows, EloConfig(k=64.0), validation_start=split)

    assert fast["brier"] < slow["brier"]


def test_tune_elo_picks_lowest_brier_config() -> None:
    rows = _match_rows(60)
    split = str(rows[20]["tourney_date"])

    result = tune_elo(
        rows,
        k_values=[8.0, 64.0],
        surface_weights=[0.6],
        validation_start=split,
    )

    assert result["best"]["config"].k == 64.0
    assert result["best"]["brier"] == min(row["brier"] for row in result["results"])
    scores = [row["brier"] for row in result["results"]]
    assert scores == sorted(scores)


def test_tune_elo_rejects_grid_without_validation_matches() -> None:
    with pytest.raises(ValueError):
        tune_elo(
            _match_rows(5),
            k_values=[32.0],
            surface_weights=[0.6],
            validation_start="20250101",
        )


def test_save_and_load_elo_config_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "elo_tuning.json"

    save_elo_config(path, EloConfig(k=48.0, surface_weight=0.75))

    assert load_elo_config(path) == EloConfig(k=48.0, surface_weight=0.75)


def test_load_elo_config_falls_back_to_defaults(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    assert load_elo_config(missing) == EloConfig()

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert load_elo_config(broken) == EloConfig()


def test_load_elo_config_rejects_invalid_values(tmp_path: Path) -> None:
    path = tmp_path / "elo_tuning.json"
    path.write_text(json.dumps({"k": -5, "surface_weight": 2}), encoding="utf-8")

    assert load_elo_config(path) == EloConfig()


def test_current_elo_config_refreshes_when_file_changes(tmp_path: Path) -> None:
    path = tmp_path / "elo_tuning.json"
    save_elo_config(path, EloConfig(k=16.0))
    assert current_elo_config(path).k == 16.0

    save_elo_config(path, EloConfig(k=48.0))
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))

    assert current_elo_config(path).k == 48.0


def test_default_validation_start_uses_last_fifth_of_history() -> None:
    from betdash.models.elo_tuning import default_validation_start

    rows = _match_rows(10)

    assert default_validation_start(rows) == rows[8]["tourney_date"]


def test_elo_config_rejects_non_positive_or_non_finite_k() -> None:
    for k in (-1.0, 0.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="Elo K"):
            EloConfig(k=k)


def test_elo_config_rejects_out_of_range_surface_weight() -> None:
    for weight in (-0.1, 1.1, float("nan")):
        with pytest.raises(ValueError, match="surface_weight"):
            EloConfig(surface_weight=weight)


def test_match_rows_skips_incomplete_rows() -> None:
    rows = [
        {"tourney_date": "20240101", "surface": "hard", "winner_name": "A", "loser_name": "B"},
        {"tourney_date": "", "surface": "hard", "winner_name": "A", "loser_name": "B"},
        {"tourney_date": "20240102", "surface": "hard", "winner_name": "", "loser_name": "B"},
        {"tourney_date": "20240103", "surface": "hard", "winner_name": "A", "loser_name": ""},
    ]

    report = evaluate_elo_config(rows, EloConfig(), validation_start="20240101")

    assert report["matches"] == 1


def test_evaluate_elo_config_without_surface_uses_overall_elo() -> None:
    rows = [
        {
            "tourney_date": f"2024010{i + 1}",
            "surface": "",
            "winner_name": "A",
            "loser_name": f"B{i}",
        }
        for i in range(4)
    ]

    report = evaluate_elo_config(rows, EloConfig(), validation_start="20240101")

    assert report["matches"] == 4
    assert 0.0 <= report["brier"] <= 1.0


def test_default_validation_start_rejects_empty_history() -> None:
    from betdash.models.elo_tuning import default_validation_start

    with pytest.raises(ValueError, match="no matches"):
        default_validation_start([])
    with pytest.raises(ValueError, match="no matches"):
        default_validation_start([{"tourney_date": "", "winner_name": "", "loser_name": ""}])


def test_load_elo_config_rejects_non_mapping_payload(tmp_path: Path) -> None:
    path = tmp_path / "elo_tuning.json"
    path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")

    assert load_elo_config(path) == EloConfig()


def test_load_elo_config_rejects_non_numeric_values(tmp_path: Path) -> None:
    path = tmp_path / "elo_tuning.json"
    for payload in ({"k": "fast"}, {"k": None}, {"surface_weight": "wide"}):
        path.write_text(json.dumps(payload), encoding="utf-8")
        assert load_elo_config(path) == EloConfig()


def test_current_elo_config_defaults_when_file_missing(tmp_path: Path) -> None:
    assert current_elo_config(tmp_path / "missing.json") == EloConfig()


def test_current_elo_config_serves_cached_value_until_file_changes(tmp_path: Path) -> None:
    path = tmp_path / "elo_tuning.json"
    save_elo_config(path, EloConfig(k=16.0))
    original = path.stat()
    assert current_elo_config(path).k == 16.0

    save_elo_config(path, EloConfig(k=48.0))
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))

    assert current_elo_config(path).k == 16.0
