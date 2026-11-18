"""ODIN persistent champion/challenger: alter weights, freeze picks, grade after games."""
from __future__ import annotations
import fcntl, json, math, os, statistics, uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from .learning import CandidateTrainer, ModelRegistry
from .models import AdaptiveFootballModel, margin_factor_signals, total_factor_signals
from .domain import canonical_json, sha256_json
from .temporal import is_pregame_forecast, as_utc
from .sim_probability import from_margin_total, variance_multiplier

FACTORS = [
 ("margin","qb"),("margin","recent_form"),("margin","injury"),
 ("margin","defense"),("margin","offense"),("margin","team_strength"),
 ("margin","pressure_matchup"),("margin","news_availability"),
 ("margin","defensive_personnel"),("margin","coaching"),
 ("total","pace"),("total","weather_scoring"),("total","injury_sum"),
 ("total","defense_sum"),("total","offense_sum"),("total","defensive_injury_sum"),
]
DELTAS=(-1.0,-0.5,-0.25,0.25,0.5,1.0)
def stamp():
 return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00","Z")

def variant(model,t):
 a=dict(base_version=model.base_version,
        margin_means=dict(model.margin_means),margin_scales=dict(model.margin_scales),
        margin_corrections=dict(model.margin_corrections),
        margin_intercept=model.margin_intercept,margin_alpha=model.margin_alpha,
        total_means=dict(model.total_means),total_scales=dict(model.total_scales),
        total_corrections=dict(model.total_corrections),
        total_intercept=model.total_intercept,total_alpha=model.total_alpha,
        factor_memory=dict(model.factor_memory))
 if getattr(model,"signal_clip",None) is not None:a["signal_clip"]=model.signal_clip
 g=t["dimension"]; name=t["feature"]
 if a[g+"_alpha"]<=0:raise ValueError("inactive adaptive channel")
 means=a[g+"_means"]; scales=a[g+"_scales"]; cs=a[g+"_corrections"]
 alpha=a[g+"_alpha"]; delta=float(t["delta"])
 new_mean=float(t["mean"]); new_scale=float(t["scale"])
 if name in means and name in scales:
  prior_mean=means[name];prior_scale=scales[name]
  cs[name]=cs.get(name,0.0)+(delta/alpha)*prior_scale/new_scale
  a[g+"_intercept"]+=(delta/alpha)*(prior_mean-new_mean)/new_scale
 else:
  means[name]=new_mean;scales[name]=new_scale
  cs[name]=cs.get(name,0.0)+delta/alpha
 return a

def contender(model,t,db=None):
 if t.get("kind")=="full_adaptive":
  if db is None:raise RuntimeError("full adaptive challenger requires the model registry")
  row=db.one("SELECT * FROM model_versions WHERE model_id=? AND model_type='adaptive_factor'",
             (t["candidate_id"],))
  if not row or str(row["version"])!=t["version"]:
   raise RuntimeError("prospective adaptive candidate has changed")
  artifact=json.loads(row["artifact_json"])
  if sha256_json(artifact)!=t["candidate_hash"]:
   raise RuntimeError("prospective candidate artifact changed after trial started")
  return AdaptiveFootballModel(learning_version=t["version"],**artifact)
 return AdaptiveFootballModel(learning_version=t["version"],**variant(model,t))


def full_factor_candidate(db, champion, history):
 """Prefer independently fitted full-factor weights when historically viable."""
 seen={x.get("strategy") for x in history if x.get("champion_hash")==champion.model_hash}
 active=db.one("SELECT created_at FROM model_versions WHERE model_type='adaptive_factor' AND status='active' ORDER BY created_at DESC LIMIT 1")
 if not active:return None
 rows=db.all("SELECT * FROM model_versions WHERE model_type='adaptive_factor' AND status='candidate' ORDER BY created_at DESC LIMIT 30")
 for row in rows:
  if as_utc(str(row["created_at"]))<=as_utc(str(active["created_at"])):continue
  try:
   metrics=json.loads(row["metrics_json"] or "{}")
   artifact=json.loads(row["artifact_json"])
   fp=str(metrics["training_fingerprint"])
   if (metrics.get("validation_method") not in ("expanding_walkforward_interpretable_factor_residual_v2","expanding_walkforward_interpretable_factor_residual_v3_simprob")
       or float(metrics["adaptive_margin_mae"])>float(metrics["baseline_margin_mae"])
       or float(metrics["adaptive_total_mae"])>float(metrics["baseline_total_mae"])
       or float(metrics["adaptive_brier"])>float(metrics["baseline_brier"])+0.005
       or int(row["training_rows"])<200):
    continue
   version=str(row["version"])
   alternative=AdaptiveFootballModel(learning_version=version,**artifact)
   if alternative.model_hash==champion.model_hash:continue
  except (KeyError,ValueError,TypeError):
   continue
  label="full_adaptive:"+fp
  if label in seen:continue
  return dict(kind="full_adaptive",strategy=label,
              version=version,candidate_id=str(row["model_id"]),
              candidate_hash=sha256_json(artifact),
              historical_count=int(row["training_rows"]),
              training_fingerprint=fp,dimension="margin")
 return None


