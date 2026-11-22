"""End-to-end check of the parlay slip and calculator: load the real page in headless Chromium with a slip link,
read every number off the rendered DOM, and recompute each one independently from the API payload using the
engine's own Python functions. Read-only. Usage: verify_bet.py <base> <shots_dir>"""
import html, json, math, re, shutil, subprocess, sys, urllib.parse, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path.home() / ".local/share/odin-lineforge-nfl/app/src"))
from odin_nfl.domain import american_to_decimal, american_to_probability, remove_vig
from odin_nfl.custom_parlay import fair_american
from odin_nfl.bet_ledger import kelly_stake, load_bankroll_config

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://100.77.131.28:8921"
SHOTS = Path(sys.argv[2] if len(sys.argv) > 2 else "/tmp/ui_shots")
SHOTS.mkdir(parents=True, exist_ok=True)
CHROME = next(c for c in ("chromium", "chromium-browser", "google-chrome") if shutil.which(c))
cfg = load_bankroll_config()
fails, checks = [], [0]


def get(path):
    return json.load(urllib.request.urlopen(BASE + path, timeout=90))


def dom(url, w=1440, h=1000):
    out = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--force-prefers-reduced-motion", f"--window-size={w},{h}",
                          "--virtual-time-budget=15000", "--run-all-compositor-stages-before-draw", "--dump-dom", url],
                         capture_output=True, text=True, timeout=120).stdout
    return out


def shot(url, name, w, h, scale=1):
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--force-prefers-reduced-motion", "--hide-scrollbars",
                    f"--window-size={w},{h}", f"--force-device-scale-factor={scale}", "--virtual-time-budget=15000",
                    f"--screenshot={SHOTS / name}", url], capture_output=True, text=True, timeout=120)
    return (SHOTS / name).exists()


def check(name, got, want):
    checks[0] += 1
    if got != want:
        fails.append(f"{name}: page={got!r} expected={want!r}")


