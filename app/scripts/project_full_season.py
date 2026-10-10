#!/usr/bin/env python3
"""ODIN 2026 futures research simulation. No bookmaker prices or invented results.

Uses actual ESPN 2026 season schedule and finals, the *active* ODIN model,
and existing game-feature snapshots on Ichabod. Future context is held fixed;
NFL's full multi-level playoff tiebreaker is approximated and disclosed.
"""
from __future__ import annotations
import argparse, collections, datetime as dt, hashlib, json, math, random, sqlite3, sys, time, urllib.request
from dataclasses import fields
from pathlib import Path

ROOT=Path.home()/".local/share/odin-lineforge-nfl"
TEAMS={
 "AFC East":("BUF","MIA","NE","NYJ"),"AFC North":("BAL","CIN","CLE","PIT"),
 "AFC South":("HOU","IND","JAX","TEN"),"AFC West":("DEN","KC","LAC","LV"),
 "NFC East":("DAL","NYG","PHI","WAS"),"NFC North":("CHI","DET","GB","MIN"),
 "NFC South":("ATL","CAR","NO","TB"),"NFC West":("ARI","LA","SF","SEA"),
}
CONFERENCES={"AFC":tuple(x for div,t in TEAMS.items() if div.startswith("AFC") for x in t),
             "NFC":tuple(x for div,t in TEAMS.items() if div.startswith("NFC") for x in t)}
CONFERENCE={team:div.split()[0] for div,teams in TEAMS.items() for team in teams}
DIVISION={team:div for div,teams in TEAMS.items() for team in teams}
ALL=tuple(sorted(CONFERENCE))
INDEX={team:i for i,team in enumerate(ALL)}
def canonical(value):
    return {"LAR":"LA","JAC":"JAX","WSH":"WAS"}.get(str(value).upper(),str(value).upper())
def iso_time(value):
    return dt.datetime.fromisoformat(str(value).replace("Z","+00:00")).astimezone(dt.timezone.utc)
def sha(data):
    return hashlib.sha256(data).hexdigest()
def json_canonical(data):
    return json.dumps(data,sort_keys=True,separators=(",",":"),allow_nan=False)

def load_schedule(path, now):
    raw=path.read_bytes()
    archive=json.loads(raw)
    records=[]
    for sheet in archive["weekly"]:
        week=int(sheet["week"])
        for event in sheet["events"]:
            cmp=event["competitions"][0]
            teams={side["homeAway"]:side for side in cmp["competitors"]}
            home=canonical(teams["home"]["team"]["abbreviation"])
            away=canonical(teams["away"]["team"]["abbreviation"])
            status=event["status"]["type"]["name"]
            kickoff=iso_time(event["date"])
            if status=="STATUS_FINAL" and kickoff>now:
                raise RuntimeError("ESPN has a final from the future")
            records.append({"week":week,"game_id":str(event["id"]),"home":home,"away":away,
                            "kickoff":kickoff,"status":status,
                            "home_score":teams["home"].get("score"),"away_score":teams["away"].get("score")})
    assert len(records)==272 and len(set(x["game_id"] for x in records))==272
    for t in ALL:
        assert sum(t in (g["home"],g["away"]) for g in records)==17,t
    assert len({g["week"] for g in records})==18
    assert all(x["home"] in INDEX and x["away"] in INDEX for x in records)
    if any(g["kickoff"]+dt.timedelta(hours=6)<now and g["status"]!="STATUS_FINAL" for g in records):
        raise RuntimeError("A completed regular-season game is unverified; projection withheld")
    return sorted(records,key=lambda x:(x["week"],x["kickoff"],x["game_id"])),sha(raw)

