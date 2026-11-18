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
    assert "g.commence_time>?" not in query
    assert "cf.created_at>=?" in query
    assert "cf.model_version=?" in query
    assert len(args)==2
    assert args[0]=="2026-10-17T00:00:00Z"
    assert args[1]=="model-x"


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



def test_full_factor_candidate_promotes_only_after_prospective_accuracy(tmp_path):
    """All learned factors may replace the champion, but only on later games."""
    from odin_nfl.db import Database
    from odin_nfl.learning import ModelRegistry
    from odin_nfl.domain import canonical_json
    from odin_nfl.experiment_loop import full_factor_candidate, contender, promote
    from odin_nfl.models import BaselineFootballModel
    db=Database(tmp_path/"research.sqlite3")
    db.migrate()
    base=dict(
        base_version=BaselineFootballModel.version,
        margin_means={},margin_scales={},margin_intercept=0.0,
        margin_corrections={},margin_alpha=0.75,
        total_means={},total_scales={},total_intercept=0.0,
        total_corrections={},total_alpha=0.75,factor_memory={},
    )
    candidate=dict(base,margin_intercept=0.8)
    metrics=dict(
        training_fingerprint="new-2026-weekly-evidence",
        validation_method="expanding_walkforward_interpretable_factor_residual_v2",
        adaptive_margin_mae=9.2,baseline_margin_mae=9.5,
        adaptive_total_mae=10.0,baseline_total_mae=10.3,
        adaptive_brier=0.20,baseline_brier=0.22,
    )
    with db.transaction() as connection:
        for ident, version, status, born, artifact in (
            ("active-1","adaptive-factors-base","active","2026-10-01T00:00:00Z",base),
            ("candidate-2","adaptive-factors-weekly","candidate","2026-11-01T00:00:00Z",candidate),
        ):
            connection.execute(
                """INSERT INTO model_versions
                (model_id,version,model_type,status,created_at,artifact_json,metrics_json,
                 training_rows,validation_rows,promotion_eligible)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (ident,version,"adaptive_factor",status,born,canonical_json(artifact),
                 canonical_json(metrics),7096,3000,1 if status=="active" else 0),
            )
    champion=ModelRegistry(db).active_model()
    trial=full_factor_candidate(db,champion,[])
    assert trial is not None and trial["kind"]=="full_adaptive"
    assert trial["version"]=="adaptive-factors-weekly"
    assert contender(champion,trial,db).model_hash!=champion.model_hash
    trial.update(
        id="trial-1",champion_hash=champion.model_hash,
        champion_version=champion.version,
        created="2026-11-08T22:00:00Z",
        predictions=_trial(24)["predictions"],
    )
    gains=score(trial)
    assert gains and gains["passed"] is True
    assert gains["challenger_wins"]>=gains["champion_wins"]
    assert promote(db,champion,trial,gains) is True
    assert ModelRegistry(db).active_model().learning_version=="adaptive-factors-weekly"
    assert db.one("SELECT status FROM model_versions WHERE model_id='active-1'")["status"]=="retired"
    new=db.one("SELECT metrics_json,approved_by FROM model_versions WHERE model_id='candidate-2'")
    assert json.loads(new["metrics_json"])["prospective_results"]["passed"] is True
    assert new["approved_by"]=="odin-auto-prospective-full-factor"
    assert promote(db,champion,trial,gains) is False


def test_full_factor_does_not_promote_on_worse_new_game_predictions():
    trial=_trial(24,good=False)
    trial["kind"]="full_adaptive"
    result=score(trial)
    assert result is not None
    assert result["passed"] is False
    assert result["challenger_wins"]<result["champion_wins"]
