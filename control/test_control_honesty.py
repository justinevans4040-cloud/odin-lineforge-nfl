from odin_control import (
    _published_singles,
    custom_parlay_snapshot,
    post_authorized,
    public_sportsbook,
    split_book_titles,
)
from odin_public import (
    ALLOWED_GET_PATHS,
    Handler,
    MAX_CONCURRENT_REQUESTS,
    MAX_REQUEST_TARGET,
    PARLAY_RATE_LIMIT_REQUESTS,
    PUBLIC_PARLAY_ERRORS,
    RATE_LIMIT_REQUESTS,
    READ_ONLY_STYLE,
    public_status_payload,
)
import json
import inspect
from pathlib import Path
import subprocess
from odin_nfl import custom_parlay as custom_parlay_module


def test_control_separates_reference_rows_from_executable_books():
    executable, reference = split_book_titles(
        ["Pinnacle", "Open", "Consensus", "FanDuel", "BetMGM NJ", "BetMGM", "DK NJ", "Draft Kings via ESPN"]
    )
    assert executable == ["Pinnacle", "FanDuel", "BetMGM", "DraftKings"]
    assert reference == ["Open", "Consensus"]


def test_run_trigger_requires_allowlisted_tailnet_peer_and_same_origin(monkeypatch):
    monkeypatch.setattr(
        "odin_control.CONTROL_ALLOWED_CLIENTS",
        frozenset({
            "100.77.131.28", "100.81.17.74", "100.83.225.17",
            "100.102.146.81", "100.111.24.85", "100.125.245.10",
        }),
    )
    monkeypatch.setattr(
        "odin_control.CONTROL_ALLOWED_HOSTS",
        frozenset({
            "100.77.131.28:8900","ichabodcrane:8900",
            "ichabodcrane.tail988b17.ts.net:8900",
        }),
    )
    for client in ("100.81.17.74","100.83.225.17","100.102.146.81","100.111.24.85","100.125.245.10"):
        assert post_authorized(client,"http://100.77.131.28:8900","100.77.131.28:8900")
    assert post_authorized(
        "100.83.225.17",
        "http://ichabodcrane.tail988b17.ts.net:8900",
        "ichabodcrane.tail988b17.ts.net:8900",
    )
    assert not post_authorized("100.88.77.110","http://100.77.131.28:8900","100.77.131.28:8900")
    assert not post_authorized("100.125.245.10", None, "100.77.131.28:8900")
    assert not post_authorized(
        "100.125.245.10",
        "http://attacker.invalid",
        "100.77.131.28:8900",
    )
    assert not post_authorized(
        "100.125.245.10",
        "http://attacker.invalid:8900",
        "attacker.invalid:8900",
    )


def test_public_api_never_exposes_internal_or_regional_sportsbook_ids():
    assert public_sportsbook({
        "label":"NE @ SEA SEA -3.5 +108 @ BetMGM",
        "sportsbook":"an_betmgm_nj",
    })=="BetMGM"
    assert public_sportsbook({
        "sportsbook":"tog_novig",
        "legs":[{"label":"NE @ SEA SEA -3.5 +108 @ Novig"}],
    })=="Novig"


def test_navigation_and_brand_use_typography_not_icons():
    html=(Path(__file__).parent/"static"/"index.html").read_text(encoding="utf-8")
    for forbidden in (
        "ᚨ","ᛏ","ᚲ","⊘","<i></i>","RUN CONTRACT","Control Contract",
        "MARKET SOURCES","ODDS SNAPSHOT","fair odds","calculator isolated",
    ):
        assert forbidden not in html
    assert '<span class="mark">LF</span>' in html
    assert 'id="truth"' not in html
    assert html.count("ODIN Picks") == 1
    assert "ODIN PICKS" not in html
    assert 'id="parlayDock"' in html
    assert "VIEW YOUR PARLAY" in html


def test_public_facade_hides_operator_contract_surface():
    public_source=(Path(__file__).parent/"odin_public.py").read_text(encoding="utf-8")
    assert "PUBLIC READ-ONLY" not in public_source
    assert "AUTHORIZED OPERATOR SURFACE" not in public_source
    assert "audit" not in READ_ONLY_STYLE.lower()
    assert ".telemetry span:nth-child(2)" in READ_ONLY_STYLE