def load_states(con, now, current_week, directional_states):
    from odin_nfl.feature_builder import TeamState
    all_rows=con.execute(
      "SELECT g.home_team,g.away_team,fs.values_json,fs.observed_at,g.week "
      "FROM feature_snapshots fs JOIN games g ON fs.game_id=g.game_id "
      "JOIN game_metadata gm ON gm.game_id=g.game_id "
      "WHERE g.season=2026 AND gm.season_type='REG' AND g.week<=? "
      "ORDER BY fs.observed_at DESC", (int(current_week),)
    ).fetchall()
    states={}; origins={}; fields_to_use={x.name for x in fields(TeamState)}
    for row in all_rows:
        when=iso_time(row["observed_at"])
        if when>now:continue
        vals=json.loads(row["values_json"])
        for position in ("home","away"):
            team=str(row[position+"_team"])
            if team in states:continue
            kwargs={}
            for name in fields_to_use:
                key=f"{name}_{position}"
                if key in vals:kwargs[name]=float(vals[key])
            if "pressure_rate" in fields_to_use:
                # the original builder encodes the opponent's pressure in
                # pressure_matchup_* when line-continuity is unavailable
                other_position="away" if position=="home" else "home"
                pressure=vals.get(f"pressure_matchup_{other_position}")
                if pressure is not None and "ol_continuity" not in kwargs:
                    kwargs["pressure_rate"]=max(-1.5,min(1.5,-float(pressure)))
            if team not in directional_states:
                raise RuntimeError("Missing authoritative directional pace state: "+team)
            # 'pace' and 'explosive_scoring' in matchup snapshots are
            # TWO-TEAM averages, not directional team inputs.
            kwargs["pace"]=float(directional_states[team].pace)
            kwargs.setdefault("explosive_rate",float(directional_states[team].explosive_rate))
            states[team]=TeamState(**kwargs)
            origins[team]={"snapshot_week":int(row["week"]),"observed_at":row["observed_at"],
                           "game":str(row["away_team"])+"@"+str(row["home_team"])}
        if len(states)==32:break
    if set(states)!=set(ALL):
        raise RuntimeError("Missing current team-state evidence: "+str(set(ALL)-set(states)))
    return states,origins

def model_probabilities(con, model, schedule, states, report, now, draws=5000):
    from odin_nfl.domain import Game
    from odin_nfl.feature_builder import PregameFeatureBuilder,GameContext
    from odin_nfl.live import travel_context_for_game
    from odin_nfl.simulation import simulate_score_distribution
    model_version=str(report.get("model_version") or "")
    if model_version!=getattr(model,"version",""):
        # AdaptiveFootballModel exposes self.version as composed CORE+learning
        raise RuntimeError("Live Week 5 report is not using active model "+str(model.version))
    builder=PregameFeatureBuilder()
    cache={}
    for g in schedule:
        if g["status"]=="STATUS_FINAL":continue
        hi=INDEX[g["home"]];ai=INDEX[g["away"]]
        # nflverse/ESPN use LA for Rams; travel bases use LAR.
        home_travel="LAR" if g["home"]=="LA" else g["home"]
        away_travel="LAR" if g["away"]=="LA" else g["away"]
        context=travel_context_for_game(home_travel,away_travel)
        ctx=GameContext(home_field=1.0,home_rest=7.0,away_rest=7.0,
                        home_travel_miles=context["home_travel_miles"],
                        away_travel_miles=context["away_travel_miles"],
                        time_zones_crossed=context["time_zones_crossed"])
        gm=Game("future:"+g["game_id"],g["week"],2026,g["kickoff"].isoformat(),g["home"],g["away"],"")
        snap=builder.build(gm,now.isoformat(),states[g["home"]],states[g["away"]],ctx,
                           ["2026_10_08_active_team_state_fixed_future_context"])
        pred=model.predict(snap.values)
        seed=100000+int(g["game_id"])%9999
        mc=simulate_score_distribution(pred,simulations=draws,seed=seed)
        home_p=float(mc.home_win_probability)
        tie_p=float(mc.push_probability)
        cache[g["game_id"]]={"home_win_probability":home_p,"tie_probability":tie_p,
                              "source":"active_core_same_score_distribution_projected_context",
                              "structural_margin":float(pred.expected_margin),
                              "simulation_draws":draws}
    # For the current Week 5, prefer the *genuinely published 250k-draw*
    # predictions, which include short-horizon news/injury/weather and odds.
    published={x["game_id"]:x for x in report.get("games",[])}
    picks={x["game_id"]:x for x in report.get("model_picks",[])}
    for g in schedule:
        if g["status"]=="STATUS_FINAL" or g["week"]!=int(report["week"]):continue
        key=f"2026_{g['week']:02d}_{g['away']}_{g['home']}"
        game=published.get(key);pick=picks.get(key)
        if game is None or pick is None:raise RuntimeError("Published current-week missing "+key)
        if g["kickoff"] <= iso_time(report["generated_at_utc"]):raise RuntimeError("Current published game started before report "+key)
        pc=float(game["home_win_probability"]);push=float(pick.get("push_probability",0.0))
        if not 0<=pc<=1 or not 0<=push<=1 or pc+push>1.01:
            raise RuntimeError("Invalid weekly model probability "+key)
        cache[g["game_id"]]={"home_win_probability":pc,"tie_probability":push,
                              "source":"existing_250000_draw_published_week5",
                              "simulation_draws":int(report["simulations_per_game"])}
    # Enumerate every possible playoff pairing using ODIN's active model and
    # explicit playoff/neutral field context. No alternate mathematical engine.
    for home in ALL:
        for away in ALL:
            if home==away:continue
            for neutral in (False,True):
                travel=travel_context_for_game(home,away)
                ctx=GameContext(home_field=0.0 if neutral else 1.0,
                                home_travel_miles=0 if neutral else travel["home_travel_miles"],
                                away_travel_miles=0 if neutral else travel["away_travel_miles"],
                                time_zones_crossed=0 if neutral else travel["time_zones_crossed"])
                gm=Game("postseason:"+home+away,19,2026,now.isoformat(),home,away,"")
                snap=builder.build(gm,now.isoformat(),states[home],states[away],ctx,
                                   ["2026_10_08_active_model_playoff_context"])
                pred=model.predict(snap.values)
                # Core winner confidence; standard regulation ties are removed
                # conditional on playoff overtime eventually resolving the game.
                p=float(pred.home_win_probability)
                cache[(home,away,neutral)]=min(.999999,max(.000001,p))
    return cache