def proposals(db,model,history):
 rows=CandidateTrainer(db)._structural_samples()
 recent=[r for r in rows if 2023<=int(r[0][:4])<=2025]
 if len(recent)<150:recent=rows[-1000:]
 previous={r["strategy"] for r in history if r.get("champion_hash")==model.model_hash}
 forecasts=[model.predict(r[2]) for r in recent]
 options=[]
 for dim,name in FACTORS:
  alpha=model.margin_alpha if dim=="margin" else model.total_alpha
  if alpha<=0:continue
  signals=[float((margin_factor_signals if dim=="margin" else total_factor_signals)(r[2]).get(name,0)) for r in recent]
  if len(signals)<150:continue
  mean=statistics.fmean(signals); std=statistics.pstdev(signals)
  if std<1e-6 or sum(abs(v)>1e-6 for v in signals)<20:continue
  zs=[(v-mean)/max(0.01,std) for v in signals]
  for delta in DELTAS:
   label=f"{dim}:{name}:{delta:+.2f}"
   if label in previous:continue
   gains=[]
   for row,pred,z in zip(recent,forecasts,zs):
    if dim=="margin":
     m=pred.expected_margin+delta*z
     vm=variance_multiplier(row[2])
     current=from_margin_total(pred.expected_margin,pred.expected_total,vm)
     revised=from_margin_total(m,pred.expected_total,vm)
     gains.append((current-row[8])**2-(revised-row[8])**2)
    else:
     revised=min(80,max(20,pred.expected_total+delta*z))
     gains.append(abs(pred.expected_total-row[7])-abs(revised-row[7]))
   options.append(dict(strategy=label,dimension=dim,feature=name,delta=delta,
                       mean=mean,scale=max(0.01,std),exploratory_gain=statistics.fmean(gains),
                       historical_count=len(recent)))
 options.sort(key=lambda v:(-v["exploratory_gain"],v["strategy"]))
 return options, len(rows)

def prospective_rows(db,start,champion):
 return db.all("""
 SELECT g.game_id,g.season,g.week,g.commence_time,cf.created_at,fs.observed_at,fs.values_json
 FROM core_forecasts cf JOIN games g ON g.game_id=cf.game_id
 JOIN feature_snapshots fs ON fs.feature_snapshot_id=cf.feature_snapshot_id
 WHERE cf.created_at>=? AND cf.model_version=? AND g.season>=2026
 ORDER BY g.game_id,cf.created_at ASC
 """,(start,champion))

def observe(db,active,t):
 fresh=0; alternative=contender(active,t,db)
 for r in prospective_rows(db,t["created"],t["champion_version"]):
  gid=str(r["game_id"])
  if gid in t["predictions"]:continue
  if as_utc(str(r["commence_time"]),kickoff=True)<=datetime.now(timezone.utc):continue
  if not is_pregame_forecast(str(r["commence_time"]),str(r["created_at"]),int(r["season"]),str(r["observed_at"])):
   continue
  x=json.loads(r["values_json"]); a=active.predict(x);b=alternative.predict(x)
  if t.get("prob_method")=="sim_nb_v1":
   # Simulation-consistent P(win)+0.5*P(tie), the path the live engine publishes.
   vm=variance_multiplier(x)
   pa=from_margin_total(a.expected_margin,a.expected_total,vm)
   pb=from_margin_total(b.expected_margin,b.expected_total,vm)
  else:
   pa,pb=a.home_win_probability,b.home_win_probability
  t["predictions"][gid]=dict(week=int(r["week"]),season=int(r["season"]),
   kickoff=str(r["commence_time"]),observed=str(r["observed_at"]),
   feature_sha256=sha256_json(x),
   a=[pa,a.expected_margin,a.expected_total],
   b=[pb,b.expected_margin,b.expected_total])
  fresh+=1
 for gid,p in t["predictions"].items():
  if "result" in p:continue
  s=db.one("SELECT actual_home,actual_away,settled_at FROM settlements WHERE game_id=? ORDER BY revision DESC LIMIT 1",(gid,))
  if s and as_utc(str(s["settled_at"]))>as_utc(str(p["kickoff"]),kickoff=True):
   p["result"]=[int(s["actual_home"]),int(s["actual_away"])]
 return fresh

