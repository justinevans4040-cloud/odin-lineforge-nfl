"""Week-scoped individual personnel availability for ODIN, offense and defense.

No player gets an injury penalty unless a source reports an actual limitation.
Snap share, depth rank, and individual production scale severity; all 22 starters
and high-usage rotational players are included in the underlying roster.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from typing import Any, Mapping


DEFENSE = {"CB","S","FS","SS","DB","LB","MLB","ILB","OLB","DE","EDGE","DT","NT","DL"}
OFFENSE = {"QB","RB","FB","WR","TE","C","G","OG","T","OT","LT","RT","OL"}
SPECIAL = {"K","P","LS"}


def team_code(team: object) -> str:
    value = str(team or "").upper().strip()
    return {"LA":"LAR", "WSH":"WAS", "JAC":"JAX"}.get(value,value)


def key(value: object) -> str:
    value = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\b(jr|sr|ii|iii|iv)\b", "", value))


def safe(value: Any) -> float:
    try:
        v = float(value)
        return v if math.isfinite(v) else 0.0
    except (TypeError, ValueError):
        return 0.0


def assess_players(*, report_rows, snaps, stats, depth, target_week: int,
                   penalty_fn, season: int = 2026,
                   advanced_defense=(), fantasy_opportunity=()) -> dict[str, Any]:
    """Generate matchup-ready team losses and evidence for all active player roles.

    PBP, snaps, and player statistics include only prior weeks. The upcoming
    report's injury statuses may be current, but post-kickoff stats cannot enter.
    """
    target_week = int(target_week)
    def valid(record):
        return (int(safe(record.get("season")) or season) == season and
                0 < int(safe(record.get("week"))) < target_week)
    historical_snaps = [r for r in snaps if valid(r)]
    recent_weeks = sorted({int(safe(r.get("week"))) for r in historical_snaps})[-3:]
    recent = [r for r in historical_snaps if int(safe(r.get("week"))) in recent_weeks]
    historic_stats = [r for r in stats if valid(r)]
    all_depth = [r for r in depth if r.get("team") and r.get("player_name")]
    latest_depth = {}
    for r in all_depth:
        team = team_code(r.get("team"))
        latest_depth[team] = max(latest_depth.get(team, ""), str(r.get("dt") or ""))
    players = {}
    pfr_identifiers = {}
    def get(team, name, pfr_id=None):
        team = team_code(team)
        name = str(name or "").strip()
        identity = (team, key(name))
        if not team or not identity[1]: return None
        # Stable PFR IDs bridge full names, suffixes, and nicknames such as
        # "Patrick Surtain" / "Pat Surtain". Never use cross-team name joins.
        ident_key=(team,str(pfr_id or '').strip())
        if ident_key[1] and ident_key in pfr_identifiers:
            identity=pfr_identifiers[ident_key]
        elif identity not in players:
            parts=str(name or '').strip().split()
            if len(parts)>=2:
                first, last=key(parts[0]),key(parts[-1])
                if last in {'ii','iii','iv','jr','sr'} and len(parts)>=3:
                    last=key(parts[-2])
                matches=[
                    k for k,v in players.items() if k[0]==team and
                    len(str(v['name']).split())>=2 and
                    key(str(v['name']).split()[-1])==last and
                    (key(str(v['name']).split()[0]).startswith(first[:3]) or
                     first.startswith(key(str(v['name']).split()[0])[:3]))
                ]
                if len(matches)==1:identity=matches[0]
        if ident_key[1]:pfr_identifiers[ident_key]=identity
        if identity not in players:
            players[identity] = {"team":team,"name":name,"position":"",
                                 "snap_offense":[],"snap_defense":[],
                                 "depth_starter":False,"usage":0.0,
                                 "pressure":0.0,"coverage":0.0,"pfr_pressure":0.0,
                                 "pfr_targets":0.0,"pfr_yards":0.0,
                                 "fantasy_opportunity":0.0,
                                 "injury_impact":0.0,"reported":False,"status":"",
                                 "role":"other"}
        return players[identity]
    for r in recent:
        p = get(r.get("team"),r.get("player"),r.get("pfr_player_id"))
        if p is None:continue
        p["position"] = str(r.get("position") or p["position"]).upper()
        p["snap_offense"].append(max(0.0,min(1.0,safe(r.get("offense_pct")))))
        p["snap_defense"].append(max(0.0,min(1.0,safe(r.get("defense_pct")))))
    for r in all_depth:
        team = team_code(r.get("team"))
        if str(r.get("dt") or "") != latest_depth.get(team):continue
        p = get(team,r.get("player_name"))
        if p is None:continue
        pos = str(r.get("pos_abb") or "").upper()
        if pos:p["position"] = p["position"] or pos
        if safe(r.get("pos_rank")) == 1:p["depth_starter"] = True
    for r in historic_stats:
        p = get(r.get("team"),r.get("player_display_name") or r.get("player_name"))
        if p is None:continue
        pos = str(r.get("position") or "").upper()
        if pos and not p["position"]:p["position"] = pos
        p["usage"] += max(0.0,safe(r.get("targets"))) + max(0.0,safe(r.get("carries")))
        p["pressure"] += max(0.0,safe(r.get("def_sacks")))*2.5 + max(0.0,safe(r.get("def_qb_hits")))
        p["coverage"] += max(0.0,safe(r.get("def_pass_defended"))) + 1.8*max(0.0,safe(r.get("def_interceptions")))
    # Defensive scouting: individual rush pressures, targets, and yards
    # allowed. Only completed prior weeks, never the forecast's target week.
    for r in advanced_defense or ():
        if not valid(r):continue
        p=get(r.get('team'),r.get('pfr_player_name'),r.get('pfr_player_id'))
        if p is None:continue
        p['pfr_pressure']+=max(0.0,safe(r.get('def_pressures')))
        p['pfr_targets']+=max(0.0,safe(r.get('def_targets')))
        p['pfr_yards']+=max(0.0,safe(r.get('def_yards_allowed')))
    # Fantasy opportunity: expected points are based on actual *past*
    # carries, routes and targets; not today's betting lines or projections.
    for r in fantasy_opportunity or ():
        if not valid(r):continue
        p=get(r.get('posteam'),r.get('full_name'))
        if p is None:continue
        p['fantasy_opportunity']+=max(0.0,safe(r.get('total_fantasy_points_exp')))
    report = list(report_rows or [])
    for r in report:
        p = get(r.get("team"),r.get("player_name") or r.get("player"))
        if p is None: continue
        if r.get("position"):p["position"] = str(r["position"]).upper()
        p["reported"] = True
        p["status"] = str(r.get("report_status") or r.get("practice_status") or "")
        p["_report"] = r
    team_buckets = defaultdict(lambda:{"offense":0.0,"defense":0.0,"special":0.0,
                                       "coverage":0.0,"pressure":0.0,"run":0.0,
                                       "roster_size":0,"starters_seen":0,
                                       "starters_reported":0,"affected_starters":0,
                                       "affected_players":0})
    audit=[]
    for (team,_), p in sorted(players.items()):
        s_o=max(p["snap_offense"][-3:],default=0.0)
        s_d=max(p["snap_defense"][-3:],default=0.0)
        snap=max(s_o,s_d)
        starter=p["depth_starter"] or snap>=0.65
        pos=p["position"]
        side=("defense" if pos in DEFENSE or (s_d>s_o and s_d>0) else
              "offense" if pos in OFFENSE or s_o>0 else
              "special" if pos in SPECIAL else "other")
        t=team_buckets[team]
        t["roster_size"]+=1
        t["starters_seen"]+=int(starter)
        t["starters_reported"]+=int(starter and p["reported"])
        loss=0.0
        if p['pfr_pressure']>p['pressure']:
            p['pressure']=p['pfr_pressure']
        # Properly account for corners who limit both target frequency and
        # efficiency. Small target samples are shrunk toward neutral.
        if p['pfr_targets']>0:
            ypt=p['pfr_yards']/p['pfr_targets']
            suppression=max(0.0,min(1.0,(8.0-ypt)/8.0))
            reliability=p['pfr_targets']/(p['pfr_targets']+20.0)
            p['coverage']+=8.0*suppression*reliability
        if p["reported"]:
            baseline=float(penalty_fn(p["_report"]))
            participation=max(snap,0.8 if p["depth_starter"] else 0.0)
            multiplier=max(0.40,min(1.45,0.48+0.85*participation))
            # Individual workload/production modifies importance, with shrinkage
            # so one spectacular play cannot dominate an entire forecast.
            if pos in {"WR","RB","TE","QB"}:
                multiplier*=1.0+min(0.25,p["usage"]/(p["usage"]+110.0)*0.35)
                multiplier*=1.0+min(0.28,p["fantasy_opportunity"]/(p["fantasy_opportunity"]+35.0)*0.35)
            if pos in {"DE","EDGE","OLB","DT"}:
                multiplier*=1.0+min(0.30,p["pressure"]/(p["pressure"]+16.0)*0.45)
            if pos in {"CB","S","FS","SS"}:
                multiplier*=1.0+min(0.18,p["coverage"]/(p["coverage"]+10.0)*0.25)
            loss=min(0.0,baseline*multiplier)
            if loss < 0:
                t["affected_players"]+=1
                t["affected_starters"]+=int(starter)
                if side in {"offense","defense","special"}: t[side]+=loss
                if side=="defense":
                    category=("coverage" if pos in {"CB","S","SS","FS","DB"}
                              else "pressure" if pos in {"DE","EDGE","OLB"}
                              else "run")
                    t[category]+=loss
        if side!="other" and (starter or snap>=0.35 or p["reported"]):
            audit.append({"team":team,"player":p["name"],"position":pos,"role":side,
                          "starter":bool(starter),"snap_share":round(snap,3),
                          "depth_starter":p["depth_starter"],
                          "reported":p["reported"],"status":p["status"],
                          "injury_impact":round(loss,6),
                          "pressure_events":round(p["pressure"],2),
                          "coverage_events":round(p["coverage"],2),
                          "offensive_touches_targets":round(p["usage"],2),
                          "defensive_pressures":round(p["pfr_pressure"],2),
                          "defensive_targets":round(p["pfr_targets"],2),
                          "defensive_yards_allowed":round(p["pfr_yards"],2),
                          "expected_fantasy_opportunity":round(p["fantasy_opportunity"],2)})
    for item in team_buckets.values():
        for component in ("offense","defense","special","coverage","pressure","run"):
            item[component]=round(max(-1.0,item[component]),6)
    return {"team_impacts":dict(team_buckets),"players":audit,
            "prior_weeks":recent_weeks,"roster_players":len(players),
            "starter_players":sum(p["starters_seen"] for p in team_buckets.values()),
            "reported_starters":sum(p["starters_reported"] for p in team_buckets.values()),
            "affected_starters":sum(p["affected_starters"] for p in team_buckets.values())}
