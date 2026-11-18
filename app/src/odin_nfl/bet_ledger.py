"""ODIN bet ledger with fractional-Kelly staking and closing-line value (CLV).

Two kinds of entries, never mixed:

* RECOMMENDED -- written automatically from published ACTIONABLE picks. These are
  stake *recommendations* (paper), not bets. They are graded so ODIN can measure
  its own CLV and paper ROI, but they never count as money won or lost.
* PLACED -- written ONLY by an explicit operator command (``odin-nfl record-bet``)
  with the real sportsbook, price, line and stake. Only PLACED entries move the
  bankroll.

Staking: fractional Kelly f = kelly_fraction * (b*p - q) / b, where b = decimal-1,
p = ODIN fair win probability, q = loss probability (pushes excluded), capped at
max_bet_percent of the current bankroll. Parameters come from bankroll_config.json.

CLV: the last quote observed before kickoff at the same sportsbook for the same
market/selection is the close. clv_price = no-vig close probability minus the
no-vig probability at entry (positive = beat the close). For spreads/totals the
line move in the bettor's favour is recorded separately as clv_line (points).
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .domain import american_to_decimal, american_to_probability
from .temporal import as_utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS bet_ledger(
    entry_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('RECOMMENDED','PLACED')),
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    times_recommended INTEGER NOT NULL DEFAULT 1,
    season INTEGER,
    week INTEGER,
    game_id TEXT NOT NULL,
    kickoff_at TEXT,
    market_type TEXT NOT NULL,
    selection TEXT NOT NULL,
    line REAL,
    sportsbook TEXT,
    price_american INTEGER NOT NULL,
    fair_probability REAL,
    push_probability REAL,
    market_probability REAL,
    edge REAL,
    ev REAL,
    tier TEXT,
    full_kelly REAL,
    kelly_fraction REAL,
    stake REAL NOT NULL,
    bankroll_at_entry REAL,
    unit_size REAL,
    decision_id TEXT,
    report_generated_at TEXT,
    close_price_american INTEGER,
    close_line REAL,
    close_observed_at TEXT,
    close_market_probability REAL,
    clv_price REAL,
    clv_line REAL,
    result TEXT,
    profit REAL,
    settled_at TEXT,
    notes TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS bet_ledger_one_recommendation
    ON bet_ledger(season, week, game_id, market_type, selection) WHERE kind='RECOMMENDED';
"""

