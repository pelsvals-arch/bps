from datetime import datetime, timezone
from pathlib import Path

import pytest

from betdash.data.sackmann import ingest_sackmann_matches
from betdash.db.repository import Repository
from betdash.models.features import build_features
from betdash.normalize.models import CanonicalEvent


def test_tennis_sackmann_features_use_pre_event_history(tmp_path: Path):
    db = tmp_path / "test.db"
    repo = Repository(str(db))

    csv_path = tmp_path / "atp_matches_2023.csv"
    csv_path.write_text(
        "tourney_id,tourney_name,surface,draw_size,tourney_level,tourney_date,match_num,winner_id,winner_name,loser_id,loser_name,score,best_of,round,minutes,w_ace,w_df,w_svpt,w_1stIn,w_1stWon,w_2ndWon,w_SvGms,w_bpSaved,w_bpFaced,l_ace,l_df,l_svpt,l_1stIn,l_1stWon,l_2ndWon,l_SvGms,l_bpSaved,l_bpFaced\n"
        "2023-001,Old Open,Hard,32,A,20230101,1,100,Novak Djokovic,200,Carlos Alcaraz,6-4 6-4,3,R32,90,10,2,60,40,30,10,10,2,3,2,3,55,35,20,8,9,1,4\n",
        encoding="utf-8",
    )
    ingest_sackmann_matches(repo, [csv_path], tour="atp")

    event = CanonicalEvent(
        event_uid="e1",
        sport="tennis",
        league="Test",
        participant_ids=("name:Novak Djokovic", "name:Carlos Alcaraz"),
        start_at=datetime(2023, 12, 1, tzinfo=timezone.utc),
        mapping_confidence=1.0,
    )

    f = build_features(event, repo)
    assert f["p1_srv_win"] > 0.5
    assert f["p2_srv_win"] > 0.0
    assert f["p1_matches_365"] == 1.0
    assert 0.0 <= f["p1_surface_win_rate"] <= 1.0
    assert "p1_elo_sackmann" in f


def _seed_two_matches(tmp_path: Path) -> Repository:
    db = tmp_path / "two.db"
    repo = Repository(str(db))
    csv_path = tmp_path / "atp_matches_2023.csv"
    csv_path.write_text(
        "tourney_id,tourney_name,surface,draw_size,tourney_level,tourney_date,match_num,"
        "winner_id,winner_name,loser_id,loser_name,score,best_of,round,minutes,"
        "w_ace,w_df,w_svpt,w_1stIn,w_1stWon,w_2ndWon,w_SvGms,w_bpSaved,w_bpFaced,"
        "l_ace,l_df,l_svpt,l_1stIn,l_1stWon,l_2ndWon,l_SvGms,l_bpSaved,l_bpFaced\n"
        "2023-001,Clay Open,Clay,32,A,20230101,1,100,Novak Djokovic,200,Carlos Alcaraz,"
        "6-4 6-4,3,R32,90,10,2,60,40,30,10,10,2,3,2,3,55,35,20,8,9,1,4\n"
        "2023-002,Hard Open,Hard,32,A,20230201,1,100,Novak Djokovic,300,Jannik Sinner,"
        "6-4 6-4,3,R32,90,10,2,60,40,30,10,10,2,3,2,3,55,35,20,8,9,1,4\n",
        encoding="utf-8",
    )
    from betdash.data.sackmann import ingest_sackmann_matches

    ingest_sackmann_matches(repo, [csv_path], tour="atp")
    return repo


def test_sackmann_elo_uses_configured_k(tmp_path: Path, monkeypatch) -> None:
    from betdash.models import features
    from betdash.models.elo_tuning import EloConfig

    repo = _seed_two_matches(tmp_path)
    monkeypatch.setattr(features, "current_elo_config", lambda: EloConfig(k=8.0))
    event = CanonicalEvent(
        event_uid="e2",
        sport="tennis",
        league="Test",
        participant_ids=("name:Novak Djokovic", "name:Carlos Alcaraz"),
        start_at=datetime(2023, 12, 1, tzinfo=timezone.utc),
        mapping_confidence=1.0,
    )

    f = build_features(event, repo)

    assert f["p1_elo_sackmann"] == pytest.approx(1508.0, abs=0.1)


def test_sackmann_elo_blend_uses_surface_weight(tmp_path: Path, monkeypatch) -> None:
    from betdash.models import features
    from betdash.models.elo_tuning import EloConfig

    repo = _seed_two_matches(tmp_path)
    event = CanonicalEvent(
        event_uid="e3",
        sport="tennis",
        league="Test",
        participant_ids=("name:Novak Djokovic", "name:Carlos Alcaraz"),
        start_at=datetime(2023, 12, 1, tzinfo=timezone.utc),
        mapping_confidence=1.0,
    )

    monkeypatch.setattr(
        features, "current_elo_config", lambda: EloConfig(k=32.0, surface_weight=1.0)
    )
    surface_only = build_features(event, repo)
    monkeypatch.setattr(
        features, "current_elo_config", lambda: EloConfig(k=32.0, surface_weight=0.0)
    )
    overall_only = build_features(event, repo)

    # Event surface is unknown (not guessed from last played surface), so the
    # selected surface_elo is neutral. The blend weight still applies.
    assert surface_only["surface_name"] == ""
    assert surface_only["p1_surface_elo"] == 1500.0
    assert surface_only["p1_elo_blend"] == pytest.approx(surface_only["p1_surface_elo"])
    assert overall_only["p1_elo_blend"] == pytest.approx(overall_only["p1_elo_sackmann"])
    assert surface_only["p1_elo_blend"] != overall_only["p1_elo_blend"]
