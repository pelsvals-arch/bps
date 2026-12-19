from __future__ import annotations
from datetime import datetime, timedelta, timezone
import pytest
from betdash_next.evaluation import evaluate
from betdash_next.ratings import PrequentialElo, build_features
from betdash_next.types import DataContractError, Match, load_csv
from betdash_next.walkforward import Prediction, walk_forward

def m(mid: str, day: int, a: str, b: str, winner: str, surface: str = "hard") -> Match:
    return Match(mid,datetime(2024,1,1,tzinfo=timezone.utc)+timedelta(days=day),
                 "ATP",surface,3,a,b,winner)

def test_same_day_results_do_not_leak_into_same_day_features():
    first=[m("a",0,"p1","p2","p1"),m("b",0,"p1","p3","p1"),m("c",1,"p1","p4","p1")]
    changed=[m("a",0,"p1","p2","p2"),m("b",0,"p1","p3","p3"),m("c",1,"p1","p4","p1")]
    x,y=build_features(first),build_features(changed)
    assert x[0].x==y[0].x and x[1].x==y[1].x
    assert x[2].x!=y[2].x

def test_multiple_same_day_matches_apply_full_elo_updates():
    model=PrequentialElo(k=24.0)
    model.transform([m("a",0,"p1","p2","p1"),m("b",0,"p1","p3","p1")])
    assert model.players["p1"].elo==pytest.approx(1524.0)
    assert model.players["p2"].elo==pytest.approx(1488.0)
    assert model.players["p3"].elo==pytest.approx(1488.0)
    assert model.players["p1"].surface_elo["hard"]==pytest.approx(1524.0)

def test_reversed_player_order_reverses_rating_differences():
    rows=[m("a",0,"a","b","a"),m("b",1,"a","c","a")]
    base=build_features(rows)[1].x
    reverse=Match("b2",rows[1].start,"ATP","hard",3,"c","a","a")
    swapped=build_features([rows[0],reverse])[1].x
    assert base["elo_diff"]==-swapped["elo_diff"]
    assert base["surface_elo_diff"]==-swapped["surface_elo_diff"]

def test_csv_rejects_timezone_naive_match_start(tmp_path):
    p=tmp_path/"bad.csv"
    p.write_text("match_id,match_start_at,tour,surface,best_of,player_1_id,player_2_id,winner_id\n"
                 "m1,2024-01-01T12:00:00,ATP,hard,3,a,b,a\n")
    with pytest.raises(DataContractError,match="UTC offset"): load_csv(p)

def test_market_requires_both_odds_and_pre_match_timestamp():
    bad=Match("x",datetime(2024,1,1,tzinfo=timezone.utc),"ATP","hard",3,"a","b","a",
              odds_p1=1.8,odds_p2=2.0)
    with pytest.raises(DataContractError,match="timestamp"):
        from betdash_next.types import validate
        validate([bad])

def test_walk_forward_keeps_oof_and_final_holdout_separate():
    start=datetime(2020,1,1,tzinfo=timezone.utc); matches=[]
    for i in range(400):
        a,b=f"p{i%11}",f"q{i%13}"
        matches.append(Match(str(i),start+timedelta(days=i),"WTA" if i%2 else "ATP",
                             "clay" if i%3 else "hard",3,a,b,a if i%3 else b))
    oof,holdout,folds,info=walk_forward(build_features(matches),min_train=30,
                                         test_days=30,holdout_days=60,embargo_days=1)
    assert oof and holdout and folds
    assert all(r.split=="oof" for r in oof)
    assert all(r.split=="final_holdout" for r in holdout)
    assert max(r.match_date for r in oof)<min(r.match_date for r in holdout)
    assert all(f.train_end<f.test_start for f in folds)
    assert info["holdout"]["status"]=="predicted"

def test_evaluation_reports_metrics_and_matched_market_sample():
    start=datetime(2024,1,1).date()
    rows=[Prediction(str(i),(start+timedelta(days=i//2)).isoformat(),"ATP","hard",
                     i%2,.5,.52,.55,.54 if i<10 else None,1,"oof") for i in range(30)]
    result=evaluate(rows,bootstrap_samples=30)
    assert result["n"]==30 and result["market_matched_n"]==10
    assert result["logistic_minus_elo"]["ci95"] is not None
    assert result["p_logistic"]["calibration"]["slope"] is not None
