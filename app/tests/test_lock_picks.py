from datetime import datetime, timedelta, timezone
from odin_nfl.lock_picks import select_lock_picks, kickoff_utc


def fixture_model_and_parlays(start=None):
    timestamp = start or datetime(2026, 10, 8, 12, tzinfo=timezone.utc)
    future = "2026-10-11T13:00:00"
    source = []
    for i, (team, p) in enumerate([("NE", .71416), ("NYJ", .64826), ("HOU", .628796), ("SEA", .618792)]):
        source.append({
            "pick_id":f"model:2026_05_{team}:winner",
            "game_id":f"2026_05_{team}",
            "away":"LV","home":team,"selection":team,
            "win_probability":p,
            "push_probability":.02,
            "odin_odds":-200,
            "confidence":"STRONG MODEL PICK" if p >= .62 else "MODEL PICK",
        })
    fixtures = {x["game_id"]:future for x in source}
    parlay = {}
    for n in (2,3):
        parlay[str(n)] = {
            "legs":[{"pick_id":x["pick_id"]} for x in source[:n]],
            "odin_probability": .4629613616 if n == 2 else .2911082523286335,
            "odin_odds": 107 if n == 2 else 244,
            "push_probability":.04,
            "calibration_status":"VALIDATED",
            "dependence_method":"unverified_independence_product",
        }
    return source, fixtures, parlay, timestamp.isoformat().replace("+00:00","Z")


def test_engine_publishes_single_two_and_three_only_using_original_model_parlays():
    rows, times, parlays, now = fixture_model_and_parlays()
    locks = select_lock_picks(rows,parlays,times,generated_at_utc=now)
    assert locks["method"]=="ODIN_WIN_PROBABILITY"
    assert "confidence_threshold" not in locks
    assert locks["single"]["selection"]=="NE"
    assert locks["single"]["odin_probability"]==.71416
    assert [x["selection"] for x in locks["parlay_2"]["legs"]]==["NE","NYJ"]
    assert [x["selection"] for x in locks["parlay_3"]["legs"]]==["NE","NYJ","HOU"]
    assert locks["parlay_2"]["odin_probability"]==parlays["2"]["odin_probability"]
    assert locks["parlay_3"]["odin_probability"]==parlays["3"]["odin_probability"]
    assert locks["parlay_2"]["odin_odds"]==parlays["2"]["odin_odds"]
    assert not locks["parlay_2"]["bookmaker_odds_verified"]
    assert locks["parlay_2"]["dependence_method"]=="unverified_independence_product"


def test_engine_never_creates_parlay_that_canonical_model_did_not_publish():
    picks, times, parlays, stamp=fixture_model_and_parlays()
    parlays["2"]["legs"][1]["pick_id"]="OTHER_LEG"
    locks=select_lock_picks(picks,parlays,times,generated_at_utc=stamp)
    assert locks["single"]["selection"]=="NE"
    assert locks["parlay_2"] is None
    assert locks["parlay_3"] is not None


def test_pick_labels_do_not_exclude_and_started_games_are_not_reselected():
    picks,times,parlays,stamp=fixture_model_and_parlays()
    for p in picks[:3]:p["confidence"]="MODEL PICK"
    locks=select_lock_picks(picks,parlays,times,generated_at_utc=stamp)
    assert locks["single"]["selection"] == "NE"
    assert locks["parlay_2"] is not None and locks["parlay_3"] is not None
    picks,times,parlays,stamp=fixture_model_and_parlays()
    times[picks[0]["game_id"]]="2026-10-08T06:30:00"
    locks=select_lock_picks(picks,parlays,times,generated_at_utc=stamp)
    assert locks["single"]["selection"]=="NYJ"
    assert locks["parlay_2"] is None
    assert locks["parlay_3"] is None


def test_engine_uses_eastern_timezone_for_stored_naive_kickoff():
    assert kickoff_utc("2026-10-11T13:00:00")=="2026-10-11T17:00:00Z"


def test_probability_threshold_does_not_withhold_selection():
    picks,times,parlays,stamp=fixture_model_and_parlays()
    picks[2]["win_probability"]=.61999
    locks=select_lock_picks(picks,parlays,times,generated_at_utc=stamp)
    assert locks["parlay_2"] is not None
    assert locks["parlay_3"] is not None


def test_calibration_label_does_not_withhold_published_parlay():
    picks,times,parlays,stamp=fixture_model_and_parlays()
    for n in ("2","3"):
        parlays[n]["calibration_status"]="UNVALIDATED"
    locks=select_lock_picks(picks,parlays,times,generated_at_utc=stamp)
    assert locks["single"]["selection"]=="NE"
    assert locks["parlay_2"] is not None and locks["parlay_3"] is not None
    assert "parlay_2_watchlist" not in locks
    assert "parlay_3_watchlist" not in locks
