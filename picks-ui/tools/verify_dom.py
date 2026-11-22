#!/usr/bin/env python3
"""End-to-end check: render the page in headless Chromium, then compare every number on
screen with the engines' own files and database, re-derived here independently of server.py."""
import json, os, re, sqlite3, statistics, subprocess, sys, urllib.request
from html.parser import HTMLParser
from pathlib import Path

BASE = os.environ.get("UI", "http://100.77.131.28:8920")
NFL = Path.home() / ".local/share/odin-lineforge-nfl"
NBA = Path.home() / ".local/share/odin-lineforge-nba/data"
SHOTS = Path.home() / "odinui_shots"; SHOTS.mkdir(exist_ok=True)
sys.path.insert(0, str(NFL / "app/src"))
from odin_nfl.bet_ledger import kelly_stake, load_bankroll_config  # noqa: E402

fails, checks = [], 0


def check(cond, msg):
    global checks
    checks += 1
    if not cond:
        fails.append(msg)


def dom(url):
    out = subprocess.run(["chromium", "--headless=new", "--disable-gpu", "--no-first-run", "--virtual-time-budget=15000",
                          "--window-size=1440,3000", "--dump-dom", url], capture_output=True, text=True, timeout=120)
    return out.stdout


class P(HTMLParser):
    VOID = {"img", "br", "meta", "link", "input", "hr", "source"}

    def __init__(self):
        super().__init__(); self.stack = []; self.items = []; self.imgs = []; self.badges = []; self.srcs = []; self.status_alarm = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        ctx = {}
        for e in self.stack:
            for k in ("data-game", "data-pick", "data-nba"):
                if k in e["a"]:
                    ctx[k] = e["a"][k]
        if tag == "img":
            self.imgs.append((a.get("src"), a.get("class"), ctx))
        if "tbadge" in (a.get("class") or "").split():
            self.badges.append(ctx)
        if tag == "footer" and a.get("id") == "status":
            self.status_alarm = "alarm" in (a.get("class") or "")
        el = {"tag": tag, "a": a, "text": [], "ctx": ctx}
        if tag not in self.VOID:
            self.stack.append(el)
        if "data-f" in a:
            self.items.append(el)
        if "src" in (a.get("class") or "").split() and tag == "span":
            self.srcs.append(el)

    def handle_endtag(self, tag):
        while self.stack:
            e = self.stack.pop()
            if e["tag"] == tag:
                break

    def handle_data(self, d):
        for e in self.stack:
            e["text"].append(d)


def txt(e):
    return re.sub(r"\s+", " ", "".join(e["text"])).strip()


am = lambda p: "—" if p is None else (f"+{p}" if p > 0 else f"{p}")
pct = lambda x: f"{x * 100:.1f}%"
spct = lambda x: f"{'+' if x >= 0 else '−'}{abs(x * 100):.1f}%"
sline = lambda l: f"+{l:g}" if l > 0 else ("PK" if l == 0 else f"{l:g}")


def cells_from_db(con, gid, snap, window_min=10):
    from datetime import datetime, timezone, timedelta
    s = datetime.fromisoformat(snap.replace("Z", "+00:00"))
    hi = s.isoformat().replace("+00:00", "Z"); lo = (s - timedelta(minutes=window_min)).isoformat().replace("+00:00", "Z")
    rows = con.execute("SELECT market_type, selection, sportsbook, price_american, line, observed_at FROM market_quotes WHERE game_id=? AND observed_at<=? AND observed_at>=?",
                       (gid, hi, lo)).fetchall()
    latest = {}
    for r in rows:
        k = (r[0], r[1], r[2])
        if k not in latest or r[5] > latest[k][5]:
            latest[k] = r
    by = {}
    for r in latest.values():
        by.setdefault((r[0], r[1]), []).append(r)
    out = {}
    for (mt, sel), rs in by.items():
        lines = [r[4] for r in rs if r[4] is not None]
        if lines:
            med = statistics.median(lines); cons = min(lines, key=lambda x: (abs(x - med), x)); at = [r for r in rs if r[4] == cons]
        else:
            cons, at = None, rs
        best = max(at, key=lambda r: r[3] if r[3] > 0 else -10000 / r[3])
        out.setdefault(mt, {})[sel] = {"line": cons, "price": best[3], "books": len({r[2] for r in rs})}
    return out


