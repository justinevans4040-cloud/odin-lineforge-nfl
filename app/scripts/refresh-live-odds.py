#!/usr/bin/env python3
"""Refresh market prices without regenerating or modifying ODIN's model forecasts.

A valid candidate must match the SAME game, book, market, selection and line
as an existing ODIN-published pregame decision. The current odds are fetched
from public providers every ten minutes. Profitability is recomputed using
ODIN's existing market equations, with expired/unmatched positions excluded.
Historical engine reports and learning weights are never modified.
"""
from __future__ import annotations
import argparse, contextlib, datetime as dt, fcntl, hashlib, json, os, subprocess, sys
from pathlib import Path

from odin_nfl.domain import american_to_probability, american_to_decimal, remove_vig
from odin_nfl.market import publication_honesty_gate, quote_is_executable

def when(value):
    date=dt.datetime.fromisoformat(str(value).replace("Z","+00:00"))
    if date.tzinfo is None: date=date.replace(tzinfo=dt.timezone.utc)
    return date.astimezone(dt.timezone.utc)

def atomic_json(path, doc):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name("."+path.name+".tmp")
    try:
        with tmp.open("w",encoding="utf-8") as out:
            json.dump(doc,out,sort_keys=True,separators=(",",":"),allow_nan=False)
            out.flush();os.fsync(out.fileno())
        os.replace(tmp,path)
    finally:
        if tmp.exists():tmp.unlink()

def signed_report(root):
    report_dir=root/"data/reports"
    pointer=json.loads((report_dir/"current-published.json").read_text())
    if str(pointer.get("season_type"))!="REG":raise RuntimeError("not REG")
    path=Path(pointer["report_json"]).resolve()
    if path.parent!=report_dir.resolve():raise RuntimeError("report outside canonical directory")
    data=path.read_bytes()
    report=json.loads(data)
    assert int(report["week"])==int(pointer["week"])
    return hashlib.sha256(data).hexdigest(),report

def _sane_quote_price(price, market_type):
    try:p=int(price)
    except (TypeError,ValueError):return None
    return p if abs(p)>=100 and abs(p)<=(400 if market_type in ('spreads','totals') else 5000) else None

def _match_fresh_odds(original, odds, now, *, max_age=dt.timedelta(minutes=15)):
    target_id=str(original["game_id"])
    book_id=str(original["sportsbook"])
    market_type=str(original["market_type"])
    target_selection=str(original["selection"]).lower()
    line=original.get("line")
    line=float(line) if line is not None else None
    candidates=[]
    for event in odds:
        if str(event.get("id"))!=target_id:continue
        for book in event.get("bookmakers",[]):
            if str(book.get("key"))!=book_id or not quote_is_executable(book_id):
                continue
            try:observed=when(book.get("last_update"))
            except (TypeError,ValueError,AttributeError):continue
            age=now-observed
            if age<dt.timedelta(minutes=-2) or age>max_age:continue
            for market in book.get("markets",[]):
                if market.get("key")!=market_type:continue
                outcomes=market.get("outcomes") or []
                if len(outcomes)!=2:continue
                prices=[_sane_quote_price(x.get("price"),market_type) for x in outcomes]
                if None in prices:continue
                if market_type!="h2h":
                    # Opposite sides must match the SAME line, not just the side.
                    try:
                        if abs(float(outcomes[0]["point"])) != abs(float(outcomes[1]["point"])):continue
                    except (ValueError,TypeError,KeyError):continue
                for idx,out in enumerate(outcomes):
                    if str(out.get("name")).lower()!=target_selection:continue
                    pnt=out.get("point")
                    if line is not None:
                        try:
                            if abs(float(pnt)-line)>1e-8:continue
                        except (ValueError,TypeError):continue
                    elif pnt is not None:continue
                    vig=remove_vig([american_to_probability(p) for p in prices])
                    candidates.append({
                        "price_american":prices[idx],
                        "market_probability":vig[idx],
                        "quote_observed_at":observed.isoformat().replace("+00:00","Z"),
                        "quote_age_seconds":max(0,round(age.total_seconds())),
                        "quote_timestamp_type":str(book.get("timestamp_type") or "unverified"),
                        "book":book_id,
                    })
    return min(candidates,key=lambda x:x["quote_age_seconds"]) if candidates else None

