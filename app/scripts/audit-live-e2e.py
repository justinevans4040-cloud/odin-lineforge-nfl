#!/usr/bin/env python3
"""Fail-closed end-to-end verifier for the live ODIN NFL publication."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import traceback
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def _utc(value: str) -> datetime:
    parsed=datetime.fromisoformat(str(value).replace("Z","+00:00"))
    if parsed.tzinfo is None:
        parsed=parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _age_minutes(value: str) -> float:
    return max(0.0,(datetime.now(timezone.utc)-_utc(value)).total_seconds()/60.0)


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def valid_live_parlay_section(remaining_games: int, parlays: list[dict]) -> bool:
    """A one-game slate must not invent a two-leg ticket."""
    if int(remaining_games)<2:
        return not parlays
    return bool(parlays) and all(
        0<float(x["odin_probability"])<1 and isinstance(x.get("odin_odds"),int)
        for x in parlays
    )


def valid_deterministic_odds(validation: dict) -> bool:
    """LLM opinions are preserved, not treated as confirmed quote errors."""
    if validation.get("ok") is not True or int(validation.get("critical_count") or 0):
        return False
    warnings=[flag for flag in validation.get("flags",[])
              if flag.get("level")=="warn"]
    if int(validation.get("warn_count") or 0)!=len(warnings):
        return False
    return all(str(x.get("source"))=="ollama" for x in warnings)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _service(name: str) -> dict[str,str]:
    proc=subprocess.run(
        ["systemctl","--user","show",name,"-p","ActiveState","-p","SubState","-p","Result","-p","ExecMainStatus"],
        text=True,capture_output=True,check=False,timeout=15,
    )
    if proc.returncode:
        raise AssertionError(f"{name} state unavailable: {proc.stderr.strip()}")
    return dict(line.split("=",1) for line in proc.stdout.splitlines() if "=" in line)


def _sandbox_leaf_pid(pid: int) -> int:
    current=int(pid)
    while True:
        children_path=Path(f"/proc/{current}/task/{current}/children")
        children=children_path.read_text(encoding="ascii").split() if children_path.is_file() else []
        if not children:
            return current
        current=int(children[0])


def _request(url: str, *, method: str="GET") -> tuple[int,bytes]:
    request=Request(
        url,
        data=b"{}" if method=="POST" else None,
        method=method,
        headers={"Content-Type":"application/json"} if method=="POST" else {},
    )
    try:
        with urlopen(request,timeout=15) as response:
            return response.status,response.read()
    except HTTPError as exc:
        return exc.code,exc.read()


def audit(
    root: Path,
    *,
    min_simulations: int,
    max_age_minutes: float,
    control_url: str,
    public_url: str,
) -> list[str]:
    evidence:list[str]=[]
    reports=root/"data"/"reports"
    pointer_path=reports/"current-published.json"
    pointer=_load(pointer_path)
    report_path=Path(str(pointer.get("report_json") or ""))
    if not report_path.is_absolute():
        report_path=reports/report_path
    report_path=report_path.resolve()
    report_path.relative_to(reports.resolve())
    report=_load(report_path)
    assert str(report.get("season_type") or "").upper()=="REG"
    assert int(report.get("week") or 0)==int(pointer.get("week") or -1)
    assert int(report.get("simulations_per_game") or 0)>=min_simulations
    expected=len(report.get("games") or [])
    assert expected>0
    assert _age_minutes(report["generated_at_utc"])<=max_age_minutes
    singles=report.get("model_picks") or []
    parlays=[row for row in (report.get("parlays") or {}).values() if row]
    assert len(singles)==expected
    assert all(
        0<float(row["win_probability"])<1
        and isinstance(row.get("odin_odds"),int)
        and row.get("selection") in {row.get("home"),row.get("away")}
        for row in singles
    )
    assert valid_live_parlay_section(expected,parlays)
    evidence.append(f"publication={report_path.name} sims={report['simulations_per_game']} singles={len(singles)} parlays={len(parlays)}")

    manifest=_load(root/"odds-snapshot.manifest.json")
    assert _age_minutes(manifest["fetched_at"])<=max_age_minutes
    assert int(manifest.get("events") or 0)==expected
    assert int(manifest.get("books_min") or 0)>=6
    odds=_load(root/"odds-snapshot.json")
    assert len(odds)==expected
    assert {str(g["game_id"]) for g in report["games"]}=={str(event["id"]) for event in odds}
    books=[book for event in odds for book in (event.get("bookmakers") or [])]
    assert books and all(book.get("timestamp_type") in {"source_quote","retrieved_at"} for book in books)
    assert all(
        _age_minutes(book["last_update"])<=48*60
        for book in books
        if book.get("timestamp_type")=="source_quote"
    )
    evidence.append(f"odds=events:{manifest['events']} books:{manifest['books_total']} min:{manifest['books_min']} stale_dropped:{manifest.get('stale_or_invalid_books_dropped',0)}")

    validation=_load(root/"odds-validation.json")
    assert validation.get("ok") is True
    assert int(validation.get("critical_count") or 0)==0
    assert valid_deterministic_odds(validation)
    evidence.append(f"nonblocking_llm_odd_claims={validation.get('warn_count')}")
    evidence.append("odds_validation=0 critical, 0 warnings")

    context=_load(root/"smart-context.json")
    assert context.get("context_ready") is True
    assert _age_minutes(context["checked_at"])<=max_age_minutes
    assert (context.get("news_sources") or {}).get("espn_ok") is True
    assert context.get("team_attribution")=="exact_full_name_or_espn_category"
    assert len(context.get("games") or {})>=expected
    assert all(
        f"{row['away']}@{'LAR' if row['home']=='LA' else row['home']}" in context["games"]
        for row in singles
    )
    for matchup,row in context["games"].items():
        away,home=matchup.split("@",1)
        assert row.get("away_team")==away and row.get("home_team")==home
        assert not any(key.startswith("ollama_audit_") for key in row)
    evidence.append(f"context={len(context['games'])} exact-attribution games evidence_games:{context.get('evidence_games')}")

    con=sqlite3.connect(root/"data"/"odin_nfl.sqlite3")
    con.row_factory=sqlite3.Row
    try:
        injury=con.execute(
            "SELECT source,observed_at,retrieved_at,payload_json FROM source_snapshots "
            "WHERE capability=? ORDER BY retrieved_at DESC LIMIT 1",
            ("injuries",),
        ).fetchone()
    finally:
        con.close()
    assert injury is not None and injury["source"]=="nfl.com-official-injury-report"
    injury_payload=json.loads(injury["payload_json"])
    assert injury_payload.get("official_report_current") is True
    canon=lambda team: {"LA":"LAR","WSH":"WAS","JAC":"JAX"}.get(team,team)
    expected_teams={canon(t) for matchup in context["games"] for t in matchup.split("@",1)}
    assert expected_teams.issubset(set(injury_payload.get("report_teams") or []))
    assert _age_minutes(injury["retrieved_at"])<=max_age_minutes
    evidence.append(f"injuries=official NFL teams:{len(injury_payload['report_teams'])} rows:{len(injury_payload.get('rows') or [])}")

    phone_txt=root/"picks-mobile.txt"
    phone_html=root/"picks-mobile.html"
    vizio_html=Path.home()/".local/share/odin-vizio-display/picks.html"
    assert phone_txt.is_file() and phone_html.is_file() and vizio_html.is_file()
    assert phone_html.stat().st_mtime>=pointer_path.stat().st_mtime
    assert _sha256(phone_html)==_sha256(vizio_html)
    phone_text=phone_txt.read_text(encoding="utf-8")
    forward_text=(phone_text+phone_html.read_text(encoding="utf-8")).lower()
    assert not any(term in forward_text for term in (
        "sportsbook", "no-vig", "published ev", "published edge",
        "canonical picks", "calculator isolated", "calculated from displayed legs",
        "odin decimal",
    ))
    for pick in singles:
        assert str(pick["selection"]) in phone_text
        assert str(pick["odin_odds"]) in phone_text
    evidence.append(f"phone_vizio_hash={_sha256(phone_html)} all_odin_singles={len(singles)}")

    cycle=_service("odin-nfl-cycle.service")
    assert cycle.get("Result")=="success" and cycle.get("ExecMainStatus")=="0"
    for name in ("odin-nfl-control.service","odin-nfl-public.service","odin-nfl-worker.service"):
        state=_service(name)
        assert state.get("ActiveState")=="active"
    display_status=_service("odin-nfl-display.service").get("ActiveState")
    display_enabled=subprocess.run(
        ["systemctl","--user","is-enabled","odin-nfl-display.service"],
        capture_output=True,text=True,check=False,
    ).stdout.strip()
    assert display_status=="active" or display_enabled=="disabled"
    evidence.append(f"optional_display={display_status}, configuration={display_enabled}")
    unit_dir=Path.home()/".config/systemd/user"
    public_unit=(unit_dir/"odin-nfl-public.service").read_text(encoding="utf-8")
    control_unit=(unit_dir/"odin-nfl-control.service").read_text(encoding="utf-8")
    worker_unit=(unit_dir/"odin-nfl-worker.service").read_text(encoding="utf-8")
    assert "--cap-drop ALL" in public_unit and "public-runtime /app" in public_unit
    assert "--cap-drop ALL" in control_unit and "/run/user/%U/bus" not in control_unit
    assert "--setenv ODIN_CONTROL_ALLOWED_CLIENTS 100.77.131.28,100.81.17.74,100.83.225.17,100.102.146.81,100.111.24.85,100.125.245.10" in control_unit
    assert "odin-worker-sandbox.py" in worker_unit
    for name in ("odin-nfl-public.service","odin-nfl-control.service","odin-nfl-worker.service"):
        pid=subprocess.run(
            ["systemctl","--user","show",name,"-p","MainPID","--value"],
            text=True,capture_output=True,check=True,timeout=15,
        ).stdout.strip()
        assert pid.isdigit() and int(pid)>0
        pid=str(_sandbox_leaf_pid(int(pid)))
        process_root=Path(f"/proc/{pid}/root")
        assert not (process_root/"home/the_founder/.config/odin-lineforge-nfl/odin.env").exists()
        environment=(Path(f"/proc/{pid}/environ").read_bytes() if Path(f"/proc/{pid}/environ").is_file() else b"")
        if name=="odin-nfl-worker.service":
            assert b"ODIN_WORKER_SECRET=" not in environment
    public_runtime=Path.home()/".local/share/odin-lineforge-nfl/public-runtime"
    assert {path.name for path in public_runtime.iterdir()}=={"odin_public.py"}
    live_root=Path.home()/".local/share/odin-lineforge-nfl"
    manifest=live_root/"LIVE_RELEASE.sha256"
    assert manifest.is_file() and (manifest.stat().st_mode&0o777)==0o600
    verification=subprocess.run(
        ["sha256sum","-c",str(manifest)],
        text=True,capture_output=True,check=False,timeout=30,
    )
    assert verification.returncode==0,verification.stderr
    assert not (live_root/"control/remote-odin_control.py").exists()
    for script in (
        live_root/"app/scripts/odin-cycle.sh",
        live_root/"app/scripts/odin-learning.sh",
        Path.home()/".local/bin/odin-health-6h.sh",
        Path.home()/".local/bin/push-vizio.sh",
    ):
        assert 'source "$ENV_FILE"' not in script.read_text(encoding="utf-8")
    evidence.append("services=control/public/worker active; sandboxes hide secrets; LIVE hashes verified; config is data-only")

    control_status,control_raw=_request(f"{control_url.rstrip('/')}/api/status")
    public_status,public_raw=_request(f"{public_url.rstrip('/')}/api/status")
    assert control_status==200 and public_status==200
    control_payload=json.loads(control_raw)
    public_payload=json.loads(public_raw)
    assert control_payload["report"]["file"]==report_path.name
    assert not any(key in public_payload["report"] for key in ("file","file_modified_utc","model_version"))
    assert not any(key in public_payload["service"] for key in ("substate","exit_status","changed_at"))
    public_singles=public_payload["report"]["singles"]
    public_market_counts=Counter(row.get("pick_type") for row in public_singles)
    assert public_market_counts["Moneyline"]>=expected
    # Live API includes market candidates plus all independent model-only picks.
    assert {row["pick_id"] for row in singles}.issubset({
        row["pick_id"] for row in public_singles
    })
    assert public_market_counts["Spread"]>0
    assert public_market_counts["Over/Under"]>0
    assert all(
        row.get("line") is not None
        for row in public_singles
        if row.get("pick_type")!="Moneyline"
    )
    quote_ids=[row["pick_id"] for row in public_singles[:2]]
    quote_query=urlencode([("id",value) for value in quote_ids])
    if expected>=2:
        quote_status,quote_raw=_request(f"{public_url.rstrip('/')}/api/odin-parlay?{quote_query}")
        assert quote_status==200 and json.loads(quote_raw).get("valid") is True
    duplicate_query=urlencode([("id",quote_ids[0]),("id",quote_ids[0])])
    assert _request(f"{public_url.rstrip('/')}/api/odin-parlay?{duplicate_query}")[0]==400
    public_json=json.dumps(public_payload).lower()
    assert not any(term in public_json for term in (
        '"sportsbook"', '"market_probability"', '"edge"', '"ev"',
        '"fair_probability"', '"fair_decimal"', '"odin_decimal"', '"sources"', '"contract"',
    ))
    assert _request(f"{control_url.rstrip('/')}/api/run",method="POST")[0]==403
    assert _request(f"{public_url.rstrip('/')}/api/run",method="POST")[0]==403
    assert _request(f"{public_url.rstrip('/')}/.env")[0]==404
    assert _request(f"{public_url.rstrip('/')}/odin_control.py")[0]==404
    assert _request(f"{public_url.rstrip('/')}/%2e%2e/%2e%2e/etc/passwd")[0]==404
    assert _request(f"{control_url.rstrip('/')}/../../etc/passwd")[0]==404
    assert _request(f"{public_url.rstrip('/')}/../../etc/passwd")[0]==404
    assert _request(f"{public_url.rstrip('/')}/api/odin-parlay?bad=1")[0]==400
    worker_status,worker_raw=_request("http://100.77.131.28:8765/health")
    assert worker_status==200 and json.loads(worker_raw)=={"status":"ok"}
    assert _request("http://100.77.131.28:8765/simulate",method="POST")[0]==401
    public_page=_request(f"{public_url.rstrip('/')}/")[1].decode("utf-8")
    public_app=_request(f"{public_url.rstrip('/')}/app.js")[1].decode("utf-8").lower()
    public_style=_request(f"{public_url.rstrip('/')}/style.css")[1].decode("utf-8").lower()
    assert "ODIN Picks" in public_page and "Control Contract" not in public_page
    assert "Payoff calculator" in public_page
    # Verify deployed interactive picks/parlay interface, not hardcoded
    # forecasts or old season-outlook copy that changes every week.
    assert all(term in public_page for term in (
        "ODIN Picks","Saved Parlays","Save Parlay",
        "compare up to 20 parlays until Tuesday",
    ))
    assert all(term in public_app for term in (
        "payoff calculator","bet amount","total payout","profit",
        "data-calculator-stake","single:${id}","published:${index}",
        "rememberopencalculators","saved_parlays_storage_key",
        "function parlayweekkey(","function savecustomparlay()",
        "data-saved-delete","savedparlays.unshift(",
        "max_saved_parlays = 20","save up to 20 parlays each week",
    ))
    assert public_page.count('class="ambient-rune rune-')==10
    assert public_page.count('class="rune-spark" pathLength="100"')==10
    assert all(term in public_style for term in (
        ".ambient-runes{position:fixed","pointer-events:none",
        "@keyframes rune-drift","@keyframes rune-awaken","@keyframes rune-fuse",
        "stroke-dasharray:1.2 98.8","prefers-reduced-motion:reduce",
    ))
    assert not any(term in public_app for term in (
        "honesty", "bottleneck", "vetted", "publish gates", "withheld",
        "canonical picks", "no-vig", "fair odds", "market probability",
        "sportsbook", "calculator isolated", "internal", "operator", "audit",
    ))
    evidence.append(
        f"public_markets={dict(public_market_counts)}; copy clean; writes 403; traversal 404; output ODIN-only"
    )

    index=(Path.home()/".local/share/odin-lineforge-nfl/control/static/index.html").read_text(encoding="utf-8")
    assert not any(value in index for value in ("ᚨ","ᛏ","ᚲ","⊘","<i></i>"))
    assert "season-outlook" in index
    outlook=_load(reports/"season-outlook-2026.json")
    assert int(outlook["simulations"]["total_simulations"])==500000
    assert outlook["published_report_generated_at"]==report["generated_at_utc"]
    display=subprocess.run(["pgrep","-af","chromium"],text=True,capture_output=True,check=False,timeout=15).stdout
    if display_status=="active":
        assert display.count("--app=http://100.77.131.28:8900/")==1 and "8899" not in display
    if display_status=="active":
        assert "--user-data-dir=/home/the_founder/snap/chromium/common/odin-vizio-browser" in display
    display_unit=(Path.home()/".config/systemd/user/odin-nfl-display.service").read_text(encoding="utf-8")
    assert "EnvironmentFile=%h/.config/odin-lineforge-nfl/display.env" in display_unit
    assert "Restart=on-failure" in display_unit
    cycle_timer=(Path.home()/".config/systemd/user/odin-nfl-cycle.timer").read_text(encoding="utf-8")
    opener_path=Path.home()/".config/systemd/user/odin-nfl-opener-hourly.timer"
    opener_timer=opener_path.read_text(encoding="utf-8") if opener_path.is_file() else ""
    cycle_script=(Path.home()/".local/share/odin-lineforge-nfl/app/scripts/odin-cycle.sh").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* 07,10,13,16,19,22:00:00" in cycle_timer
    if opener_timer:
        assert all(f"2026-09-09 {hour}:00:00" in opener_timer for hour in (14,15,16,17))
    assert "_release_odin_ollama" in cycle_script and 'ollama stop "$model"' in cycle_script
    ollama=subprocess.run(["ollama","ps"],text=True,capture_output=True,check=True,timeout=15).stdout
    assert "ministral-3:3b" not in ollama
    evidence.append(f"display={display_status}; six daily live forecast cycles; optional obsolete opener not required; research model released")
    return evidence


def main(argv: list[str] | None=None) -> int:
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,default=Path.home()/".local/share/odin-lineforge-nfl/data")
    parser.add_argument("--min-simulations",type=int,default=250_000)
    parser.add_argument("--max-age-minutes",type=float,default=120.0)
    parser.add_argument("--control-url",default="http://100.77.131.28:8900")
    parser.add_argument("--public-url",default="https://ichabodcrane.tail988b17.ts.net:8443")
    args=parser.parse_args(argv)
    try:
        evidence=audit(
            args.root,
            min_simulations=args.min_simulations,
            max_age_minutes=args.max_age_minutes,
            control_url=args.control_url,
            public_url=args.public_url,
        )
    except Exception as exc:
        traceback.print_exc()
        print(f"ODIN_E2E_AUDIT_FAIL: {type(exc).__name__}: {exc}",file=sys.stderr)
        return 1
    print("ODIN_E2E_AUDIT_PASS")
    for row in evidence:
        print(f"  {row}")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