def verify_nfl():
    pub = json.loads((NFL / "data/data/reports/current-published.json").read_text())
    rep = json.loads((NFL / "data/data/reports" / Path(pub["report_json"]).name).read_text())
    html = dom(f"{BASE}/?open=all")
    (SHOTS / "dom_nfl.html").write_text(html)
    p = P(); p.feed(html)
    check('data-loaded="1"' in html, "NFL page did not finish loading")
    con = sqlite3.connect(f"file:{NFL}/data/data/odin_nfl.sqlite3?mode=ro", uri=True)
    games = {g["game_id"]: g for g in (rep.get("slate_games") or rep["games"])}
    mps = {m["game_id"]: m for m in (rep.get("slate_model_picks") or rep["model_picks"])}
    forecasts = {g["game_id"]: g for g in rep["games"]}
    picks = {x["decision_id"]: x for x in rep["straight_picks"]}
    seen_games, seen_picks = set(), set()
    cfg = load_bankroll_config()
    pl = con.execute("SELECT COALESCE(SUM(profit),0) FROM bet_ledger WHERE kind='PLACED' AND profit IS NOT NULL").fetchone()[0]
    bank = cfg["starting_bankroll"] + float(pl or 0)
    for it in p.items:
        f, v, t, ctx = it["a"]["data-f"], it["a"].get("data-v"), txt(it), it["ctx"]
        gid, did = ctx.get("data-game"), ctx.get("data-pick")
        if did:
            pk = picks.get(did); check(pk is not None, f"pick {did} on screen is not in the report")
            if not pk:
                continue
            seen_picks.add(did)
            if f == "price": check(int(v) == pk["price_american"] and t == am(pk["price_american"]), f"{did} price {t}")
            if f == "odin": check(abs(float(v) - pk["fair_probability"]) < 1e-12 and t == pct(pk["fair_probability"]), f"{did} odin {t}")
            if f == "mkt": check((v == "null" and t == "—") if pk["market_probability"] is None else (abs(float(v) - pk["market_probability"]) < 1e-12 and t == pct(pk["market_probability"])), f"{did} mkt {t}")
            if f == "edge": check((v == "null" and t == "—") if pk["edge"] is None else (abs(float(v) - pk["edge"]) < 1e-12 and t == spct(pk["edge"])), f"{did} edge {t}")
            if f == "ev": check((v == "null" and t == "—") if pk["ev"] is None else (abs(float(v) - pk["ev"]) < 1e-12 and t == spct(pk["ev"])), f"{did} ev {t}")
            if f == "stake":
                _, st = kelly_stake(pk["fair_probability"], pk.get("push_probability") or 0, pk["price_american"], bank, cfg)
                check(abs(float(v) - st) < 1e-9 and t == f"${st:.2f}", f"{did} stake {t} vs engine {st}")
            if f == "pick":
                exp = f"{pk['selection']} ML" if pk["market_type"] == "h2h" else f"{pk['selection']} {sline(pk['line']) if pk['market_type'] == "spreads" else f"{pk['line']:g}"}"
                check(t == exp, f"{did} pick text {t} vs {exp}")
            continue
        if not gid or gid not in games:
            continue
        seen_games.add(gid)
        g, mp = games[gid], mps[gid]
        if f in ("mspread", "mml", "mtotal"):
            cells = cells_from_db(con, gid, rep["odds_snapshot_at"])
            vv = it["ctx"]  # data-v lives on a child span; parse text instead
        if f == "mspread":
            c = cells.get("spreads", {}).get(g["home"])
            check((f"{sline(c['line'])} {am(c['price'])}" in t and f"{c['books']} books" in t) if c else "no line" in t, f"{gid} spread {t} vs {c}")
        if f == "mml":
            a = cells.get("h2h", {}).get(g["away"], {}).get("price")
            h = cells.get("h2h", {}).get(g["home"], {}).get("price")
            check(("no line" in t) if a is None and h is None else f"{g['away']} {am(a)} · {g['home']} {am(h)}" in t, f"{gid} ml {t} vs {a}/{h}")
        if f == "mtotal":
            c = cells.get("totals", {}).get("Over")
            check(t.replace(" ", "").startswith(f"Total{c['line']:g}o") if c else "no line" in t, f"{gid} total {t} vs {c}")
            if c:
                check(f"o {am(c['price'])}" in t, f"{gid} over price {t} vs {c}")
        if f == "fair":
            fs = mp["fair_spread"]; exp = f"{g['home']} {'+' if fs > 0 else ''}{fs:.1f} · o/u {mp['fair_total']:.1f}"
            check(t == exp, f"{gid} fair '{t}' vs '{exp}'")
        if f == "proj":
            fc = forecasts.get(gid, {})
            exp = f"{g['away']} {fc['expected_away_score']:.1f} – {fc['expected_home_score']:.1f} {g['home']}" if fc else f"{g['away']} — – — {g['home']}"
            check(t == exp, f"{gid} proj '{t}' vs '{exp}'")
        if f == "winp":
            hp = forecasts.get(gid, {}).get("home_win_probability"); exp = f"{g['away']} {pct(1 - hp)}{g['home']} {pct(hp)}" if hp is not None else "—"
            check(t.replace(" ", "") == exp.replace(" ", ""), f"{gid} winp '{t}' vs '{exp}'")
    check(seen_games == set(games), f"games missing on screen: {set(games) - seen_games}")
    check(seen_picks == set(picks), f"engine picks missing on screen: {set(picks) - seen_picks}")
    team_imgs = [i for i in p.imgs if (i[0] or "").startswith("/logos/nfl/")]
    check(not p.badges, f"{len(p.badges)} team logos fell back to text badges")
    for src in {i[0] for i in p.imgs if (i[0] or "").startswith("/logos/")}:
        try:
            with urllib.request.urlopen(BASE + src, timeout=10) as r:
                check(r.status == 200 and int(r.headers.get("Content-Length", "1")) > 0, f"logo {src} status {r.status}")
        except Exception as exc:
            check(False, f"logo {src} failed {exc}")
    print(f"NFL: {len(seen_games)} games, {len(seen_picks)} engine picks, {len(team_imgs)} team logo <img>, {len(p.srcs)} source chips, alarm={p.status_alarm}")
    return p


