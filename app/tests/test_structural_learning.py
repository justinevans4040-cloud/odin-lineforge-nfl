from odin_nfl.db import Database
from odin_nfl.domain import Game
from odin_nfl.features import FeatureSnapshot
from odin_nfl.core import CoreForecaster
from odin_nfl.models import AdaptiveFootballModel, BaselineFootballModel, LearnedStructuralModel
from odin_nfl.settlement import SettlementEngine
from odin_nfl.learning import AdaptiveFactorTrainer, CandidateTrainer, ModelRegistry


def build_history(tmp_path):
    db=Database(tmp_path/'structural.sqlite3'); db.migrate(); baseline=BaselineFootballModel(); settle=SettlementEngine(db)
    for i in range(80):
        gid=f's{i:03d}'; strength=-1+2*i/79; pace=-0.8+1.6*((i*7)%80)/79; offense=-0.7+1.4*((i*11)%80)/79
        game=Game(gid,1+i//16,2025,f'2025-09-{1+(i%28):02d}T20:00:00Z',f'H{i}',f'A{i}')
        with db.transaction() as con:
            con.execute('INSERT INTO games VALUES(?,?,?,?,?,?,?)',(game.game_id,game.week,game.season,game.commence_time,game.home_team,game.away_team,game.venue))
        fs=FeatureSnapshot.create(gid,game.commence_time,{
            'team_strength_home':strength,'team_strength_away':0.0,
            'qb_home':strength*.25,'qb_away':0.0,
            'offense_home':offense,'offense_away':0.0,
            'defense_home':0.0,'defense_away':0.0,
            'pace':pace,'home_field':0.5,
        },[],['synthetic'])
        CoreForecaster(db).forecast(game,fs,baseline,simulations=20,seed=i+1)
        margin=round(8.5*strength+2.0)
        total=round(42+10*pace+7*offense)
        total=max(abs(margin)+2,total)
        home=round((total+margin)/2); away=total-home
        settle.settle_game(gid,home,away)
    return db


def test_structural_candidate_learns_margin_total_and_win_probability(tmp_path):
    db=build_history(tmp_path)
    result=CandidateTrainer(db,min_samples=50,min_mae_improvement=.05).train_structural_candidate(iterations=1200,min_total_mae_improvement=.05)
    assert result.candidate_margin_mae < result.baseline_margin_mae
    assert result.candidate_total_mae < result.baseline_total_mae
    assert result.candidate_brier <= result.baseline_brier + .02
    assert result.promotion_eligible
    ModelRegistry(db).promote(result.model_id,approved_by='operator')
    model=ModelRegistry(db).active_model()
    assert isinstance(model,LearnedStructuralModel)
    pred=model.predict({'team_strength_home':.8,'team_strength_away':0,'qb_home':.2,'qb_away':0,'offense_home':.4,'offense_away':0,'defense_home':0,'defense_away':0,'pace':.5,'home_field':.5})
    assert pred.expected_margin > 0
    assert pred.expected_total > 42
    assert 0 < pred.home_win_probability < 1


def test_structural_candidate_records_expanding_walkforward_validation(tmp_path):
    import json
    db=build_history(tmp_path)
    result=CandidateTrainer(db,min_samples=50,min_mae_improvement=.01).train_structural_candidate(iterations=500,min_total_mae_improvement=.01)
    row=db.one('SELECT metrics_json FROM model_versions WHERE model_id=?',(result.model_id,))
    metrics=json.loads(row['metrics_json'])
    assert metrics['validation_method']=='expanding_walkforward_residual_v03'
    assert len(metrics['walkforward_folds']) >= 3
    assert all(f['train_rows'] < f['train_rows']+f['validation_rows'] for f in metrics['walkforward_folds'])


def test_adaptive_factor_learning_stays_anchored_to_core_and_is_reused(tmp_path):
    db=build_history(tmp_path)
    result=AdaptiveFactorTrainer(db,min_samples=50).train_and_activate(iterations=1500)
    assert result.activated
    assert result.adaptive_margin_mae <= result.baseline_margin_mae
    assert result.adaptive_total_mae <= result.baseline_total_mae
    model=ModelRegistry(db).active_model()
    assert isinstance(model,AdaptiveFootballModel)
    assert model.base_version==BaselineFootballModel.version
    assert model.learning_version==result.version
    assert model.factor_memory['margin']['team_strength']['nonzero_samples'] > 0
    repeated=AdaptiveFactorTrainer(db,min_samples=50).train_and_activate(iterations=1500)
    assert repeated.reused
    assert repeated.model_id==result.model_id