def sim(schedule,probs,n_sims,seed,states):
    rand=random.Random(seed)
    all_teams=ALL
    div_indices={d:tuple(INDEX[x] for x in names) for d,names in TEAMS.items()}
    conf_indices={c:tuple(INDEX[x] for x in names) for c,names in CONFERENCES.items()}
    division={INDEX[t]:DIVISION[t] for t in ALL}
    conference={INDEX[t]:CONFERENCE[t] for t in ALL}
    prior=[0]*32;conprior=[0]*32;divprior=[0]*32
    games=[]
    for g in schedule:
        h,a=INDEX[g["home"]],INDEX[g["away"]]
        is_con=conference[h]==conference[a];is_div=division[h]==division[a]
        if g["status"]=="STATUS_FINAL":
            home_s=int(g["home_score"]);away_s=int(g["away_score"])
            if home_s==away_s:
                prior[h]+=1;prior[a]+=1
                if is_con:conprior[h]+=1;conprior[a]+=1
                if is_div:divprior[h]+=1;divprior[a]+=1
            else:
                win=h if home_s>away_s else a
                prior[win]+=2
                if is_con:conprior[win]+=2
                if is_div:divprior[win]+=2
        else:
            q=probs[g["game_id"]]
            games.append((h,a,float(q["home_win_probability"]),float(q["tie_probability"]),is_con,is_div))
    assert len(games)==sum(x["status"]!="STATUS_FINAL" for x in schedule),("future games",len(games))
    counts=[0]*32;afc_counts=[0]*32;nfc_counts=[0]*32
    made_playoffs=[0]*32
    matchup=collections.Counter()
    strength=[states[t].team_strength for t in all_teams]
    playoff_probs={}
    for home in range(32):
        for away in range(32):
            if home==away:continue
            playoff_probs[home,away,False]=probs[all_teams[home],all_teams[away],False]
            playoff_probs[home,away,True]=probs[all_teams[home],all_teams[away],True]
    def playoff(home,away,neutral=False):
        if neutral:
            # Neutral-site AFC-first ordering must not act like a hidden
            # home advantage. Average both label orientations explicitly.
            win=(playoff_probs[home,away,True]+1.0-playoff_probs[away,home,True])/2.0
        else:
            win=playoff_probs[home,away,False]
        return home if rand.random()<win else away
    start=time.monotonic()
    for iteration in range(n_sims):
        wins=prior.copy(); cw=conprior.copy();dw=divprior.copy()
        for h,a,p,t,isc,isd in games:
            u=rand.random()
            if u<p:win=h
            elif u<p+t:
                wins[h]+=1;wins[a]+=1
                if isc:cw[h]+=1;cw[a]+=1
                if isd:dw[h]+=1;dw[a]+=1
                continue
            else:win=a
            wins[win]+=2
            if isc:cw[win]+=2
            if isd:dw[win]+=2
        seeds={}
        for conf in ("AFC","NFC"):
            winners=[]
            for div,names in div_indices.items():
                if not div.startswith(conf):continue
                winner=max(names,key=lambda t:(wins[t],dw[t],cw[t],strength[t]))
                winners.append(winner)
            winners.sort(key=lambda t:(wins[t],cw[t],dw[t],strength[t]),reverse=True)
            remaining=(t for t in conf_indices[conf] if t not in winners)
            wild=sorted(remaining,key=lambda t:(wins[t],cw[t],dw[t],strength[t]),reverse=True)[:3]
            seeds[conf]=winners+wild
            for t in seeds[conf]:made_playoffs[t]+=1
        champs={}
        for conf in ("AFC","NFC"):
            order=seeds[conf]
            wildcard=[playoff(order[1],order[6]),playoff(order[2],order[5]),playoff(order[3],order[4])]
            # higher seed meets the lowest-seeded remaining team
            ranks={t:i for i,t in enumerate(order)}
            lowest=max(wildcard,key=lambda t:ranks[t])
            other=[t for t in wildcard if t!=lowest]
            divisional_1=playoff(order[0],lowest)
            higher=min(other,key=lambda t:ranks[t])
            lower=max(other,key=lambda t:ranks[t])
            divisional_2=playoff(higher,lower)
            finalists=[divisional_1,divisional_2]
            hi=min(finalists,key=lambda t:ranks[t])
            lo=max(finalists,key=lambda t:ranks[t])
            champs[conf]=playoff(hi,lo)
        afc=champs["AFC"];nfc=champs["NFC"]
        afc_counts[afc]+=1;nfc_counts[nfc]+=1
        super_winner=playoff(afc,nfc,neutral=True)
        counts[super_winner]+=1
        matchup[all_teams[afc]+" vs "+all_teams[nfc]]+=1
        if n_sims>=100000 and (iteration+1)%100000==0:
            print("SIM_PROGRESS",iteration+1,"OF",n_sims,"SECONDS",round(time.monotonic()-start,1),flush=True)
    assert sum(counts)==n_sims
    return {
      "total_simulations":n_sims,"elapsed_seconds":round(time.monotonic()-start,2),
      "champion_probability":{team:counts[i]/n_sims for i,team in enumerate(all_teams)},
      "afc_champion_probability":{team:afc_counts[i]/n_sims for i,team in enumerate(all_teams) if conference[i]=="AFC"},
      "nfc_champion_probability":{team:nfc_counts[i]/n_sims for i,team in enumerate(all_teams) if conference[i]=="NFC"},
      "playoffs_probability":{team:made_playoffs[i]/n_sims for i,team in enumerate(all_teams)},
      "matchup_probability":{label:count/n_sims for label,count in matchup.most_common(16)},
      "seeding_tiebreakers":"approximate: win points; division/conference points; fixed team strength; NOT complete NFL official tiebreakers",
      "weather_and_injuries_future":"held neutral/unknown beyond currently published week",
    }

