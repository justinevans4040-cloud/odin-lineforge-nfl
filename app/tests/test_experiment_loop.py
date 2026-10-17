from pathlib import Path
import json

from odin_nfl.experiment_loop import score, variant, atomic, prospective_rows
from odin_nfl.models import AdaptiveFootballModel, BaselineFootballModel


def _trial(n=24,*,good=True,dimension="margin",weeks=2):
    records={}
    for i in range(n):
        p=0.80 if good else 0.20
        records[f"g{i}"]={
            "season":2026, "week":1+(i%weeks),
            "a":[0.50,0.0,44.0],
            "b":[p,8.0 if good else -8.0,41.0 if good else 30.0],
            "result":[24,17],
        }
    return {"predictions":records,"dimension":dimension}


def test_needs_new_future_games_across_multiple_weeks():
    assert score(_trial(23)) is None
    assert score(_trial(24,weeks=1)) is None
    result=score(_trial(24))
    assert result["games"]==24
    assert result["passed"] is True
    assert result["brier_gain"]>0
    assert len(result["weeks"])==2


def test_reject_losing_weight_and_preserve_champion():
    x=score(_trial(24,good=False))
    assert x is not None
    assert x["passed"] is False
    assert x["brier_gain"]<0


def test_total_scoring_challenger_is_evaluated_separately():
    x=score(_trial(24,good=True,dimension="total"))
    assert x is not None and x["passed"] is True
    y=score(_trial(24,good=False,dimension="total"))
    assert y is not None and y["passed"] is False


def test_local_experiment_state_atomic(tmp_path):
    path=tmp_path/"state.json"
    atomic(path,{"history":[],"active":"trial-1"})
    assert json.loads(path.read_text())["active"]=="trial-1"
    atomic(path,{"history":["trial-1"],"active":"trial-2"})
    assert json.loads(path.read_text())["history"]==["trial-1"]
    assert not path.with_suffix(".tmp").exists()


def test_prospective_query_uses_live_kickoff_cutoff():
    class Recorder:
        def __init__(self):self.calls=[]
        def all(self,q,args):
            self.calls.append((q,args))
            return []
    db=Recorder()
    assert prospective_rows(db,"2026-10-17T00:00:00Z","model-x")==[]
    query,args=db.calls[0]
    assert "g.commence_time>?" in query
    assert "cf.created_at>=?" in query
    assert "cf.model_version=?" in query
    assert len(args)==4
    assert args[0]==args[1]=="2026-10-17T00:00:00Z"
    assert args[3]=="model-x"


def test_variant_only_changes_selected_coefficient():
    champ=AdaptiveFootballModel(
        learning_version="incumbent",base_version=BaselineFootballModel.version,
        margin_means={"qb":0.0},margin_scales={"qb":1.0},
        margin_intercept=0.0,margin_corrections={"qb":0.8},margin_alpha=0.5,
        total_means={},total_scales={},total_intercept=0.0,
        total_corrections={},total_alpha=0.5,factor_memory={},
    )
    trial={"dimension":"margin","feature":"qb","delta":0.4,
           "mean":0.1,"scale":0.5}
    a=variant(champ,trial)
    # Existing model coordinate system stays fixed; intercept accounts for
    # recentering so only the advertised standardized delta is applied.
    assert abs(a["margin_corrections"]["qb"]-2.4)<1e-12
    assert a["margin_means"]["qb"]==0.0
    assert a["margin_scales"]["qb"]==1.0
    assert abs(a["margin_intercept"]+0.16)<1e-12
    signal=0.75
    old=0.8*signal
    new=a["margin_intercept"]+a["margin_corrections"]["qb"]*signal
    assert abs(champ.margin_alpha*(new-old)-0.4*(signal-0.1)/0.5)<1e-12
    assert a["total_corrections"]=={}
    assert champ.margin_corrections["qb"]==0.8