DEFAULT_CONFIG_PATHS = (
    Path.home() / ".config" / "odin-lineforge-nfl" / "bankroll_config.json",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def ensure_schema(db) -> None:
    con = db.connect()
    try:
        con.executescript(SCHEMA)
    finally:
        con.close()


def load_bankroll_config(path: str | os.PathLike | None = None) -> dict[str, float]:
    candidates = [Path(path)] if path else []
    env = os.environ.get("ODIN_BANKROLL_CONFIG")
    if env:
        candidates.append(Path(env))
    candidates.extend(DEFAULT_CONFIG_PATHS)
    for candidate in candidates:
        if candidate.is_file():
            raw = json.loads(candidate.read_text(encoding="utf-8"))
            cfg = {
                "starting_bankroll": float(raw["starting_bankroll"]),
                "unit_size": float(raw["unit_size"]),
                "kelly_fraction": float(raw["kelly_fraction"]),
                "max_bet_percent": float(raw["max_bet_percent"]),
                "source": str(candidate),
            }
            if not (0 < cfg["kelly_fraction"] <= 1 and 0 < cfg["max_bet_percent"] <= 1 and cfg["starting_bankroll"] > 0):
                raise ValueError(f"invalid bankroll config {candidate}")
            return cfg
    raise FileNotFoundError("bankroll_config.json not found (set ODIN_BANKROLL_CONFIG)")


def kelly_stake(fair: float, push: float, price_american: int, bankroll: float, cfg: Mapping[str, float]) -> tuple[float, float]:
    """Return (full_kelly_fraction, recommended_stake) with the fractional cap."""
    b = american_to_decimal(int(price_american)) - 1.0
    p = max(0.0, float(fair))
    q = max(0.0, 1.0 - p - max(0.0, float(push or 0.0)))
    if b <= 0:
        return 0.0, 0.0
    full = (b * p - q) / b
    if full <= 0:
        return full, 0.0
    fraction = min(cfg["max_bet_percent"], cfg["kelly_fraction"] * full)
    return full, round(max(0.0, bankroll * fraction), 2)


def current_bankroll(db, cfg: Mapping[str, float]) -> float:
    row = db.one("SELECT COALESCE(SUM(profit),0) AS pl FROM bet_ledger WHERE kind='PLACED' AND profit IS NOT NULL")
    return round(cfg["starting_bankroll"] + float(row["pl"] if row else 0.0), 2)


def _kickoff(db, game_id: str) -> str | None:
    row = db.one("SELECT commence_time FROM games WHERE game_id=?", (game_id,))
    return str(row["commence_time"]) if row else None


def record_recommendations(db, report_data: Mapping[str, Any], *, season: int, week: int,
                           cfg: Mapping[str, float] | None = None) -> dict[str, int]:
    """Write one RECOMMENDED entry per ACTIONABLE straight pick (first sighting kept)."""
    ensure_schema(db)
    cfg = dict(cfg or load_bankroll_config())
    bankroll = current_bankroll(db, cfg)
    now = utc_now()
    generated = str(report_data.get("generated_at") or now)
    created = refreshed = skipped = 0
    for pick in report_data.get("straight_picks") or []:
        if pick.get("tier") != "ACTIONABLE":
            continue
        game_id = str(pick["game_id"])
        kickoff = _kickoff(db, game_id)
        if kickoff and as_utc(kickoff, kickoff=True) <= datetime.now(timezone.utc):
            skipped += 1
            continue
        full, stake = kelly_stake(float(pick["fair_probability"]), float(pick.get("push_probability") or 0.0),
                                  int(pick["price_american"]), bankroll, cfg)
        if stake <= 0:
            skipped += 1
            continue
        with db.transaction() as con:
            existing = con.execute(
                "SELECT entry_id FROM bet_ledger WHERE kind='RECOMMENDED' AND season=? AND week=? AND game_id=? AND market_type=? AND selection=?",
                (season, week, game_id, str(pick["market_type"]), str(pick["selection"])),
            ).fetchone()
            if existing:
                con.execute("UPDATE bet_ledger SET last_seen_at=?, times_recommended=times_recommended+1 WHERE entry_id=?",
                            (now, existing["entry_id"]))
                refreshed += 1
                continue
            con.execute(
                """INSERT INTO bet_ledger(entry_id,kind,created_at,last_seen_at,season,week,game_id,kickoff_at,market_type,selection,line,
                   sportsbook,price_american,fair_probability,push_probability,market_probability,edge,ev,tier,full_kelly,kelly_fraction,
                   stake,bankroll_at_entry,unit_size,decision_id,report_generated_at,notes)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (str(uuid.uuid4()), "RECOMMENDED", now, now, season, week, game_id, kickoff, str(pick["market_type"]),
                 str(pick["selection"]), pick.get("line"), pick.get("sportsbook"), int(pick["price_american"]),
                 float(pick["fair_probability"]), float(pick.get("push_probability") or 0.0), pick.get("market_probability"),
                 pick.get("edge"), pick.get("ev"), pick.get("tier"), full, cfg["kelly_fraction"], stake, bankroll,
                 cfg["unit_size"], pick.get("decision_id"), generated,
                 "paper recommendation; not a placed bet"),
            )
            created += 1
    return {"created": created, "refreshed": refreshed, "skipped": skipped}


def record_placed_bet(db, *, game_id: str, market_type: str, selection: str, price_american: int, stake: float,
                      sportsbook: str, line: float | None = None, notes: str = "",
                      cfg: Mapping[str, float] | None = None) -> str:
    """Operator-entered real bet. Never called automatically."""
    ensure_schema(db)
    if stake <= 0:
        raise ValueError("stake must be positive")
    cfg = dict(cfg or load_bankroll_config())
    game = db.one("SELECT season,week,commence_time FROM games WHERE game_id=?", (game_id,))
    if game is None:
        raise ValueError(f"unknown game_id {game_id}")
    rec = db.one(
        "SELECT * FROM bet_ledger WHERE kind='RECOMMENDED' AND game_id=? AND market_type=? AND selection=? ORDER BY created_at DESC LIMIT 1",
        (game_id, market_type, selection),
    )
    entry_id = str(uuid.uuid4())
    with db.transaction() as con:
        con.execute(
            """INSERT INTO bet_ledger(entry_id,kind,created_at,season,week,game_id,kickoff_at,market_type,selection,line,sportsbook,
               price_american,fair_probability,push_probability,stake,bankroll_at_entry,unit_size,kelly_fraction,decision_id,notes)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (entry_id, "PLACED", utc_now(), int(game["season"]), int(game["week"]), game_id, str(game["commence_time"]),
             market_type, selection, line, sportsbook, int(price_american),
             rec["fair_probability"] if rec else None, rec["push_probability"] if rec else None,
             round(float(stake), 2), current_bankroll(db, cfg), cfg["unit_size"], cfg["kelly_fraction"],
             rec["decision_id"] if rec else None, notes or "operator-entered real bet"),
        )
    return entry_id


def _opposite(db, game_id: str, market_type: str, selection: str) -> str | None:
    if market_type == "totals":
        return "Under" if selection.lower() == "over" else "Over"
    game = db.one("SELECT home_team,away_team FROM games WHERE game_id=?", (game_id,))
    if not game:
        return None
    return str(game["away_team"]) if selection == str(game["home_team"]) else str(game["home_team"])


def _no_vig(price: int, other: int | None) -> float:
    p = american_to_probability(int(price))
    if other is None:
        return p
    o = american_to_probability(int(other))
    return p / (p + o) if p + o > 0 else p


def update_closing_lines(db) -> int:
    """Attach the last pregame quote at the same book as the close; compute CLV."""
    ensure_schema(db)
    pending = db.all("SELECT * FROM bet_ledger WHERE close_observed_at IS NULL AND kickoff_at IS NOT NULL")
    now = datetime.now(timezone.utc)
    updated = 0
    for entry in pending:
        kickoff = as_utc(str(entry["kickoff_at"]), kickoff=True)
        if kickoff > now:
            continue
        rows = db.all(
            "SELECT price_american,line,observed_at FROM market_quotes WHERE game_id=? AND market_type=? AND selection=? AND sportsbook=? ORDER BY observed_at DESC",
            (entry["game_id"], entry["market_type"], entry["selection"], entry["sportsbook"]),
        )
        close = next((r for r in rows if as_utc(str(r["observed_at"])) < kickoff), None)
        if close is None:
            continue
        opposite = _opposite(db, str(entry["game_id"]), str(entry["market_type"]), str(entry["selection"]))
        other_close = db.one(
            "SELECT price_american FROM market_quotes WHERE game_id=? AND market_type=? AND selection=? AND sportsbook=? AND observed_at=? LIMIT 1",
            (entry["game_id"], entry["market_type"], opposite, entry["sportsbook"], close["observed_at"]),
        ) if opposite else None
        close_p = _no_vig(int(close["price_american"]), int(other_close["price_american"]) if other_close else None)
        entry_p = entry["market_probability"]
        if entry_p is None:
            entry_p = american_to_probability(int(entry["price_american"]))
        same_line = (entry["line"] is None and close["line"] is None) or (
            entry["line"] is not None and close["line"] is not None and abs(float(entry["line"]) - float(close["line"])) < 1e-9)
        clv_price = (close_p - float(entry_p)) if same_line else None
        clv_line = None
        if entry["line"] is not None and close["line"] is not None:
            bet_line, close_line = float(entry["line"]), float(close["line"])
            if entry["market_type"] == "spreads":
                clv_line = bet_line - close_line
            elif entry["market_type"] == "totals":
                clv_line = (close_line - bet_line) if str(entry["selection"]).lower() == "over" else (bet_line - close_line)
        with db.transaction() as con:
            con.execute(
                "UPDATE bet_ledger SET close_price_american=?,close_line=?,close_observed_at=?,close_market_probability=?,clv_price=?,clv_line=? WHERE entry_id=?",
                (int(close["price_american"]), close["line"], str(close["observed_at"]), close_p, clv_price, clv_line, entry["entry_id"]),
            )
        updated += 1
    return updated


def _grade(entry, home: int, away: int, home_team: str) -> str:
    market, selection, line = str(entry["market_type"]), str(entry["selection"]), entry["line"]
    if market == "h2h":
        if home == away:
            return "PUSH"
        return "WIN" if (home > away) == (selection == home_team) else "LOSS"
    if market == "spreads":
        margin = (home - away) if selection == home_team else (away - home)
        value = margin + float(line)
    elif market == "totals":
        value = (home + away - float(line)) * (1 if selection.lower() == "over" else -1)
    else:
        return "UNGRADABLE"
    return "PUSH" if abs(value) < 1e-9 else "WIN" if value > 0 else "LOSS"


def settle_entries(db) -> int:
    ensure_schema(db)
    done = 0
    for entry in db.all("SELECT * FROM bet_ledger WHERE result IS NULL"):
        s = db.one("SELECT actual_home,actual_away,settled_at FROM settlements WHERE game_id=? ORDER BY revision DESC LIMIT 1",
                   (entry["game_id"],))
        game = db.one("SELECT home_team FROM games WHERE game_id=?", (entry["game_id"],))
        if not s or not game:
            continue
        result = _grade(entry, int(s["actual_home"]), int(s["actual_away"]), str(game["home_team"]))
        stake = float(entry["stake"])
        profit = stake * (american_to_decimal(int(entry["price_american"])) - 1.0) if result == "WIN" else -stake if result == "LOSS" else 0.0
        with db.transaction() as con:
            con.execute("UPDATE bet_ledger SET result=?,profit=?,settled_at=? WHERE entry_id=?",
                        (result, round(profit, 2), str(s["settled_at"]), entry["entry_id"]))
        done += 1
    return done


def summary(db, cfg: Mapping[str, float] | None = None) -> dict[str, Any]:
    ensure_schema(db)
    cfg = dict(cfg or load_bankroll_config())
    out: dict[str, Any] = {"generated_at": utc_now(), "bankroll_config": {k: v for k, v in cfg.items()},
                           "current_bankroll": current_bankroll(db, cfg)}
    for kind in ("PLACED", "RECOMMENDED"):
        rows = db.all("SELECT * FROM bet_ledger WHERE kind=? ORDER BY created_at", (kind,))
        graded = [r for r in rows if r["result"] in ("WIN", "LOSS", "PUSH")]
        staked = sum(float(r["stake"]) for r in graded)
        profit = sum(float(r["profit"] or 0.0) for r in graded)
        clv = [float(r["clv_price"]) for r in rows if r["clv_price"] is not None]
        clv_line = [float(r["clv_line"]) for r in rows if r["clv_line"] is not None]
        out[kind.lower()] = {
            "entries": len(rows), "graded": len(graded),
            "wins": sum(r["result"] == "WIN" for r in graded), "losses": sum(r["result"] == "LOSS" for r in graded),
            "pushes": sum(r["result"] == "PUSH" for r in graded),
            "staked": round(staked, 2), "profit": round(profit, 2),
            "roi": round(profit / staked, 4) if staked else None,
            "clv_samples": len(clv), "mean_clv_price": round(sum(clv) / len(clv), 5) if clv else None,
            "beat_close_rate": round(sum(v > 0 for v in clv) / len(clv), 4) if clv else None,
            "mean_clv_line_points": round(sum(clv_line) / len(clv_line), 3) if clv_line else None,
            "open": [dict(r) for r in rows if r["result"] is None][-50:],
        }
    out["recommended"]["note"] = "paper recommendations only; not placed bets and not counted in bankroll"
    return out


def run_learning_step(db, reports_dir: Path) -> dict[str, Any]:
    closed = update_closing_lines(db)
    settled = settle_entries(db)
    data = summary(db)
    data.update({"closing_lines_attached": closed, "entries_settled": settled})
    reports_dir.mkdir(parents=True, exist_ok=True)
    target = reports_dir / "bet-ledger.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, target)
    return data