def reprice_report(report, odds, now):
    # The report owns each selection's game, sportsbook, line and fair win
    # probability. Re-evaluation only adjusts current market price / EV.
    game_kickoffs={}
    for game in odds:
        try:game_kickoffs[str(game["id"])]=when(game["commence_time"])
        except (KeyError,TypeError,ValueError):continue
    out=[]
    for item in report.get("straight_picks") or []:
        kickoff=game_kickoffs.get(str(item.get("game_id")))
        if kickoff is None or kickoff<=now:continue
        matched=_match_fresh_odds(item,odds,now)
        if matched is None:continue
        try:
            fair=float(item["fair_probability"])
            push=float(item.get("push_probability") or 0.0)
            assert 0<=fair<=1 and 0<=push<=1 and fair+push<=1.001
            price=matched["price_american"]
            ev=fair*(american_to_decimal(price)-1.0)-max(0.0,1.0-fair-push)
            edge=fair-matched["market_probability"]
            tier="ACTIONABLE" if ev>=.03 and edge>=.02 else "VALUE_LEAN" if ev>0 else "NO_EDGE"
            tier,reasons=publication_honesty_gate(tier,ev=ev,edge=edge,season_type="REG")
            if tier not in ("ACTIONABLE","VALUE_LEAN"):continue
        except (KeyError,TypeError,ValueError,AssertionError,OverflowError):continue
        updated=dict(item)
        updated.update({
            "price_american":price,"market_probability":matched["market_probability"],
            "edge":edge,"ev":ev,"tier":tier,"quote_observed_at":matched["quote_observed_at"],
            "quote_timestamp_type":matched["quote_timestamp_type"],
            "quote_age_seconds":matched["quote_age_seconds"],
            "market_refresh_status":"REFRESHED_SOURCE_SNAPSHOT_NOT_VERIFIED_EXECUTION",
            "reason_codes":list(item.get("reason_codes") or [])+list(reasons),
        })
        out.append(updated)
    return sorted(out,key=lambda item:(-float(item["ev"]),str(item["game_id"])))

def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--from-existing",action="store_true")
    parser.add_argument("--within-cycle",action="store_true",
                        help="called by the cycle already holding ODIN's forecast lock")
    parser.add_argument("--max-age-minutes",type=int,default=15)
    args=parser.parse_args(argv)
    if args.max_age_minutes!=15:raise ValueError("ODIN quote freshness hard gate is 15 minutes")
    root=args.root.resolve()
    now=dt.datetime.now(dt.timezone.utc)
    lockdir=Path(f"/run/user/{os.getuid()}")
    lockdir.mkdir(parents=True,exist_ok=True)
    # Do not race the full ODIN forecast and its 500k-season publication.
    lock_ctx=(contextlib.nullcontext()
              if args.within_cycle else (lockdir/"odin-nfl-cycle.lock").open("a+"))
    with lock_ctx as lock:
        if lock is not None:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                print("ODIN_ODDS_REFRESH_SKIPPED: full forecast in progress",flush=True)
                return 0
        odds_path=root/"odds-snapshot.json"
        if not args.from_existing:
            script=Path(__file__).resolve().parent/"fetch-odds.py"
            stage=root/"odds-snapshot.refresh.json"
            proc=subprocess.run([sys.executable,str(script),str(stage)],
                                capture_output=True,text=True,timeout=240)
            print(proc.stdout[-900:],flush=True)
            if proc.returncode!=0:
                print("ODIN_ODDS_REFRESH_FAILED: leaving existing report untouched",proc.stderr[-750:],file=sys.stderr)
                return 1
            # Validate before replacing the last good snapshot.
            data=json.loads(stage.read_text())
            if not isinstance(data,list) or len(data)<1:
                raise RuntimeError("fetch returned no usable markets")
            manifest=stage.with_suffix(".manifest.json")
            os.replace(stage,odds_path)
            if manifest.is_file():
                os.replace(manifest,root/"odds-snapshot.manifest.json")
        if not odds_path.is_file():raise RuntimeError("missing odds snapshot")
        now=dt.datetime.now(dt.timezone.utc)
        age=now-dt.datetime.fromtimestamp(odds_path.stat().st_mtime,dt.timezone.utc)
        if age>dt.timedelta(minutes=15) or age<dt.timedelta(minutes=-2):
            print("ODIN_ODDS_REFRESH_REJECTED: source snapshot expired",file=sys.stderr)
            return 2
        odds=json.loads(odds_path.read_text())
        report_sha,report=signed_report(root)
        updated=reprice_report(report,odds,now)
        output={
            "schema_version":1,"source":"ODIN_REFRESHED_PREGAME_MARKETS",
            "generated_at_utc":now.isoformat().replace("+00:00","Z"),
            "source_snapshot_at":dt.datetime.fromtimestamp(
                odds_path.stat().st_mtime,dt.timezone.utc).isoformat().replace("+00:00","Z"),
            "source_manifest":str(root/"odds-snapshot.manifest.json"),
            "report_sha256":report_sha,"model_version":report.get("model_version"),
            "week":report.get("week"),
            "published_market_positions":len(report.get("straight_picks") or []),
            "matched_positive_ev_positions":len(updated),
            "selections":updated,
            "missing_or_no_longer_positive":len(report.get("straight_picks") or [])-len(updated),
            "quote_provenance":"source_quote OR newly retrieved snapshot; NOT a verified executable ticket",
        }
        # Fail closed if current report changed while processing quotes.
        final_sha,_=signed_report(root)
        if final_sha!=report_sha:
            print("ODIN_ODDS_REFRESH_RETRY: current ODIN publication changed",file=sys.stderr)
            return 3
        target=root/"data/reports/current-live-markets.json"
        atomic_json(target,output)
        print("ODIN_ODDS_REFRESH_COMPLETE",
              "week",report.get("week"),"selected",len(updated),
              "original",output["published_market_positions"],
              "snapshot",output["source_snapshot_at"],flush=True)
    return 0

if __name__=="__main__":
    raise SystemExit(main())