def score(t):
 done=[v for v in t["predictions"].values() if "result" in v]
 weeks={(v["season"],v["week"]) for v in done}
 if len(done)<24 or len(weeks)<2:return None
 gains=[];briers=[];margins=[];totals=[];by_week={}
 champion_wins=challenger_wins=graded_winners=0
 for row in done:
  home,away=row["result"];win=1.0 if home>away else 0.0 if home<away else 0.5
  a,b=row["a"],row["b"]
  bg=(a[0]-win)**2-(b[0]-win)**2
  mg=abs(a[1]-(home-away))-abs(b[1]-(home-away))
  tg=abs(a[2]-(home+away))-abs(b[2]-(home+away))
  if home!=away:
   graded_winners+=1
   champion_wins+=int((a[0]>=0.5)==(home>away))
   challenger_wins+=int((b[0]>=0.5)==(home>away))
  briers.append(bg);margins.append(mg);totals.append(tg)
  primary=bg if t.get("kind")=="full_adaptive" or t["dimension"]=="margin" else tg
  by_week.setdefault(f'{row["season"]}-{row["week"]:02d}',[]).append(primary)
  gains.append(primary)
 good=sum(statistics.fmean(x)>0 for x in by_week.values())
 out=dict(games=len(done),weeks=sorted(by_week),
  brier_gain=statistics.fmean(briers),margin_mae_gain=statistics.fmean(margins),
  total_mae_gain=statistics.fmean(totals),positive_weeks=good,
  winner_games=graded_winners,champion_wins=champion_wins,
  challenger_wins=challenger_wins,
  winner_accuracy_delta=(challenger_wins-champion_wins)/graded_winners if graded_winners else None)
 quorum=good>=math.ceil(0.6*len(by_week))
 if t.get("kind")=="full_adaptive":
  out["passed"]=bool(
   quorum and graded_winners>=24 and challenger_wins>=champion_wins
   and out["brier_gain"]>=0.0015
   and out["margin_mae_gain"]>=-0.10 and out["total_mae_gain"]>=-0.10
  )
 else:
  out["passed"]=bool(quorum and (
   (t["dimension"]=="margin" and out["brier_gain"]>=0.0025 and out["margin_mae_gain"]>=-0.10)
   or (t["dimension"]=="total" and out["total_mae_gain"]>=0.20 and out["brier_gain"]>=-0.002)
  ))
 return out