def test_public_facade_removes_internal_service_and_report_metadata():
    payload=public_status_payload({
        "ok":True,
        "server_time_utc":"now",
        "service":{"active":False,"state":"inactive","result":"success","substate":"dead","changed_at":"secret"},
        "report":{
            "file":"internal.json","file_modified_utc":"secret","model_version":"internal-model",
            "generated_at_utc":"now","generated_at_local":"local","simulations_per_game":250000,
            "season_type":"REG","week":1,"game_count":16,"avoid_count":0,
            "singles":[{"selection":"JAX"}],"parlays":[{"odin_odds":-149}],
        },
    })
    assert payload["service"] == {"active":False,"state":"ready","result":"success"}
    assert set(payload["report"]) == {
        "generated_at_utc","generated_at_local","simulations_per_game","season_type",
        "week","game_count","avoid_count","singles","parlays","lock_picks",
        "report_id","model_id","source","betting_calibration",
        "learning_applied","performance","season_outlook","source_version_match","odds_snapshot_at",
    }
    assert MAX_REQUEST_TARGET == 4096
    assert MAX_CONCURRENT_REQUESTS == 32


def test_public_facade_has_hardening_headers_and_no_upstream_error_detail():
    source=(Path(__file__).parent/"odin_public.py").read_text(encoding="utf-8")
    for required in (
        "Strict-Transport-Security", "Permissions-Policy",
        "Cross-Origin-Opener-Policy", "Cross-Origin-Embedder-Policy",
        "Cross-Origin-Resource-Policy", "Origin-Agent-Cluster",
        "X-Permitted-Cross-Domain-Policies", "BoundedThreadingHTTPServer",
        "request.settimeout(10)", "do_TRACE = do_HEAD",
    ):
        assert required in source
    assert '"detail": str(exc)' not in source
    assert 'server_version = "ODINPublic/1"' not in source
    assert PUBLIC_PARLAY_ERRORS == {
        "Choose 2 through 6 picks.",
        "One or more picks are no longer available. Choose your picks again.",
        "ODIN could not calculate this parlay. Choose a different combination.",
    }


def test_public_facade_rate_limits_request_floods():
    handler=object.__new__(Handler)
    with Handler._rate_lock:
        Handler._request_times.clear()
    assert all(handler._rate_allowed() for _ in range(RATE_LIMIT_REQUESTS))
    assert not handler._rate_allowed()
    assert all(handler._parlay_rate_allowed() for _ in range(PARLAY_RATE_LIMIT_REQUESTS))
    assert not handler._parlay_rate_allowed()
    with Handler._rate_lock:
        Handler._request_times.clear()
        Handler._parlay_request_times.clear()


def test_odin_services_run_with_restricted_permissions():
    root=Path(__file__).parent
    for name in ("odin-nfl-public.service","odin-nfl-control.service"):
        text=(root/name).read_text(encoding="utf-8")
        for required in (
            "/usr/bin/bwrap","--cap-drop ALL","--clearenv","UMask=0077",
            "MemoryMax=","TasksMax=","LimitNOFILE=","CPUQuota=",
        ):
            assert required in text
    public_text=(root/"odin-nfl-public.service").read_text(encoding="utf-8")
    for required in (
        "--unshare-all","--share-net",
        "--ro-bind /home/the_founder/.local/share/odin-lineforge-nfl/public-runtime /app",
        "--setenv HOME /nonexistent",
    ):
        assert required in public_text
    control_text=(root/"odin-nfl-control.service").read_text(encoding="utf-8")
    for required in (
        "--unshare-user","--ro-bind /home/the_founder/.local/share/odin-lineforge-nfl/data /odin-data",
        "--bind /run/user/%U/odin-nfl-control /odin-trigger",
        "--ro-bind /run/user/%U/odin-nfl-cycle.lock /odin-cycle.lock",
    ):
        assert required in control_text
    assert "/run/user/%U/bus" not in control_text
    assert "--setenv ODIN_CONTROL_ALLOWED_CLIENTS 100.77.131.28,100.81.17.74,100.83.225.17,100.102.146.81,100.111.24.85,100.125.245.10" in control_text
    assert "--setenv ODIN_CONTROL_ALLOWED_CLIENTS 127.0.0.1" not in control_text
    worker_text=(root/"odin-nfl-worker.service").read_text(encoding="utf-8")
    assert "odin-worker-sandbox.py" in worker_text
    assert "EnvironmentFile=%h/.config/odin-lineforge-nfl/odin.env" in worker_text
    wrapper_path=root/"engine-patch"/"odin-worker-sandbox.py"
    if not wrapper_path.is_file():
        wrapper_path=Path.home()/".local/share/odin-lineforge-nfl/app/scripts/odin-worker-sandbox.py"
    wrapper=wrapper_path.read_text(encoding="utf-8")
    for required in ("os.memfd_create","--unshare-all","--cap-drop","--clearenv","ODIN_WORKER_SECRET_FILE"):
        assert required in wrapper
    trigger_path=(root/"odin-nfl-run-trigger.path").read_text(encoding="utf-8")
    trigger_service=(root/"odin-nfl-run-trigger.service").read_text(encoding="utf-8")
    assert "PathExists=/run/user/%U/odin-nfl-control/run" in trigger_path
    assert "Wants=odin-nfl-cycle.service" in trigger_service
    assert "StartLimitBurst=12" in trigger_service


