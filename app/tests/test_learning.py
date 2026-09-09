from pathlib import Path
from odin_nfl.db import Database
from odin_nfl.domain import Game
from odin_nfl.features import FeatureSnapshot
from odin_nfl.models import BaselineFootballModel, LearnedFootballModel
from odin_nfl.core import CoreForecaster
from odin_nfl.settlement import SettlementEngine
from odin_nfl.learning import CandidateTrainer, ModelRegistry


def build_learning_history(tmp_path: Path):
    db=Database(tmp_path/'learn.sqlite3'); db.migrate()
    forecaster=CoreForecaster(db); baseline=BaselineFootballModel(); settle=SettlementEngine(db)
    for i in range(30):
        gid=f'g{i:02d}'
        game=Game(gid,1+(i//16),2025,f'2025-10-{(i%28)+1:02d}T20:00:00Z',f'H{i}',f'A{i}')
        with db.transaction() as con:
            con.execute('INSERT INTO games VALUES(?,?,?,?,?,?,?)',(game.game_id,game.week,game.season,game.commence_time,game.home_team,game.away_team,game.venue))
        strength=-1.0 + i*(2.0/29)
        qb=-0.4 + i*(0.8/29)
        fs=FeatureSnapshot.create(gid,game.commence_time,{
            'team_strength_home':strength,'team_strength_away':0,
            'qb_home':qb,'qb_away':0,'home_field':1.0,'pace':0.0
        },[],['synthetic-history'])
        forecaster.forecast(game,fs,baseline,simulations=50,seed=i+1)
        actual_margin=round(9.0*strength + 4.0*qb + 1.0)
        actual_home=24+max(actual_margin,0)
        actual_away=24+max(-actual_margin,0)
        settle.settle_game(gid,actual_home,actual_away)
    return db


def test_candidate_training_creates_gated_model_and_can_promote(tmp_path: Path):
    db=build_learning_history(tmp_path)
    result=CandidateTrainer(db,min_samples=20,min_mae_improvement=0.05).train_margin_candidate(iterations=1200)
    assert result.training_rows >= 20
    assert result.validation_rows > 0
    assert result.candidate_mae < result.baseline_mae
    assert result.promotion_eligible is True
    row=db.one('SELECT * FROM model_versions WHERE model_id=?',(result.model_id,))
    assert row['status'] == 'candidate'

    registry=ModelRegistry(db)
    registry.promote(result.model_id,approved_by='operator')
    model=registry.active_model()
    assert isinstance(model,LearnedFootballModel)
    prediction=model.predict({'team_strength_home':.8,'team_strength_away':0,'qb_home':.3,'qb_away':0,'home_field':1.0})
    assert prediction.expected_margin > 0


def test_promoted_model_is_used_by_week_workflow(tmp_path: Path):
    from odin_nfl.workflow import run_demo_week
    db=build_learning_history(tmp_path)
    result=CandidateTrainer(db,min_samples=20,min_mae_improvement=0.05).train_margin_candidate(iterations=1200)
    ModelRegistry(db).promote(result.model_id,approved_by='operator')
    run_demo_week(db,tmp_path/'reports',week=3)
    versions={r['model_version'] for r in db.all("SELECT model_version FROM core_forecasts WHERE game_id LIKE 'demo-w3-%'")}
    assert versions == {result.version}
