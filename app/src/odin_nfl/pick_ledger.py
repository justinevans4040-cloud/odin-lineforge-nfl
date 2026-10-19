"""ODIN immutable published-pick evidence and grading."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from .temporal import as_utc


def canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def stamp():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def score(db, part):
    game = db.one("SELECT home_team,away_team FROM games WHERE game_id=?", (part["game_id"],))
    final = db.one("SELECT actual_home,actual_away FROM settlements WHERE game_id=? ORDER BY revision DESC LIMIT 1", (part["game_id"],))
    if not game or not final:
        return None
    h, a = int(final["actual_home"]), int(final["actual_away"])
    home, away = game["home_team"], game["away_team"]
    cat, selection, line = part["category"], part["selection"], part.get("line")
    if cat in ("winner", "h2h"):
        winner = home if h > a else away if a > h else None
        return "PUSH" if winner is None else "WIN" if selection == winner else "LOSS"
    if cat == "spreads":
        if selection not in (home, away) or line is None:
            return None
        val = (h-a if selection == home else a-h) + float(line)
    elif cat == "totals":
        if line is None or str(selection).lower() not in ("under", "over"):
            return None
        val = (h+a-float(line)) * (1 if str(selection).lower() == "over" else -1)
    else:
        return None
    return "WIN" if val > 0 else "LOSS" if val < 0 else "PUSH"


def entries(report):
    for p in report.get("model_picks", []):
        yield dict(game_id=p["game_id"], category="winner", selection=p["selection"],
                   fair_probability=p.get("win_probability"), line=None, price_american=None)
    for p in report.get("straight_picks", []):
        if p.get("market_type") in ("h2h", "spreads", "totals"):
            yield dict(game_id=p["game_id"], category=p["market_type"], selection=p["selection"],
                       fair_probability=p.get("fair_probability"), line=p.get("line"),
                       price_american=p.get("price_american"), sportsbook=p.get("sportsbook"))
    for n, p in (report.get("parlays") or {}).items():
        if not p or not (2 <= int(n) <= 6):
            continue
        legs = []
        for leg in p.get("legs", []):
            ident, label = str(leg.get("pick_id", "")), str(leg.get("label", ""))
            if not (ident.startswith("model:") and ident.endswith(":winner") and label.endswith(" to win")):
                legs = []
                break
            legs.append(dict(game_id=ident[6:-7], category="winner", selection=label[:-7].split()[-1], line=None))
        if len(legs) == int(n):
            yield dict(game_id=legs[0]["game_id"], category="parlay_"+str(n), selection="PARLAY",
                       legs=legs, fair_probability=p.get("odin_probability"), line=None, price_american=None)


class PublishedPickLedger:
    def __init__(self, db, reports_dir):
        self.db, self.reports_dir = db, Path(reports_dir)

    def ingest(self):
        paths = sorted(set(self.reports_dir.glob("????-REG-week-*.json")) |
                       set((self.reports_dir / "history").glob("*.json")))
        added = 0
        for path in paths:
            try:
                report = json.loads(path.read_text(encoding="utf-8"))
                season = int(report.get("season") or path.name[:4])
                week = int(report["week"])
                generated = str(report["generated_at_utc"])
                model = str(report.get("model_version", "unknown"))
                as_utc(generated)
            except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                continue
            if report.get("season_type", "REG") != "REG":
                continue
            for entry in entries(report):
                legs = entry.get("legs") or [entry]
                games = [self.db.one("SELECT commence_time,season,week FROM games WHERE game_id=?", (leg["game_id"],)) for leg in legs]
                if any(game is None for game in games):
                    continue
                # A report cannot silently misattribute another season or week.
                # Prevents a future opponent/result from entering historical performance.
                if any(int(game["season"]) != season or int(game["week"]) != week for game in games):
                    continue
                try:
                    kickoff = min(as_utc(game["commence_time"], kickoff=True) for game in games)
                except ValueError:
                    continue
                ident = hashlib.sha256(canon([season, week, generated, model, entry]).encode()).hexdigest()
                with self.db.transaction() as con:
                    row = con.execute(
                        """INSERT OR IGNORE INTO published_predictions
                        (pick_id,season,week,game_id,category,report_generated_at,kickoff_at,
                         model_version,selection_json,price_american,fair_probability,source_file,created_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (ident, season, week, entry["game_id"], entry["category"], generated,
                         kickoff.isoformat().replace("+00:00", "Z"), model, canon(entry),
                         entry.get("price_american"), entry.get("fair_probability"), str(path), stamp()),
                    )
                    added += int(row.rowcount > 0)
        return added

    def grade(self):
        counted = {"WIN": 0, "LOSS": 0, "PUSH": 0, "PENDING": 0,
                   "EXCLUDED_LATE": 0, "EXCLUDED_INVALID_PROVENANCE": 0}
        for row in self.db.all("SELECT * FROM published_predictions"):
            p = json.loads(row["selection_json"])
            late = as_utc(row["report_generated_at"]) >= as_utc(row["kickoff_at"])
            # Fundamental chronology: the model referenced in a publication
            # must actually have existed when that publication was generated.
            # In particular ODIN's July 28 Week 1 report falsely references
            # the adaptive model first created on September 15, 2026.
            model=str(row["model_version"])
            version=model.split("+",1)[1] if "+" in model else None
            model_in_future=False
            if version is not None and version.startswith('adaptive-factors-'):
                known=self.db.one(
                    "SELECT created_at FROM model_versions WHERE version=?", (version,)
                )
                model_in_future=(known is None or as_utc(str(known["created_at"])) >
                                 as_utc(row["report_generated_at"]))
            if model_in_future:
                # Preserve compatibility with existing persisted CHECK enum:
                # store the excluded grade, annotate reason precisely, and
                # count it in its OWN provenance-failure category (not late).
                result = "EXCLUDED_LATE"
                reason = "EXCLUDED_INVALID_PROVENANCE"
            elif late:
                result = "EXCLUDED_LATE"
                reason = "EXCLUDED_LATE"
            else:
                reason = None
                grades = [score(self.db, leg) for leg in (p.get("legs") or [p])]
                # A parlay is irreversibly lost once ANY leg loses; an
                # outstanding leg must not hide a known losing selection.
                result = ("LOSS" if "LOSS" in grades else "PENDING" if None in grades
                          else "PUSH" if "PUSH" in grades else "WIN")
            profit = None
            odds = row["price_american"]
            if odds is not None and row["category"] in ("h2h", "spreads", "totals"):
                if result == "WIN":
                    profit = (odds / 100 if odds > 0 else 100 / abs(odds))
                elif result == "LOSS":
                    profit = -1.0
                elif result == "PUSH":
                    profit = 0.0
            with self.db.transaction() as con:
                con.execute(
                    """INSERT INTO prediction_grades(pick_id,grade,graded_at,unit_profit,details_json)
                    VALUES(?,?,?,?,?) ON CONFLICT(pick_id) DO UPDATE SET
                    grade=excluded.grade,graded_at=excluded.graded_at,
                    unit_profit=excluded.unit_profit,details_json=excluded.details_json""",
                    (row["pick_id"], result, stamp(), profit,
                     canon({"selection": p, "pregame": not late and not model_in_future,
                            "exclusion_reason": reason,
                            "model_existed_at_publication": not model_in_future})),
                )
            counted[reason or result] += 1
        return counted

    def summary(self):
        rows = self.db.all(
            """WITH ranked AS (
            SELECT p.category,g.grade,g.unit_profit,ROW_NUMBER() OVER (
            PARTITION BY p.season,p.week,p.game_id,p.category,
              json_extract(p.selection_json,'$.selection'),
              COALESCE(CAST(json_extract(p.selection_json,'$.line') AS TEXT),'NO_LINE'),
              COALESCE(json_extract(p.selection_json,'$.legs'),'NO_LEGS')
            ORDER BY p.report_generated_at DESC,p.pick_id DESC) AS rn
            FROM published_predictions p JOIN prediction_grades g ON p.pick_id=g.pick_id
            WHERE g.grade IN ('WIN','LOSS','PUSH'))
            SELECT category,
            SUM(CASE WHEN grade='WIN' THEN 1 ELSE 0 END) wins,
            SUM(CASE WHEN grade='LOSS' THEN 1 ELSE 0 END) losses,
            SUM(CASE WHEN grade='PUSH' THEN 1 ELSE 0 END) pushes,
            SUM(unit_profit) unit_profit
            FROM ranked WHERE rn=1 GROUP BY category ORDER BY category"""
        )
        return [dict(x) for x in rows]

    def weekly_summary(self):
        """Latest distinct published positions, by week, with provenance exclusions."""
        rows = self.db.all(
            """WITH ranked AS (
              SELECT p.season,p.week,g.grade,g.details_json,
               ROW_NUMBER() OVER (
                 PARTITION BY p.season,p.week,p.game_id,p.category,
                  json_extract(p.selection_json,'$.selection'),
                  COALESCE(CAST(json_extract(p.selection_json,'$.line') AS TEXT),'NO_LINE'),
                  COALESCE(json_extract(p.selection_json,'$.legs'),'NO_LEGS')
                 ORDER BY p.report_generated_at DESC,p.pick_id DESC
               ) AS rn
              FROM published_predictions p
              JOIN prediction_grades g ON g.pick_id=p.pick_id
              WHERE p.season=2026 AND p.week BETWEEN 1 AND 18
            )
            SELECT season,week,grade,details_json FROM ranked WHERE rn=1
            ORDER BY season,week"""
        )
        scores={}
        for row in rows:
            key=int(row["week"])
            item=scores.setdefault(key,{
                "season":int(row["season"]),"week":key,
                "wins":0,"losses":0,"pushes":0,
                "pending":0,"excluded_late":0,"excluded_invalid_provenance":0,
            })
            grade=str(row["grade"])
            if grade == "WIN":item["wins"]+=1
            elif grade == "LOSS":item["losses"]+=1
            elif grade == "PUSH":item["pushes"]+=1
            elif grade == "PENDING":item["pending"]+=1
            else:
                reason=json.loads(row["details_json"]).get("exclusion_reason")
                if reason=="EXCLUDED_INVALID_PROVENANCE":
                    item["excluded_invalid_provenance"]+=1
                else:item["excluded_late"]+=1
        for item in scores.values():
            denominator=item["wins"]+item["losses"]
            item["win_percentage"]=round(100*item["wins"]/denominator,2) if denominator else None
        return list(scores.values())


    def all_recorded_summary(self, season=2026):
        """Grade every distinct recorded selection for display, regardless of model chronology.

        Audit/pregame grade records are never rewritten here. Identical positions in
        multiple report snapshots count once; different selections and lines count.
        """
        rows = self.db.all(
            """WITH ranked AS (
              SELECT p.*, ROW_NUMBER() OVER (
                PARTITION BY p.season,p.week,p.game_id,p.category,
                  json_extract(p.selection_json,'$.selection'),
                  COALESCE(CAST(json_extract(p.selection_json,'$.line') AS TEXT),'NO_LINE'),
                  COALESCE(json_extract(p.selection_json,'$.legs'),'NO_LEGS')
                ORDER BY p.report_generated_at DESC,p.pick_id DESC
              ) rn FROM published_predictions p WHERE p.season=?
            ) SELECT * FROM ranked WHERE rn=1 ORDER BY season,week,category""",
            (int(season),),
        )
        by_category, by_week = {}, {}
        counts = {"WIN":0, "LOSS":0, "PUSH":0, "PENDING":0}
        provenance = {"recorded_after_kickoff":0, "model_timestamp_conflict":0}

        def empty(category=None):
            return {"category":category, "wins":0, "losses":0, "pushes":0, "pending":0, "total":0}

        def add(bucket, result):
            bucket[{"WIN":"wins","LOSS":"losses","PUSH":"pushes","PENDING":"pending"}[result]] += 1
            bucket["total"] += 1

        for row in rows:
            selection = json.loads(row["selection_json"])
            leg_results = [score(self.db, part) for part in (selection.get("legs") or [selection])]
            result = ("LOSS" if "LOSS" in leg_results else "PENDING" if None in leg_results
                      else "PUSH" if "PUSH" in leg_results else "WIN")
            counts[result] += 1
            category, week = str(row["category"]), int(row["week"])
            add(by_category.setdefault(category,empty(category)),result)
            weekly = by_week.setdefault(week,dict(empty(),season=int(row["season"]),week=week,categories={}))
            add(weekly,result)
            add(weekly["categories"].setdefault(category,empty(category)),result)
            if as_utc(row["report_generated_at"]) >= as_utc(row["kickoff_at"]):
                provenance["recorded_after_kickoff"] += 1
            version = str(row["model_version"]).partition("+")[2]
            if version.startswith("adaptive-factors-"):
                known=self.db.one("SELECT created_at FROM model_versions WHERE version=?", (version,))
                if known is None or as_utc(str(known["created_at"])) > as_utc(row["report_generated_at"]):
                    provenance["model_timestamp_conflict"] += 1

        def finish(item):
            decided = item["wins"]+item["losses"]
            item["graded_count"] = decided
            item["win_percentage"] = round(100*item["wins"]/decided,2) if decided else None
            return item
        categories=[finish(by_category[c]) for c in sorted(by_category)]
        weekly=[]
        for w in sorted(by_week):
            item=by_week[w]
            item["categories"]=[finish(item["categories"][c]) for c in sorted(item["categories"])]
            weekly.append(finish(item))
        decided=counts["WIN"]+counts["LOSS"]
        return {"categories":categories, "weekly":weekly, "grades":counts,
                "chronology_audit":provenance, "recorded_count":len(rows),
                "total_wins":counts["WIN"],"total_losses":counts["LOSS"],
                "total_pushes":counts["PUSH"],"total_pending":counts["PENDING"],
                "overall_win_percentage":round(100*counts["WIN"]/decided,2) if decided else None}

    def pregame_scorecard(self, season=2026):
        """One final valid pre-kickoff forecast per matchup/market.

        The archive remains unchanged. A forecast reversal or changing
        spread/total line is a revision, not another independent wager.
        Independently labelled parlay sizes count once per week, rather
        than one entry for every cycle in which that suggestion changed.
        No recorded suggestion is treated as a placed real-money bet.
        """
        published=self.db.all(
            "SELECT * FROM published_predictions WHERE season=? "
            "ORDER BY report_generated_at,pick_id",
            (int(season),),
        )
        born={
            str(row["version"]):as_utc(str(row["created_at"]))
            for row in self.db.all("SELECT version,created_at FROM model_versions")
        }
        valid={}
        excluded={"after_kickoff":0,"model_not_available_at_publication":0}
        eligible=0
        for row in published:
            made=as_utc(str(row["report_generated_at"]))
            kickoff=as_utc(str(row["kickoff_at"]))
            version=str(row["model_version"]).partition("+")[2]
            if made>=kickoff:
                excluded["after_kickoff"]+=1
                continue
            if version.startswith("adaptive-factors-") and (
                version not in born or born[version]>made
            ):
                excluded["model_not_available_at_publication"]+=1
                continue
            category=str(row["category"])
            if category not in (
                "winner","h2h","spreads","totals",
                "parlay_2","parlay_3","parlay_4","parlay_5","parlay_6",
            ):
                continue
            eligible+=1
            # A model's final pregame direction for one matchup is
            # the independently scored item. Each parlay size is one
            # published research recommendation per week, not a real bet.
            if category.startswith("parlay_"):
                key=(int(row["season"]),int(row["week"]),category)
            else:
                key=(int(row["season"]),int(row["week"]),row["game_id"],category)
            valid[key]=row

        def fresh(category=None):
            return {"category":category,"wins":0,"losses":0,"pushes":0,
                    "pending":0,"total":0}

        buckets={}
        weeks={}
        for row in valid.values():
            entry=json.loads(row["selection_json"])
            legs=entry.get("legs") or [entry]
            grades=[score(self.db,part) for part in legs]
            grade=("LOSS" if "LOSS" in grades
                   else "PENDING" if None in grades
                   else "PUSH" if "PUSH" in grades else "WIN")
            category=str(row["category"])
            week=int(row["week"])
            def add(bucket):
                bucket[{"WIN":"wins","LOSS":"losses","PUSH":"pushes",
                        "PENDING":"pending"}[grade]]+=1
                bucket["total"]+=1
            add(buckets.setdefault(category,fresh(category)))
            w=weeks.setdefault(week,{"season":int(season),"week":week,
                "categories":{}})
            add(w["categories"].setdefault(category,fresh(category)))

        def finish(item):
            completed=item["wins"]+item["losses"]
            item["graded_count"]=completed
            item["win_percentage"]=round(100*item["wins"]/completed,2) if completed else None
            return item

        categories=[finish(buckets[name]) for name in sorted(buckets)]
        weekly=[]
        for week,w in sorted(weeks.items()):
            cats=w["categories"]
            winner=cats.get("winner",fresh("winner"))
            weekly.append(dict(finish(dict(winner)),
                               season=int(season),week=week,
                               categories=[finish(cats[c]) for c in sorted(cats)]))
        winner=finish(buckets.get("winner",fresh("winner")))
        return {
            "categories":categories,
            "weekly":weekly,
            "grades":{"WIN":winner["wins"],"LOSS":winner["losses"],"PUSH":winner["pushes"],"PENDING":winner["pending"]},
            "recorded_count":len(valid),
            "archived_forecast_revisions":eligible-len(valid),
            "excluded":excluded,
            "total_wins":winner["wins"],"total_losses":winner["losses"],
            "total_pushes":winner["pushes"],"total_pending":winner["pending"],
            "overall_win_percentage":winner["win_percentage"],
            "performance_scope":"final valid pregame pick per game; winner win rate separate from markets and parlays",
            "no_verified_placed_bets":True,
        }

    def run(self):
        new = self.ingest()
        counts = self.grade()
        return {"new": new, "grades": counts, "categories": self.summary()}