def test_vizio_browser_is_owned_by_a_separate_service():
    root=Path(__file__).parent
    display=(root/"odin-nfl-display.service").read_text(encoding="utf-8")
    for required in (
        "EnvironmentFile=%h/.config/odin-lineforge-nfl/display.env",
        "ExecStart=/snap/bin/chromium",
        "--user-data-dir=%h/snap/chromium/common/odin-vizio-browser",
        "Restart=on-failure","MemoryMax=2G","TasksMax=256",
    ):
        assert required in display
    push=root/"engine-patch"/"push-vizio.sh"
    if not push.is_file():
        push=root/"push-vizio.sh"
    if not push.is_file():
        push=Path.home()/".local/bin/push-vizio.sh"
    source=push.read_text(encoding="utf-8")
    assert "systemctl --user restart odin-nfl-display.service" in source
    assert "setsid /snap/bin/chromium" not in source


def test_panel_renders_only_odin_probability_and_odin_odds():
    javascript = (Path(__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    assert '"odin_probability"' in javascript
    assert "odin_odds" in javascript
    assert "ODIN odds" in javascript
    for forbidden in (
        "Market probability", "Published edge", "Published EV", "Best observed price",
        "Sportsbook", "fair odds", "Canonical picks", "calculator isolated",
        "ODIN DECIMAL", "odin_decimal", "publish gates", "honesty",
        "bottleneck", "vetted", "internal",
    ):
        assert forbidden not in javascript
    assert '"quoted_decimal"' not in javascript
    assert '["label", "selection", "pick", "bet"]' in javascript
    assert "ODIN projection" in javascript
    assert "ODIN has no ${kind} right now." in javascript


def test_custom_builder_accepts_any_two_through_six_odin_picks():
    javascript = (Path(__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    assert "CUSTOM_PARLAY_MAX_LEGS = 6" in javascript
    assert "Choose the picks you want." in javascript
    assert "Choose only one pick from the same game" not in javascript
    assert "Use ${sportsbookLabel(first)} for every leg" not in javascript
    assert "/api/odin-parlay?" in javascript
    assert "ODIN PROBABILITY" in javascript
    assert "ODIN ODDS" in javascript
    assert "ODIN FAIR" not in javascript
    assert "YOUR PARLAY" in javascript
    assert "parlayDockCount" in javascript
    assert 'scrollIntoView({behavior:"smooth", block:"start"})' in javascript
    parlay_source=inspect.getsource(custom_parlay_module)
    assert "mode=ro&immutable=1" in parlay_source


def test_payoff_calculators_cover_singles_custom_and_published_parlays():
    root=Path(__file__).parent
    javascript=(root/"static"/"app.js").read_text(encoding="utf-8")
    for required in (
        "PAYOFF CALCULATOR","BET AMOUNT","TOTAL PAYOUT","PROFIT",
        'calculatorMarkup(`single:${id}`',
        'calculatorMarkup(`custom:${customParlayIds.join("|")}`',
        'calculatorMarkup(`published:${index}`',
        "const openCalculatorIds = new Set()",
        "function rememberOpenCalculators()",
        'openCalculatorIds.has(key) ? " open" : ""',
    ):
        assert required in javascript
    calculator=root/"static"/"parlay-calculator.js"
    script=f"""
const c=require({json.dumps(str(calculator))});
const a=c.calculateParlayReturn(100,c.americanToDecimal(-200));
const b=c.calculateParlayReturn(50,c.americanToDecimal(213));
const six=c.combineAmericanPrices([-110,-110,-110,-110,-110,-110]);
if(a.totalReturn!==150 || a.profit!==50) process.exit(1);
if(b.totalReturn!==156.5 || b.profit!==106.5) process.exit(2);
if(!six.valid || six.legCount!==6) process.exit(3);
"""
    result=subprocess.run(["node","-e",script],capture_output=True,text=True)
    assert result.returncode==0,result.stderr


def test_static_championship_claims_replaced_with_live_model_integrity():
    root=Path(__file__).parent
    html=(root/"static"/"index.html").read_text(encoding="utf-8")
    css=(root/"static"/"style.css").read_text(encoding="utf-8")
    script=(root/"static"/"app.js").read_text(encoding="utf-8")
    for key in ("sourceModel","sourceMatch","reportId","sourceServer",
                "learningState","betCalibration","sourceOddsTime","guideSims"):
        assert f'id="{key}"' in html
        assert f'$("{key}")' in script
    for bad in ("500,000 FULL-SEASON SIMULATIONS","19.12%","31.27%",
                "SUPER BOWL CHAMPION","Seattle Seahawks","20.33%"):
        assert bad not in html
    assert "live-integrity" in css
    assert "setInterval(refresh, 60000)" in script


def test_ambient_runes_are_vector_only_motion_safe_and_noninteractive():
    root=Path(__file__).parent
    html=(root/"static"/"index.html").read_text(encoding="utf-8")
    css=(root/"static"/"style.css").read_text(encoding="utf-8")
    assert '<div class="ambient-runes" aria-hidden="true">' in html
    assert html.count('class="ambient-rune rune-') == 10
    assert html.count('viewBox="0 0 64 96" focusable="false"') == 10
    assert html.count('class="rune-shape" pathLength="100"') == 10
    assert html.count('class="rune-spark" pathLength="100"') == 10
    assert "ᚨ" not in html and "ᛏ" not in html and "ᚲ" not in html
    for required in (
        ".ambient-runes{position:fixed","pointer-events:none",
        "@keyframes rune-drift","@keyframes rune-awaken","@keyframes rune-fuse",
        "stroke-dasharray:1.2 98.8","stroke-dashoffset:100",
        "drop-shadow(0 0 24px currentColor)",
        "@media(max-width:700px)","@media(prefers-reduced-motion:reduce)",
        ".app{position:relative;z-index:1}",
    ):
        assert required in css


def test_saved_parlays_have_twenty_pick_limit_and_roll_over_each_tuesday():
    root=Path(__file__).parent
    html=(root/"static"/"index.html").read_text(encoding="utf-8")
    javascript=(root/"static"/"app.js").read_text(encoding="utf-8")
    css=(root/"static"/"style.css").read_text(encoding="utf-8")
    for required in (
        "Saved Parlays","Saved on this device until Tuesday.",
        'id="savedParlayCount"','id="savedParlayCards"',
        "Save Parlay","compare up to 20 parlays until Tuesday",
    ):
        assert required in html
    for required in (
        'SAVED_PARLAYS_STORAGE_KEY = "odin:nfl:saved-parlays:v1"',
        "MAX_SAVED_PARLAYS = 20",
        "function parlayWeekKey(","function loadSavedParlays(",
        "function persistSavedParlays()","function saveCustomParlay()",
        "function renderSavedParlays()","data-save-custom",
        "data-saved-delete","savedParlays.unshift(",
        "date.getDay() + 5","calculatorMarkup(`saved:${item.id}`",
        ").slice(0, MAX_SAVED_PARLAYS)",
        "savedParlays.length >= MAX_SAVED_PARLAYS",
        "You can save up to 20 parlays each week.",
    ):
        assert required in javascript
    assert "saved-parlay-cards" in css


def test_how_it_works_page_explains_the_real_odin_flow_in_plain_language():
    html=(Path(__file__).parent/"static"/"index.html").read_text(encoding="utf-8")
    for required in (
        'data-tab="guide"', 'id="guide"', "How to Use ODIN", "Build a parlay",
        "Read each pick", "How ODIN calculates a game",
        "How ODIN calculates a parlay", 'id="guideSims"',
        "keeping ODIN .3 as the foundation", "Moneyline", "Spread",
        "Over/Under", "listed total",
        "Payoff calculator", "total payout and profit",
    ):
        assert required in html
    guide_html=html[html.index('<section id="guide"'):]
    for forbidden in (
        "provenance", "operator", "canonical", "no-vig", "fair odds",
        "market source", "sportsbook",
    ):
        assert forbidden not in guide_html.lower()


def test_forgefront_attribution_uses_verified_customer_links_once():
    html=(Path(__file__).parent/"static"/"index.html").read_text(encoding="utf-8")
    assert html.count("A <a ") == 1
    assert 'href="https://forgefront-systems.vercel.app/"' in html
    assert 'href="https://forgefront-systems.vercel.app/products.html"' in html
    assert "A ForgeFront System by Wake Industries" not in html
    assert html.count('target="_blank" rel="noopener noreferrer"') == 2


def test_custom_parlay_endpoint_only_accepts_current_odin_picks(monkeypatch):
    monkeypatch.setattr(
        "odin_control._latest_report",
        lambda: (None, {
            "model_picks": [
                {"pick_id":"model:g1:winner","game_id":"g1","selection":"H1","home":"H1","away":"A1","win_probability":.6},
                {"pick_id":"model:g2:winner","game_id":"g2","selection":"H2","home":"H2","away":"A2","win_probability":.6},
                {"pick_id":"model:g3:winner","game_id":"g3","selection":"H3","home":"H3","away":"A3","win_probability":.6},
            ],
            "straight_picks": [
                {"decision_id":"spread-g1","game_id":"g1","market_type":"spreads","selection":"H1","line":-3.5,"fair_probability":.6,"odin_fair_american":-150},
            ],
        }),
    )
    monkeypatch.setattr(
        "odin_control.quote_published_parlay",
        lambda path, ids: {
            "valid":True, "leg_count":len(ids), "joint_probability":.25,
            "push_probability":0.0, "fair_decimal":4.0, "fair_american":300,
        },
    )
    quote=custom_parlay_snapshot(["model:g1:winner", "spread-g1"])
    assert {key:quote[key] for key in ("valid","leg_count","odin_probability","push_probability","odin_odds")} == {
        "valid":True, "leg_count":2, "odin_probability":.25,
        "push_probability":0.0, "odin_odds":300,
    }
    assert quote["price_source"]=="ODIN_SIMULATION_ESTIMATE_NOT_SPORTSBOOK"
    try:
        custom_parlay_snapshot(["model:g1:winner", "outside"])
    except ValueError as exc:
        assert str(exc) == "One or more picks are no longer available. Choose your picks again."
    else:
        raise AssertionError("non-current pick was accepted")
    assert "/api/odin-parlay" in ALLOWED_GET_PATHS


def test_public_singles_include_real_moneyline_spread_and_total_without_market_metadata():
    report={
        "model_picks":[{
            "pick_id":"model:g1:winner","game_id":"g1","away":"A1","home":"H1",
            "selection":"H1","win_probability":.61,"push_probability":.01,
            "odin_odds":-159,"expected_margin":4.2,"fair_total":45.3,
            "expected_home_score":24.75,"expected_away_score":20.55,
        }],
        "straight_picks":[
            {"decision_id":"spread","game_id":"g1","market_type":"spreads","selection":"H1",
             "line":-3.5,"fair_probability":.56,"push_probability":0,"odin_fair_american":-127,
             "sportsbook":"hidden","price_american":-110,"edge":.04,"ev":.08},
            {"decision_id":"total","game_id":"g1","market_type":"totals","selection":"Over",
             "line":44.5,"fair_probability":.55,"push_probability":.01,"odin_fair_american":-125},
            {"decision_id":"losing-side","game_id":"g1","market_type":"spreads","selection":"A1",
             "line":3.5,"fair_probability":.45,"push_probability":0,"odin_fair_american":122},
        ],
    }
    singles=_published_singles(report)
    labels = {(item["pick_type"],item["label"]) for item in singles}
    assert labels == {
        ("Moneyline","H1 to win"),("Spread","H1 -3.5"),
        ("Over/Under","Over 44.5"),("Spread","A1 +3.5"),
    }
    assert len(singles)==4
    # Operator view may show a priced edge; the public proxy must remove it.
    public=public_status_payload({"ok":True,"report":{"singles":singles}})
    assert all(
        not {"sportsbook","price_american","market_probability","edge","ev","book"}.intersection(item)
        for item in public["report"]["singles"]
    )



def test_parlay_calculator_returns_total_and_profit_for_each_ticket():
    calculator = Path(__file__).parent / "static" / "parlay-calculator.js"
    script = (
        f"const c=require({json.dumps(str(calculator))});"
        "console.log(JSON.stringify(["
        "c.calculateParlayReturn(10,6.89),"
        "c.calculateParlayReturn(10,7.328695652173913),"
        "c.calculateParlayReturn('',6.89),"
        "c.calculateParlayReturn(-5,6.89)"
        "]));"
    )
    result = subprocess.run(
        ["node", "-e", script], capture_output=True, text=True, check=True
    )
    valid, hidden_precision, empty, negative = json.loads(result.stdout)
    assert valid == {"valid": True, "totalReturn": 68.9, "profit": 58.9}
    assert hidden_precision == {"valid": True, "totalReturn": 73.29, "profit": 63.29}
    assert empty == {"valid": False, "totalReturn": 0, "profit": 0}
    assert negative == {"valid": False, "totalReturn": 0, "profit": 0}


def test_dashboard_keeps_published_picks_during_model_transition(monkeypatch):
    import odin_control
    report = {
        "season_type":"REG","week":5,"generated_at_utc":"2026-10-08T06:00:00Z",
        "model_version":"nfl-core-baseline-0.3+adaptive-old",
        "core_model_version":"nfl-core-baseline-0.3",
        "learning_version":"adaptive-old","learning_applied":True,
        "games":[{"game_id":"g1"}],
        "model_picks":[{"game_id":"g1","selection":"H1","win_probability":.65}],
        "straight_picks":[],
        "parlays":{"2":{"legs":[],"odin_probability":.35,"odin_odds":186}},
    }
    monkeypatch.setattr(odin_control,"_latest_report",lambda:(None,report))
    monkeypatch.setattr(odin_control,"_active_learning_version",lambda:"adaptive-new")
    monkeypatch.setattr(odin_control,"_published_performance",lambda:{})
    payload=odin_control.snapshot()
    assert payload["ok"] is True
    assert payload["stale_model"] is True
    assert len(payload["report"]["singles"]) == 1
    assert len(payload["report"]["parlays"]) == 1
    assert payload["report"]["source_version_match"] is False


def test_dashboard_recovers_when_report_matches_active_model(monkeypatch):
    import odin_control
    report={
        "season_type":"REG","week":5,"generated_at_utc":"2026-10-08T07:00:00Z",
        "model_version":"core+adaptive-new","learning_version":"adaptive-new",
        "learning_applied":True,"games":[{"game_id":"g1"}],
        "model_picks":[{"game_id":"g1","selection":"H1","win_probability":.65}],
        "straight_picks":[],"parlays":{},
    }
    monkeypatch.setattr(odin_control,"_latest_report",lambda:(None,report))
    monkeypatch.setattr(odin_control,"_active_learning_version",lambda:"adaptive-new")
    monkeypatch.setattr(odin_control,"_published_performance",lambda:{})
    payload=odin_control.snapshot()
    assert payload["ok"] is True
    assert payload["report"]["source_version_match"] is True
    assert len(payload["report"]["singles"]) == 1


def test_public_facade_keeps_source_signature_but_redacts_proprietary_model_and_books():
    data=public_status_payload({"ok":True,"report":{
      "model_version":"VERY_PRIVATE_INTERNAL_WEIGHTS",
      "model_id":"public-fingerprint",
      "report_id":"report-abc",
      "source_version_match":True,
      "performance":{"total_wins":33,"total_losses":23},
      "singles":[{"selection":"NO","odin_probability":.45,
                  "ev":.2,"edge":.03,"book":"internal-book",
                  "price_american":110,"sportsbook":"private-book","market_probability":.4}],
    }})
    assert data["report"]["model_id"] == "public-fingerprint"
    assert data["report"]["report_id"] == "report-abc"
    assert "model_version" not in data["report"]
    assert "internal-book" not in json.dumps(data)
    assert "private-book" not in json.dumps(data)
    assert data["report"]["singles"][0]["odin_probability"] == .45


def test_dashboard_refresh_is_not_disabled_while_parlay_is_selected():
    script=(Path(__file__).parent/"static/app.js").read_text()
    assert "setInterval(refresh, 60000)" in script
    assert "if (!customParlayIds.length) refresh()" not in script
    assert 'document.addEventListener("visibilitychange"' in script
    assert "currentReportId" in script
    assert "renderPerformance(report.performance)" in script
    assert "sourceNumber(input)" in script


def test_futures_only_display_actual_model_matched_500k_run(tmp_path,monkeypatch):
    import odin_control
    from pathlib import Path
    monkeypatch.setattr(odin_control,"REPORTS",tmp_path)
    version="core+adaptive-test-active"
    top=[{"team":"SEA","champion_probability":.38}]
    top.extend({"team":f"TEAM{i}","champion_probability":.02} for i in range(31))
    payload={
        "active_odin_model":version,
        "published_week5_sha256":"exact-immutable-report-hash",
        "created_at_utc":"2026-10-08T10:00:00Z",
        "source_schedule_verified_count":272,
        "espn_final_scores_crosschecked_with_odin":64,
        "future_regular_games":208,
        "top_contenders":top,
        "simulations":{"total_simulations":500000,"matchup_probability":{"SEA vs BUF":.08}},
    }
    (tmp_path/"season-outlook-2026.json").write_text(json.dumps(payload))
    result=odin_control._current_futures({"model_version":version},"exact-immutable-report-hash",False)
    assert result["valid"] and result["simulation_count"]==500000
    assert result["favorite"]["team"]=="SEA"
    assert result["most_likely_matchup"]["teams"]=="SEA vs BUF"
    assert result["verified_completed_scores"]==64
    assert not odin_control._current_futures({"model_version":version},"other-report",False)["valid"]
    assert not odin_control._current_futures({"model_version":"prior-model"},"exact-immutable-report-hash",False)["valid"]
    assert not odin_control._current_futures({"model_version":version},"exact-immutable-report-hash",True)["valid"]


def test_superbowl_widget_has_no_fabricated_champion(monkeypatch):
    from pathlib import Path
    root=Path(__file__).parent
    page=(root/"static/index.html").read_text()
    js=(root/"static/app.js").read_text()
    assert 'id="sbFavorite"' in page
    assert 'id="sbTopTeams"' in page
    assert "500,000 FULL-SEASON SIMULATIONS" not in page
    assert "function renderSeasonOutlook" in js
    assert "renderSeasonOutlook(report.season_outlook)" in js
    assert 'id="performanceWeeks"' in page
    assert "summary.weekly" in js


def test_futures_readonly_payload_is_projection_metadata_not_proprietary_math():
    public=public_status_payload({"ok":True,"report":{
        "season_outlook":{
            "valid":True,"favorite":{"team":"SEA","champion_probability":.15},
            "simulation_count":500000,"model_id":"public-fingerprint",
        },
        "model_version":"SECRET_PROPRIETARY_WEIGHTS",
        "singles":[],
    }})
    assert public["report"]["season_outlook"]["favorite"]["team"]=="SEA"
    assert "model_version" not in public["report"]
    assert "SECRET_PROPRIETARY_WEIGHTS" not in json.dumps(public)


def test_unrequested_odds_warning_card_is_absent():
    from pathlib import Path
    root=Path(__file__).parent
    html=(root/"static/index.html").read_text()
    script=(root/"static/app.js").read_text()
    style=(root/"static/style.css").read_text()
    assert 'id="oddsEvidenceState"' not in html
    assert "oddsEvidence" not in script
    assert ".odds-evidence-banner" not in style
    assert 'id="superbowlLiveTitle"' in html
    assert 'id="runButton"' in html or "RUN NFL ENGINE" in html


def test_odin_locks_are_engine_published_and_expire_at_kickoff():
    from odin_control import _published_locks
    from datetime import datetime, timezone, timedelta
    future=(datetime.now(timezone.utc)+timedelta(days=3)).isoformat().replace("+00:00","Z")
    past=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat().replace("+00:00","Z")
    source=[{
        "pick_id":f"model:2026_05_g{i}:winner","game_id":f"2026_05_g{i}",
        "selection":f"T{i}","win_probability":probability,
        "confidence":"STRONG MODEL PICK",
    } for i,probability in enumerate([.71,.66,.63],1)]
    legs=[{"pick_id":x["pick_id"],"game_id":x["game_id"],
           "selection":x["selection"],"odin_probability":x["win_probability"],
           "kickoff_at_utc":future} for x in source]
    ticket=lambda n:{"legs":legs[:n],"odin_probability":.4 if n==2 else .3}
    report={
        "model_picks":source,
        "parlays":{"2":{"legs":[{"pick_id":x["pick_id"]} for x in legs[:2]],"odin_probability":.4},
                   "3":{"legs":[{"pick_id":x["pick_id"]} for x in legs],"odin_probability":.3}},
        "lock_picks":{"single":legs[0],"parlay_2":ticket(2),"parlay_3":ticket(3)},
    }
    good=_published_locks(report)
    assert good["single"] and good["parlay_2"] and good["parlay_3"]
    report["lock_picks"]["single"]=dict(legs[0],kickoff_at_utc=past)
    assert _published_locks(report)["single"] is None
    report["lock_picks"]["parlay_3"]=dict(ticket(3),legs=[*legs[:2],dict(legs[2],kickoff_at_utc=past)])
    assert _published_locks(report)["parlay_3"] is None
    report["lock_picks"]["parlay_2"]["odin_probability"]=.9
    assert _published_locks(report)["parlay_2"] is None


def test_lock_section_only_renders_engine_values_with_no_new_betting_math():
    from pathlib import Path
    root=Path(__file__).parent
    page=(root/"static/index.html").read_text()
    js=(root/"static/app.js").read_text()
    assert 'id="odinLocksTitle"' in page
    assert 'id="odinLockCards"' in page
    assert "LOCK 2-PICK PARLAY" in js and "LOCK 3-PICK PARLAY" in js
    assert "renderLockPicks(verified ? report.lock_picks : null)" in js
    assert "renderLockPicks(null)" in js
    assert "STRONG MODEL PICK" not in js
    assert "Lock denotes ODIN" not in page  # exact uppercase heading, explanatory prose deliberately not falsely guarantees


def test_public_api_includes_odin_published_locks_without_new_math():
    from odin_public import public_status_payload
    locks={"single":{"selection":"NE","odin_probability":.71},"parlay_2":None,"parlay_3":None}
    exposed=public_status_payload({"ok":True,"report":{"singles":[],"lock_picks":locks}})
    assert exposed["report"]["lock_picks"]==locks


def test_legacy_report_locks_are_attached_only_to_its_exact_sha256(monkeypatch,tmp_path):
    from odin_control import _get_engine_published_lock_source
    import odin_control
    monkeypatch.setattr(odin_control,"REPORTS",tmp_path)
    report={"model_version":"core+odin-adaptive","week":5,
            "generated_at_utc":"2026-10-08T23:08:38Z"}
    bundle={"source":"ODIN_ENGINE_PUBLISHED_REPORT_LOCKS",
            "report_sha256":"correct-hash","model_version":report["model_version"],
            "report_generated_at_utc":report["generated_at_utc"],"week":5,
            "lock_picks":{"single":{"selection":"NE"},"parlay_2":None,"parlay_3":None}}
    (tmp_path/"current-lock-picks.json").write_text(json.dumps(bundle))
    assert _get_engine_published_lock_source(report,"correct-hash")["single"]["selection"]=="NE"
    assert _get_engine_published_lock_source(report,"other-hash") is None
    assert _get_engine_published_lock_source(dict(report,model_version="new-model"),"correct-hash") is None
    assert _get_engine_published_lock_source(report,None) is None
    assert _get_engine_published_lock_source(dict(report,lock_picks={"single":None}),"other-hash")=={"single":None}


def test_active_learning_version_closes_its_sqlite_connection(monkeypatch, tmp_path):
    """Regression (FIX_LOG 22): each /api/status call leaked one sqlite fd until the 128-fd sandbox limit."""
    import os
    import sqlite3 as _sqlite3
    import odin_control
    db_dir = tmp_path / "data"
    db_dir.mkdir()
    con = _sqlite3.connect(db_dir / "odin_nfl.sqlite3")
    con.execute("CREATE TABLE model_versions (version TEXT, status TEXT, model_type TEXT, created_at TEXT)")
    con.execute("INSERT INTO model_versions VALUES ('v-test','active','adaptive_factor','2026-01-01')")
    con.commit()
    con.close()
    monkeypatch.setattr(odin_control, "ODIN_ROOT", tmp_path)
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(40):
        assert odin_control._active_learning_version() == "v-test"
    assert len(os.listdir("/proc/self/fd")) <= before + 2


def test_status_label_does_not_claim_uncalibrated_when_report_unreadable():
    import inspect as _inspect
    import odin_control
    src = _inspect.getsource(odin_control)
    assert '"UNVERIFIED (published report unreadable)"' in src