def promote(db,champion,t,result):
 if not result["passed"] or champion.model_hash!=t["champion_hash"]:return False
 with db.transaction() as c:
  row=c.execute("SELECT version FROM model_versions WHERE model_type='adaptive_factor' AND status='active' ORDER BY created_at DESC LIMIT 1").fetchone()
  if not row or champion.version!=champion.base_version+"+"+row["version"]:return False
  if t.get("kind")=="full_adaptive":
   challenger=c.execute(
    "SELECT * FROM model_versions WHERE model_id=? AND status='candidate' AND model_type='adaptive_factor'",
    (t["candidate_id"],)).fetchone()
   if not challenger or str(challenger["version"])!=str(t["version"]):
    return False
   try:
    artifact=json.loads(challenger["artifact_json"])
    metrics=json.loads(challenger["metrics_json"] or "{}")
   except (ValueError,TypeError):
    return False
   if (sha256_json(artifact)!=t["candidate_hash"]
       or metrics.get("training_fingerprint")!=t["training_fingerprint"]):
    return False
   metrics.update(
    promotion_protocol="odin-full-adaptive-prospective-v1",
    promotion_experiment_id=t["id"],
    promotion_vs=t["champion_version"],
    prospective_results=result,
   )
   c.execute("UPDATE model_versions SET status='retired' WHERE model_type='adaptive_factor' AND status='active'")
   changed=c.execute(
    "UPDATE model_versions SET status='active',promotion_eligible=1,approved_by=?,promoted_at=?,metrics_json=? WHERE model_id=? AND status='candidate'",
    ("odin-auto-prospective-full-factor",stamp(),canonical_json(metrics),t["candidate_id"]))
   if changed.rowcount!=1:raise RuntimeError("full adaptive candidate activation failed")
  else:
   c.execute("UPDATE model_versions SET status='retired' WHERE model_type='adaptive_factor' AND status='active'")
   c.execute("""INSERT INTO model_versions
    (model_id,version,model_type,status,created_at,artifact_json,metrics_json,
     training_rows,validation_rows,promotion_eligible,approved_by,promoted_at)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
    (str(uuid.uuid4()),t["version"],"adaptive_factor","active",stamp(),
     canonical_json(variant(champion,t)),canonical_json(dict(protocol="odin-challenger-v1",
     experiment_id=t["id"],versus=t["champion_version"],prospective=result)),
     t["historical_count"],result["games"],1,"odin-auto-prospective",stamp()))
 return True

def atomic(path,value):
 tmp=path.with_suffix(".tmp")
 try:
  with open(tmp,"w",encoding="utf8") as f:
   os.chmod(tmp,0o600);json.dump(value,f,indent=2,sort_keys=True)
   f.flush();os.fsync(f.fileno())
  os.replace(tmp,path)
 finally:
  if tmp.exists():tmp.unlink()

def run(db,root):
 folder=Path(root)/"data"/"reports"/"odin-experiments"
 folder.mkdir(parents=True,exist_ok=True,mode=0o700)
 with open(folder/"lock","a+") as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  file=folder/"state.json"
  state=json.loads(file.read_text()) if file.exists() else dict(history=[],active=None)
  champion=ModelRegistry(db).active_model()
  if not isinstance(champion,AdaptiveFootballModel):
   return dict(status="waiting_for_adaptive_model")
  t=state.get("active")
  if t and t["champion_hash"]!=champion.model_hash:
   t["outcome"]=dict(state="superseded_by_new_champion",at=stamp())
   state["history"].append(t);t=None
  # A just-launched, unobserved one-factor trial can yield to a more
  # comprehensive full-factor challenger. Never discard recorded trials.
  full=full_factor_candidate(db,champion,state["history"])
  if full is not None and t is not None and t.get("kind")!="full_adaptive" and not t.get("predictions"):
   t["outcome"]=dict(state="superseded_by_full_factor_challenger",at=stamp())
   state["history"].append(t)
   t=None
  if not t:
   if full is not None:
    t=dict(full,id=uuid.uuid4().hex,
           champion_version=champion.version,champion_hash=champion.model_hash,
           created=stamp(),predictions={},prob_method="sim_nb_v1")
   else:
    variants,count=proposals(db,champion,state["history"])
    if not variants:
     return dict(status="waiting_for_supported_historical_signals",training_rows=count)
    t=dict(variants[0],id=uuid.uuid4().hex,version="challenger-"+uuid.uuid4().hex,
           champion_version=champion.version,champion_hash=champion.model_hash,
           created=stamp(),predictions={},prob_method="sim_nb_v1")
  new=observe(db,champion,t)
  result=score(t);activated=False
  if result:
   activated=promote(db,champion,t,result)
   t["outcome"]=dict(result,activated=activated,at=stamp())
   state["history"].append(t);t=None
  state["active"]=t;state["history"]=state["history"][-120:];state["updated"]=stamp()
  status=dict(updated=state["updated"],champion=champion.version,
    active_strategy=t["strategy"] if t else None,new_pregame_forecasts=new,
    recorded_pregame_forecasts=len(t["predictions"]) if t else 0,
    settled_games=sum("result" in p for p in t["predictions"].values()) if t else 0,
    experiments_completed=len(state["history"]),promoted_this_run=activated,
    last_result=state["history"][-1].get("outcome") if state["history"] else None)
  atomic(file,state);atomic(folder/"current-status.json",status)
  return status

def main():
 from .cli import _db
 import argparse
 p=argparse.ArgumentParser();p.add_argument("--root",required=True,type=Path)
 args=p.parse_args();_,db=_db(args.root)
 print(json.dumps(run(db,args.root),sort_keys=True))

if __name__=="__main__":main()