def verify_nba():
    files = sorted((NBA / "picks").glob("picks-*.json")); pk = json.loads(files[-1].read_text())
    html = dom(f"{BASE}/?open=all#nba")
    (SHOTS / "dom_nba.html").write_text(html)
    p = P(); p.feed(html)
    check('data-sport="nba"' in html, "NBA page did not load")
    games = {str(g["event_id"]): g for g in pk["games"]}
    seen = set()
    for it in p.items:
        f, t, gid = it["a"]["data-f"], txt(it), it["ctx"].get("data-game")
        if not gid or gid not in games:
            continue
        seen.add(gid)
        if not games[gid].get("report"):
            if f == "skip":
                check(games[gid].get("skip_reason", "").replace("_", " ") in t, f"nba {gid} skipped game shows engine skip reason: {t}")
            continue
        r = games[gid]["report"]
        if f == "mspread":
            check(f"{sline(r['spread']['line'])} {am(r['spread']['odds']['home'])}" in t, f"nba {gid} spread {t}")
        if f == "mml":
            check(f"{am(r['moneyline']['odds']['away'])} ·" in t and t.find(am(r['moneyline']['odds']['home'])) > 0, f"nba {gid} ml {t}")
        if f == "mtotal":
            check(f"{r['total']['line']:g}" in t and f"o {am(r['total']['odds']['over'])}" in t and f"u {am(r['total']['odds']['under'])}" in t, f"nba {gid} total {t}")
        if f == "proj":
            check(f"{r['projection']['away_score']:.1f} – {r['projection']['home_score']:.1f}" in t, f"nba {gid} proj {t}")
        if f == "winp":
            hw = r["moneyline"]["home_win_pct"]
            check(f"{100 - hw:.1f}%" in t and f"{hw:.1f}%" in t, f"nba {gid} winp {t}")
    check(seen == set(games), f"NBA games missing: {set(games) - seen}")
    leans = [it for it in p.items if it["ctx"].get("data-nba") and it["a"]["data-f"] == "ev"]
    exp_leans = [(str(g["event_id"]), m) for g in pk["games"] for m in ("spread", "total", "moneyline") if ((g.get("report") or {}).get(m) or {}).get("pick") not in (None, "PASS")]
    check(len(leans) == len(exp_leans), f"NBA leans on screen {len(leans)} vs engine {len(exp_leans)}")
    for it in leans:
        eid, m = it["ctx"]["data-nba"].split("|"); r = games[eid]["report"][m]
        ev = r["ev_pct"][r["pick"]]; check(txt(it) == f"{'+' if ev >= 0 else ''}{ev}%", f"nba lean ev {txt(it)} vs {ev}")
    check(not p.badges, f"{len(p.badges)} NBA team logos fell back to text badges")
    print(f"NBA: {len(seen)} games, {len(leans)} leans, alarm={p.status_alarm}")
    return p


if __name__ == "__main__":
    pn = verify_nfl(); pb = verify_nba()
    for name, pp in (("NFL", pn), ("NBA", pb)):
        for s in pp.srcs:
            print(name, "source chip:", txt(s)[:90], "| class:", s["a"].get("class"))
    print(f"checks: {checks}, failures: {len(fails)}")
    for f in fails[:80]:
        print("FAIL", f)
    sys.exit(1 if fails else 0)
