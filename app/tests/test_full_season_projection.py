import importlib.util
from pathlib import Path
from odin_nfl.feature_builder import TeamState


def load_projection():
    path=Path(__file__).resolve().parents[1]/"scripts/project_full_season.py"
    spec=importlib.util.spec_from_file_location("odin_season_projection",path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_full_season_simulation_has_no_invented_playoff_outcomes():
    model=load_projection()
    teams=list(model.ALL)
    arranged=teams[:]
    games=[]
    for round_no in range(17):
        for i in range(16):
            home=arranged[i];away=arranged[31-i]
            number=len(games)
            complete=number<64
            games.append({"game_id":str(number),"week":round_no+1,
                          "home":home,"away":away,
                          "status":"STATUS_FINAL" if complete else "STATUS_SCHEDULED",
                          "home_score":"27" if complete else None,
                          "away_score":"21" if complete else None})
        arranged=[arranged[0],arranged[-1],*arranged[1:-1]]
    assert len(games)==272 and all(sum(t in (g["home"],g["away"]) for g in games)==17 for t in model.ALL)
    probabilities={
        g["game_id"]:{"home_win_probability":0.51,"tie_probability":0.009}
        for g in games if g["status"]!="STATUS_FINAL"
    }
    probabilities.update({
        (home,away,neutral):0.51
        for home in model.ALL for away in model.ALL if home!=away for neutral in (False,True)
    })
    states={t:TeamState() for t in model.ALL}
    first=model.sim(games,probabilities,500,20261008,states)
    second=model.sim(games,probabilities,500,20261008,states)
    assert first["champion_probability"]==second["champion_probability"]
    assert first["matchup_probability"]==second["matchup_probability"]
    assert sum(first["champion_probability"].values())==1.0
    assert sum(first["afc_champion_probability"].values())==1.0
    assert sum(first["nfc_champion_probability"].values())==1.0
    assert all(0<=p<=1 for p in first["matchup_probability"].values())
    assert first["total_simulations"]==500

