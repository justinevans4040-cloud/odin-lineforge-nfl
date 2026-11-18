"""Timestamp-auditable core forecast performance, independent of published wagers.

A core forecast can be genuinely made before kickoff even if a later generated
pick report is post-kickoff or has incorrect model-version chronology.
This measures the engine, NEVER the performance of published betting tickets.
"""
from __future__ import annotations

from collections import defaultdict
from .temporal import as_utc, is_pregame_forecast


def build_engine_scorecard(db, season: int = 2026) -> dict:
    """Grade last timestamp-valid pregame core forecast per recorded REG matchup."""
    season=int(season)
    # Ground the coverage denominator in ALL scheduled regular-season games.
    # Published tickets are not a sampling frame for engine evaluation.
    # Legacy untyped test records still require a winner publication.
    registered=db.all(
        """SELECT DISTINCT g.game_id,g.week,g.home_team,g.away_team,g.commence_time
        FROM games g LEFT JOIN game_metadata gm ON gm.game_id=g.game_id
        WHERE g.season=? AND (
            gm.season_type='REG'
            OR (gm.season_type IS NULL AND EXISTS (
                SELECT 1 FROM published_predictions p
                WHERE p.game_id=g.game_id AND p.season=g.season
                  AND p.week=g.week AND p.category='winner'
            ))
        )
        ORDER BY g.week,g.commence_time,g.game_id""",(season,),
    )
    relevant={str(x["game_id"]):x for x in registered}
    births={str(x["version"]):as_utc(str(x["created_at"]))
            for x in db.all("SELECT version,created_at FROM model_versions")}
    snapshots=db.all(
        """SELECT cf.game_id,cf.created_at,cf.model_version,
                  cf.home_win_probability,cf.forecast_id,fs.observed_at,
                  g.commence_time,g.season
        FROM core_forecasts cf
        JOIN feature_snapshots fs ON fs.feature_snapshot_id=cf.feature_snapshot_id
        JOIN games g ON g.game_id=cf.game_id
        WHERE g.season=?
        ORDER BY cf.created_at,cf.forecast_id""",(season,),
    )
    latest={}
    for row in snapshots:
        gid=str(row["game_id"])
        if gid not in relevant:
            continue
        if not is_pregame_forecast(
            row["commence_time"],row["created_at"],season,row["observed_at"]
        ):
            continue
        version=str(row["model_version"]).partition("+")[2]
        if version.startswith("adaptive-factors-") and (
            version not in births or births[version]>as_utc(str(row["created_at"]))
        ):
            continue
        try:
            p=float(row["home_win_probability"])
        except (ValueError,TypeError):
            continue
        if not 0.0<=p<=1.0:
            continue
        latest[gid]=row

    def fresh():
        return dict(wins=0,losses=0,pushes=0,pending=0,total=0)
    summary=fresh()
    weeks=defaultdict(lambda:dict(fresh(),games=[],missing_game_ids=[],
                                  eligible_core_forecasts=0,scheduled_games=0))
    for gid,game in relevant.items():
        w=weeks[int(game["week"])]
        w["scheduled_games"]+=1
        row=latest.get(gid)
        base=dict(game_id=gid,home=str(game["home_team"]),away=str(game["away_team"]),
                  kickoff_at=str(game["commence_time"]))
        if row is None:
            w["missing_game_ids"].append(gid)
            w["games"].append(dict(base,status="MISSING_PREGAME_FORECAST",
                                  grade=None,selection=None))
            continue
        w["eligible_core_forecasts"]+=1
        p=float(row["home_win_probability"])
        pick=game["home_team"] if p>=.5 else game["away_team"]
        settlement=db.one(
            """SELECT actual_home,actual_away FROM settlements
            WHERE game_id=? ORDER BY revision DESC LIMIT 1""",(gid,),
        )
        if settlement is None:
            grade="PENDING"
            winner=None
            final_home=final_away=None
        else:
            final_home=int(settlement["actual_home"])
            final_away=int(settlement["actual_away"])
            winner=(game["home_team"] if final_home>final_away
                    else game["away_team"] if final_away>final_home else None)
            grade=("PUSH" if winner is None else
                   "WIN" if winner==pick else "LOSS")
        key={"WIN":"wins","LOSS":"losses","PUSH":"pushes","PENDING":"pending"}[grade]
        summary[key]+=1;summary["total"]+=1
        w[key]+=1;w["total"]+=1
        w["games"].append(dict(base,status="TIMESTAMP_VERIFIED_PREGAME_CORE",
                              selection=pick,grade=grade,outcome=winner,
                              final_home=final_home,final_away=final_away,
                              home_win_probability=p,
                              forecast_created_at=str(row["created_at"]),
                              model_version=str(row["model_version"])))
    def finish(s):
        graded=s["wins"]+s["losses"]
        s["graded_count"]=graded
        s["win_percentage"]=round(100*s["wins"]/graded,2) if graded else None
        return s
    weekly=[]
    for week,w in sorted(weeks.items()):
        w["season"]=season
        w["week"]=week
        w["missing_eligible_forecasts"]=w["scheduled_games"]-w["eligible_core_forecasts"]
        weekly.append(finish(w))
    finish(summary)
    return dict(
        source="timestamp_verified_core_forecasts",
        accuracy_kind="ENGINE_FORECAST_NOT_PUBLISHED_BETS",
        season=season,
        weekly=weekly,
        core_forecast_count=summary["total"],
        scheduled_game_count=len(relevant),
        missing_eligible_forecasts=len(relevant)-summary["total"],
        no_verified_placed_bets=True,
        total_wins=summary["wins"],total_losses=summary["losses"],
        total_pushes=summary["pushes"],total_pending=summary["pending"],
        overall_win_percentage=summary["win_percentage"],
    )