def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,default=ROOT)
    parser.add_argument("--schedule",type=Path)
    parser.add_argument("--fetch-current-schedule",action="store_true")
    parser.add_argument("--simulations",type=int,default=500000)
    parser.add_argument("--draws-per-future-game",type=int,default=2500)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--seed",type=int,default=20261008)
    ns=parser.parse_args(argv)
    if not 1<=ns.simulations<=5000000:raise ValueError("simulation count")
    if not 500<=ns.draws_per_future_game<=50000:raise ValueError("score simulation count")
    start=dt.datetime.now(dt.timezone.utc)
    if ns.fetch_current_schedule:
        source_rows=[]
        for week in range(1,19):
            url=(f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?"
                 f"dates=2026&seasontype=2&week={week}")
            req=urllib.request.Request(url,headers={"User-Agent":"ODIN-Season-Research/1.0"})
            with urllib.request.urlopen(req,timeout=35) as response:
                data=json.load(response)
            source_rows.append({"week":week,"events":data.get("events",[])})
        raw={"retrieved_at_utc":start.isoformat(),"provider":"ESPN public NFL 2026 scoreboard",
             "weekly":source_rows}
        ns.schedule=ns.root/"data"/"reports"/"source-2026-regular-season.json"
        ns.schedule.parent.mkdir(parents=True,exist_ok=True)
        staged=ns.schedule.with_suffix(".json.tmp")
        try:
            staged.write_text(json_canonical(raw),encoding="utf-8")
            staged.replace(ns.schedule)
        finally:
            if staged.exists():staged.unlink()
    if ns.schedule is None:
        raise ValueError("Must supply --schedule or --fetch-current-schedule")
    schedule,source_sha=load_schedule(ns.schedule,start)
    root=ns.root
    db=root/"data/odin_nfl.sqlite3"
    sys.path.insert(0,str(root.parent/"app/src"))
    from odin_nfl.db import Database
    from odin_nfl.learning import ModelRegistry
    con=sqlite3.connect(f"file:{db}?mode=ro",uri=True)
    con.row_factory=sqlite3.Row
    settled={(int(x["week"]),str(x["home_team"]),str(x["away_team"])):(int(x["actual_home"]),int(x["actual_away"]))
          for x in con.execute(
            "SELECT g.week,g.home_team,g.away_team,s.actual_home,s.actual_away FROM games g "
            "JOIN game_metadata gm ON gm.game_id=g.game_id "
            "JOIN settlements s ON s.game_id=g.game_id "
            "AND s.revision=(SELECT MAX(s2.revision) FROM settlements s2 "
            "WHERE s2.game_id=g.game_id) "
            "WHERE g.season=2026 AND gm.season_type='REG'"
          )}
    verified_finals=0
    verified_keys=set()
    for g in schedule:
        if g["status"]!="STATUS_FINAL":continue
        k=g["week"],g["home"],g["away"]
        espn_s=(int(g["home_score"]),int(g["away_score"]))
        if settled.get(k)!=espn_s:
            raise RuntimeError("Cannot run futures on unverified actual result "+str((k,espn_s,settled.get(k))))
        verified_finals+=1
        verified_keys.add(k)
    unchecked=set(settled)-verified_keys
    if unchecked:
        raise RuntimeError("Unmatched ODIN settlements cannot be counted as ESPN-verified: "+str(sorted(unchecked)[:4]))
    publication=json.loads((root/"data/reports/current-published.json").read_text())
    if int(publication.get("season",0))!=2026 or publication.get("season_type")!="REG":
        raise RuntimeError("Published season is not 2026 REG")
    report_path=Path(str(publication["report_json"])).resolve()
    if report_path.parent!=(root/"data/reports").resolve():
        raise RuntimeError("Guarded report outside canonical ODIN reports directory")
    report=json.loads(report_path.read_text())

    active=ModelRegistry(Database(db)).active_model()
    assert getattr(active,"version","") == report["model_version"],"Week 5 model no longer active; rerun Week 5 first"
    if iso_time(report["generated_at_utc"])>start:raise RuntimeError("Future-dated weekly publication")
    from odin_nfl.offline_cache import LocalFootballCache
    cache_path=root/"data"/"offline-cache"/"team-states-2026.json"
    cached=json.loads(cache_path.read_text(encoding="utf-8"))
    state_stamp=iso_time(cached["generated_at_utc"])
    if state_stamp>iso_time(report["generated_at_utc"]):
        raise RuntimeError("Directional team state cache was created after the published model forecast")
    raw_directional,personnel,coverage=LocalFootballCache(cache_path.parent).load_team_states(2026)
    directional={}
    for name,state in sorted(raw_directional.items()):
        team=canonical(name)
        previous=directional.get(team)
        if previous is not None and previous!=state:
            raise RuntimeError("Conflicting NFL team aliases in directional source: "+team)
        directional[team]=state
    # The cache legitimately includes alias pairs (LA/LAR, JAC/JAX,
    # WAS/WSH). Identical duplicate states are one canonical club.
    if set(directional)!=set(ALL):
        raise RuntimeError("Incomplete ODIN team directional state source")
    states,origins=load_states(con,start,int(publication["week"]),directional)
    for origin in origins.values():
        origin["directional_pace_source"]="ODIN_CACHED_TEAM_STATE_2026"
    directional_cache_sha256=sha(cache_path.read_bytes())
    print("PREPARED","MODEL",active.version,"ESPN_GAMES",len(schedule),"FINALS",sum(x["status"]=="STATUS_FINAL" for x in schedule),flush=True)
    probs=model_probabilities(con,active,schedule,states,report,start,draws=ns.draws_per_future_game)
    result=sim(schedule,probs,ns.simulations,ns.seed,states)
    top=sorted(result["champion_probability"].items(),key=lambda x:x[1],reverse=True)
    out={
      "created_at_utc":start.isoformat(),"season":2026,"projection_kind":"RESEARCH_PROBABILITY_NOT_BETTING_GRADE",
      "active_odin_model":active.version,"published_report":report_path.name,
      "published_report_week":int(publication["week"]),
      "published_report_generated_at":report["generated_at_utc"],
      "published_report_sha256":sha(report_path.read_bytes()),
      "published_week5_sha256":sha(report_path.read_bytes()),"espn_schedule_sha256":source_sha,
      "source_schedule_verified_count":len(schedule),
      "espn_final_scores_crosschecked_with_odin":verified_finals,
      "future_regular_games":sum(x["status"]!="STATUS_FINAL" for x in schedule),"team_snapshots":origins,
      "directional_team_state_sha256":directional_cache_sha256,
      "future_game_win_probability_model":"ODIN active core model + original calibrated score distribution",
      "draws_per_unplayed_game":ns.draws_per_future_game,
      "current_week_uses_existing_odin_simulation_draws":report.get("simulations_per_game"),
      "seed":ns.seed,"top_contenders":[{"team":t,"champion_probability":p} for t,p in top],
      "simulations":result,
      "limitations":[
        "RESEARCH ONLY: do not advertise as proven sportsbook-value pricing",
        "NFL tiebreakers simplified; exact head-to-head/common-opponent/strength-of-victory rules not modeled",
        "Future weather, injuries, roster changes and dynamic form not forecast; current team strengths held fixed",
        "Current-week probabilities come from published 250k ODIN game simulations; future-week odds are independently generated using the SAME active ODIN model",
        "Playoffs use ODIN active structural victory probability and conditional-overtime resolution",
        "No sportsbook championship-future odds or executability verification",
        "Historical 2026 Week 1 report contains a September 15 model ID with July 28 timestamp; it is not valid proof of a pregame bet",
        "Model uncertainty greatly exceeds Monte Carlo sampling error",
      ],
    }
    ns.output.parent.mkdir(parents=True,exist_ok=True)
    temporary=ns.output.with_suffix(ns.output.suffix+".tmp")
    try:
        temporary.write_text(json.dumps(out,indent=2,sort_keys=True),encoding="utf-8")
        temporary.replace(ns.output)
    finally:
        if temporary.exists():temporary.unlink()
    print("COMPLETE",ns.output,"SIMULATIONS",ns.simulations,"DURATION",result["elapsed_seconds"],"TOP",top[:10],flush=True)
if __name__=="__main__":main()