def text(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def rows(h, cls="row"):
    return {text(k): text(v) for k, v in re.findall(rf'<div class="{cls}[^"]*"><span>(.*?)</span><b[^>]*>(.*?)</b></div>', h, re.S)}


am = lambda p: f"+{p}" if p > 0 else f"{p}"
pct = lambda x, d=1: f"{x * 100:.{d}f}%"
spct = lambda x, d=1: f"{'+' if x >= 0 else '−'}{abs(x * 100):.{d}f}%"
money = lambda x: f"${x:.2f}"
def dec_to_am(d):
    a = math.floor(((d - 1) * 100 if d >= 2 else -100 / (d - 1)) + 0.5)
    return 100 if a == -100 else a


nfl = get("/api/nfl")
legs = {l["key"]: l for g in nfl["games"] for l in g["legs"]}
nba = get("/api/nba")
nba_open = [l for g in nba["games"] for l in g["legs"] if not l["started"]]
legs.update({l["key"]: l for g in nba["games"] for l in g["legs"]})
bets = [b["leg_key"] for b in nfl["bets"]]
if len(bets) < 3:  # fewer than three cleared bets right now: fill with the engine's ACTIONABLE leans
    bets += [b["leg_key"] for b in nfl["leans"] if b["tier"] == "ACTIONABLE" and not legs[b["leg_key"]]["started"]]
assert len(bets) >= 2, "need at least two engine picks for the independent slip"
print("slip source:", "cleared bets" if len(nfl["bets"]) >= 3 else f"{len(nfl['bets'])} cleared bets + ACTIONABLE leans", file=sys.stderr)
stake = 10.0
br = nfl["bankroll"]["current"]


def slip_url(keys, extra=""):
    return f"{BASE}/?slip={urllib.parse.quote(','.join(keys))}&stake={stake}{extra}#nfl"


def verify_slip(keys, label):
    h = dom(slip_url(keys))
    body = h[h.index('id="slipBody"'):h.index('id="calc"')]
    L = [legs[k] for k in keys]
    games = {}
    for l in L:
        games.setdefault(l["game_id"], []).append(l)
    same = any(len(v) > 1 for v in games.values())
    dec = 1.0
    for l in L:
        dec *= american_to_decimal(l["price"])
    check(f"{label} legs rendered", len(re.findall(r'<li class="leg ', body)), len(L))
    for l in L:
        m = re.search(rf'data-key="{re.escape(html.escape(l["key"]))}".*?<span class="lg-px">(.*?)</span>.*?ODIN <b>(.*?)</b></span><span>Market <b>(.*?)</b></span><span>EV <b[^>]*>(.*?)</b>', body, re.S)
        check(f"{label} leg {l['key']} found", bool(m), True)
        if m:
            check(f"{label} leg price {l['key']}", text(m.group(1)), am(l["price"]))
            check(f"{label} leg odin {l['key']}", text(m.group(2)), pct(l["odin_p"]))
            check(f"{label} leg mkt {l['key']}", text(m.group(3)), pct(l["market_p"]))
            check(f"{label} leg ev {l['key']}", text(m.group(4)), spct(l["ev"]))
    big = re.search(r'<div class="big[^"]*"[^>]*>(.*?)</div>', body, re.S)
    check(f"{label} combined price", text(big.group(1)) if big else None, am(dec_to_am(dec)))
    check(f"{label} decimal", (re.search(r'decimal ([\d.]+)', body) or [None, None])[1], f"{dec:.3f}")
    check(f"{label} UNVALIDATED badge", "PARLAY · UNVALIDATED" in body and "Not an ODIN bet" in body, True)
    R = rows(body)
    nfl_ids = sorted(l["decision_id"] for l in L if l["sport"] == "nfl")
    jp = get("/api/nfl/parlay?ids=" + ",".join(nfl_ids)) if nfl_ids else None
    if not same:
        win = noloss = mk = 1.0
        for l in L:
            win *= l["odin_p"]; noloss *= l["odin_p"] + l["push"]; mk *= l["market_p"]
        push = max(0.0, noloss - win)
        ev = win * dec + push - 1
        check(f"{label} ODIN combined", R.get("ODIN combined probability"), pct(win, 2))
        check(f"{label} market combined", R.get("Market no-vig combined"), pct(mk, 2))
        check(f"{label} ODIN fair", R.get("ODIN fair price"), am(fair_american(win, push)))
        check(f"{label} EV", R.get("Expected value"), f"{spct(ev)} · {'+' if ev * stake >= 0 else '−'}{money(abs(ev * stake))}")
        pay = re.findall(r'<div><span>(Payout|Profit)</span><b>(.*?)</b></div>', body)
        check(f"{label} payout", dict(pay).get("Payout"), money(stake * dec))
        check(f"{label} profit", dict(pay).get("Profit"), money(stake * (dec - 1)))
        b = dec - 1; q = max(0.0, 1 - win - push); fk = (b * win - q) / b
        kst = round(max(0.0, br * min(cfg["max_bet_percent"], cfg["kelly_fraction"] * fk)), 2) if fk > 0 else 0.0
        kr = text(re.search(r'<div class="kelly-ref">(.*?)</div>', body, re.S).group(1))
        check(f"{label} kelly ref labelled", "UNVALIDATED" in kr and "Not a suggested stake" in kr, True)
        check(f"{label} kelly ref value", f"quarter → {money(kst)}" in kr, True)
        if all(l["sport"] == "nfl" for l in L):
            sim = jp["overall"]
            check(f"{label} engine sim row", R.get("Engine simulation joint (raw, uncalibrated)"), f"{pct(sim['joint_probability'], 2)} · fair {am(sim['fair_american'])}")
        else:
            check(f"{label} NBA single-book note", "per-book NBA prices aren't stored" in body, True)
            return body
        # single-book prices
        maps = [{b[0]: b[1] for b in l["books"]} for l in L]
        common = [k for k in maps[0] if all(k in m for m in maps)]
        sb = sorted(((k, 1.0 * __import__("math").prod(american_to_decimal(m[k]) for m in maps)) for k in common), key=lambda x: -x[1])[:4]
        shown = [text(x) for x in re.findall(r'<div class="sbk">.*?<b>(.*?)</b>', body, re.S)]
        check(f"{label} single-book prices", shown, [am(dec_to_am(d)) for _, d in sb])
    else:
        check(f"{label} correlated banner", "CORRELATED LEGS" in body, True)
        check(f"{label} product price struck", 'class="big strike"' in body, True)
        check(f"{label} no EV on product price", "Expected value" not in R and "<span>Payout</span>" not in body, True)
        win = noloss = 1.0
        for gid, ls in games.items():
            if len(ls) > 1:
                g = jp["games"][gid]; w, p = g["joint_probability"], g["push_probability"]
            else:
                w, p = ls[0]["odin_p"], ls[0]["push"]
            win *= w; noloss *= w + p
        push = max(0.0, noloss - win)
        check(f"{label} ODIN joint (engine simulation for same-game)", R.get("ODIN combined probability"), pct(win, 2))
        check(f"{label} ODIN fair (correlated)", R.get("ODIN fair price (what a same-game price must beat)"), am(dec_to_am((1 - push) / win)))
        check(f"{label} market n/a", R.get("Market no-vig combined"), "n/a (correlated)")
    return body


def verify_calc(key):
    l = legs[key]
    h = dom(slip_url([], f"&calc={urllib.parse.quote(key)}"))
    body = h[h.index('id="calcBody"'):]
    C = rows(body, "crow")
    d = american_to_decimal(l["price"]); od = american_to_decimal(l["opp"]["price"])
    p, q = l["odin_p"], l["push"]
    nv = remove_vig([american_to_probability(l["price"]), american_to_probability(l["opp"]["price"])])
    bet = next((b for b in nfl["bets"] if b["leg_key"] == key), None)
    st = bet["stake"] if bet else cfg["unit_size"]
    exp = {"American": am(dec_to_am(d)), "Decimal": f"{d:.4f}", "Implied probability": pct(american_to_probability(l["price"]), 2),
           ("Break-even win % (push refunds)" if q > 0 else "Break-even win %"): pct((1 - q) / d, 2),
           "No-vig fair probability": pct(nv[0], 2), "No-vig fair price": am(dec_to_am(1 / nv[0])), "Other side, no-vig": pct(nv[1], 2),
           "Book hold": pct(1 - 1 / (1 / d + 1 / od), 2), "ODIN probability": pct(p, 2),
           "ODIN fair price": am(fair_american(p, q)), "Edge vs no-vig": spct(p - nv[0], 2), "Engine EV (same price)": spct(l["ev"], 2),
           "Engine market probability · engine": None}
    from fractions import Fraction
    fr = Fraction(l["price"], 100) if l["price"] > 0 else Fraction(100, -l["price"])
    exp["Fractional"] = f"{fr.numerator}/{fr.denominator}"
    for k, v in exp.items():
        if v is None:
            continue
        check(f"calc {k}", C.get(k), v)
    check("calc engine market probability equals two-way no-vig", C.get("Engine market probability"), pct(l["market_p"], 2))
    check("calc engine market == computed no-vig (2dp)", pct(l["market_p"], 2), pct(nv[0], 2))
    pp, qq = p, q   # prefilled fields carry the engine's exact values until edited
    ev = pp * (d - 1) - (1 - pp - qq)
    hero = dict((text(a), text(b)) for a, b in re.findall(r'<div><span>(.*?)</span><b[^>]*>(.*?)</b>', body, re.S))
    check("calc EV on stake", hero.get(f"EV on {money(st)}"), f"{'+' if ev * st >= 0 else '−'}{money(abs(ev * st))}")
    fk, kst = kelly_stake(pp, qq, l["price"], br, cfg)
    check("calc quarter Kelly", hero.get("Quarter Kelly"), money(kst))
    if bet:
        check("calc quarter Kelly equals engine stake", money(kst), money(bet["stake"]))
        check("calc says it matches the engine", "matches the engine" in body, True)
    check("calc payout", hero.get("Payout"), money(st * d))
    return body


# 1) independent 3-leg NFL slip from the cleared bets (one per game)
by_game, ind = set(), []
for k in bets:
    if legs[k]["game_id"] not in by_game:
        by_game.add(legs[k]["game_id"]); ind.append(k)
ind = ind[:3]
verify_slip(ind, "independent")
# 2) correlated: first bet + the same game's consensus Over + a second game's bet
g0 = legs[ind[0]]["game_id"]
over = next(l["key"] for l in legs.values() if l["game_id"] == g0 and l["market"] == "totals" and l["consensus"] and l["selection"] == "Over")
corr = [ind[0], over, ind[1]]
verify_slip(corr, "correlated")
# 2b) mixed NFL + NBA slip when an NBA game is still pregame
mixed = None
if nba_open:
    mixed = [ind[0], ind[1], nba_open[0]["key"]]
    verify_slip(mixed, "mixed")
# 2c) the bet builder inside a game: every row's price / ODIN / market / EV against the payload
h = dom(f"{BASE}/?open={legs[ind[0]]['game_id']}#nfl")
chunks = h.split('<div class="lrow')[1:]
gl = [l for l in legs.values() if l["sport"] == "nfl" and l["game_id"] == legs[ind[0]]["game_id"]]
check("builder rows == engine legs for game", len(chunks), len(gl))
for ch in chunks:
    k = html.unescape(re.search(r'data-add="([^"]+)"', ch).group(1))
    l = legs[k]
    px = text(re.search(r'<span class="lpx"><b>(.*?)</b>', ch).group(1))
    nums = [text(x) for x in re.findall(r'<span class="lnum[^"]*"><i>\w+</i>(.*?)</span>', ch)]
    check(f"builder {k} price", px, am(l["price"]))
    check(f"builder {k} nums", nums, [pct(l["odin_p"]), pct(l["market_p"]), "—" if l["ev"] is None else spct(l["ev"])])
# 3) calculator on the top bet
verify_calc(ind[0])
verify_calc(ind[1])
# 3b) hedge prefilled from a real leg and its real other side
l0 = legs[ind[0]]
h = dom(slip_url([], f"&hedge={urllib.parse.quote(ind[0])}"))
body = h[h.index('id="calcBody"'):]
S, D1, D2 = float(cfg["unit_size"]), american_to_decimal(l0["price"]), american_to_decimal(l0["opp"]["price"])
eq = S * D1 / D2
hero = dict((text(a), text(b)) for a, b in re.findall(r'<div><span>(.*?)</span><b[^>]*>(.*?)</b>', body, re.S))
net = S * D1 - S - eq
check("hedge lock-in", hero.get("Lock in"), f"{'+' if net >= 0 else '−'}{money(abs(net))}")
check("hedge free-roll", hero.get("Free-roll"), money(S / (D2 - 1)))
HR = rows(body, "crow")
check("hedge equal stake", HR.get("Hedge stake"), money(eq))
check("hedge potential payout", HR.get("Potential payout"), money(S * D1))
# 4) blocked contradiction: both sides of one moneyline never both land on the slip
opp = next(l["key"] for l in legs.values() if l["game_id"] == g0 and l["market"] == legs[ind[0]]["market"] and l["selection"] != legs[ind[0]]["selection"] and l["consensus"])
h = dom(slip_url([ind[0], opp]))
body = h[h.index('id="slipBody"'):h.index('id="calc"')]
check("contradiction blocked (only 1 leg kept)", len(re.findall(r'<li class="leg ', body)), 1)
check("contradiction message", "opposite sides of the same market" in h, True)

ok_shots = {}
for name, url, w, hh, sc in (
    ("new_ui_slip_desktop.png", slip_url(ind), 1440, 1000, 1),
    ("new_ui_calc_desktop.png", slip_url(ind, f"&calc={urllib.parse.quote(ind[0])}"), 1440, 1000, 1),
    ("new_ui_correlated_desktop.png", slip_url(corr), 1440, 1000, 1),
    ("new_ui_builder_desktop_full.png", f"{BASE}/?open={g0}&scroll=0#nfl", 1440, 5200, 1),
    ("new_ui_hedge_desktop.png", slip_url(ind, f"&hedge={urllib.parse.quote(ind[0])}"), 1440, 1000, 1),
    ("new_ui_hedge_phone.png", slip_url(ind, f"&hedge={urllib.parse.quote(ind[0])}"), 390, 844, 2),
    ("new_ui_slip_phone.png", slip_url(ind), 390, 844, 2),
    ("new_ui_calc_phone.png", slip_url(ind, f"&calc={urllib.parse.quote(ind[0])}"), 390, 844, 2),
    ("new_ui_correlated_phone.png", slip_url(corr), 390, 844, 2),
    ("new_ui_builder_phone_full.png", f"{BASE}/?open={g0}&scroll=0#nfl", 390, 7000, 2),
    *((("new_ui_mixed_desktop.png", slip_url(mixed), 1440, 1000, 1),) if mixed else ()),
):
    ok_shots[name] = shot(url, name, w, hh, sc)
print(json.dumps({"checks": checks[0], "failures": len(fails), "fail_list": fails[:40], "independent": ind, "correlated": corr, "mixed": mixed,
                  "shots": ok_shots}, indent=1))
sys.exit(1 if fails else 0)
