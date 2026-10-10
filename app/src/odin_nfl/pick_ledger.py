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
    # Existing archived v1 receipts are immutable: never rewrite their
    # entry hashes when improving new-generation grading evidence.
    modern=int(report.get("ledger_schema_version",1))>=2
    def with_push(entry,pick):
        if modern and pick.get("push_probability") is not None:
            entry["push_probability"]=float(pick["push_probability"])
        return entry
    for p in report.get("model_picks", []):
        yield with_push(dict(game_id=p["game_id"], category="winner", selection=p["selection"],
                   fair_probability=p.get("win_probability"), line=None, price_american=None),p)
    for p in report.get("straight_picks", []):
        if p.get("market_type") in ("h2h", "spreads", "totals"):
            yield with_push(dict(game_id=p["game_id"], category=p["market_type"], selection=p["selection"],
                       fair_probability=p.get("fair_probability"), line=p.get("line"),
                       price_american=p.get("price_american"), sportsbook=p.get("sportsbook")),p)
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
            yield with_push(dict(game_id=legs[0]["game_id"], category="parlay_"+str(n), selection="PARLAY",
                       legs=legs, fair_probability=p.get("odin_probability"), line=None, price_american=None),p)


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
            # Validate every registry-backed learned model, not just
            # adaptive-factor suffixes. A postdated model cannot have
            # generated an older purportedly immutable pregame prediction.
            version=model.split("+",1)[1] if "+" in model else model
            known=self.db.one(
                "SELECT created_at FROM model_versions WHERE version=?", (version,)
            )
            model_in_future=bool(
                (known is None and version.startswith('adaptive-factors-'))
                or (known is not None and as_utc(str(known["created_at"])) >
                    as_utc(row["report_generated_at"]))
            )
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
                 ORDER BY CASE WHEN g.grade IN ('WIN','LOSS','PUSH') THEN 0 ELSE 1 END,
                          p.report_generated_at DESC,p.pick_id DESC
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

    def run(self):
        new = self.ingest()
        counts = self.grade()
        return {"new": new, "grades": counts, "categories": self.summary()}

