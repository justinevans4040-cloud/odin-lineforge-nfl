"""Cross-check the UI math (static/odinmath.js, run under node) against the engine's own Python
functions and against the live API payload. Read-only. Usage: python3 engine_crosscheck.py [api_base]"""
import json, random, subprocess, sys, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path.home() / ".local/share/odin-lineforge-nfl/app/src"))
from odin_nfl.bet_ledger import kelly_stake, load_bankroll_config
from odin_nfl.custom_parlay import fair_american
from odin_nfl.domain import american_to_decimal, american_to_probability, remove_vig

HERE = Path(__file__).resolve().parent
JS = HERE.parent / "static" / "odinmath.js"
API = sys.argv[1] if len(sys.argv) > 1 else "http://100.77.131.28:8920"
cfg = load_bankroll_config()
fails, checks = [], 0


def node(calls):
    src = f"const M=require({json.dumps(str(JS))});let s='';process.stdin.on('data',d=>s+=d).on('end',()=>{{const c=JSON.parse(s);" \
          "process.stdout.write(JSON.stringify(c.map(([f,a])=>{try{return M[f](...a)}catch(e){return {err:e.message}}})))})"
    return json.loads(subprocess.run(["node", "-e", src], input=json.dumps(calls), capture_output=True, text=True, check=True).stdout)


def check(name, got, want, tol=0.0):
    global checks
    checks += 1
    ok = (got == want) if tol == 0 else (got is not None and want is not None and abs(got - want) <= tol)
    if not ok:
        fails.append(f"{name}: ui={got} engine={want}")


rnd = random.Random(20261118)
prices = sorted({rnd.choice([-1, 1]) * rnd.randint(100, 2000) for _ in range(400)} | {-110, 100, -100, 150, -200, 344, -435})
r = node([["americanToDecimal", [p]] for p in prices])
for p, v in zip(prices, r):
    check(f"decimal {p}", v, american_to_decimal(p), 1e-12)
r = node([["impliedProbability", [american_to_decimal(p)]] for p in prices])
for p, v in zip(prices, r):
    check(f"implied {p}", v, american_to_probability(p), 1e-12)
pairs = [(rnd.choice(prices), rnd.choice(prices)) for _ in range(300)]
r = node([["noVig", [american_to_decimal(a), american_to_decimal(b)]] for a, b in pairs])
for (a, b), v in zip(pairs, r):
    want = remove_vig([american_to_probability(a), american_to_probability(b)])
    check(f"novig {a}/{b}", v["a"], want[0], 1e-12)
probs = [(rnd.uniform(0.02, 0.97), rnd.choice([0.0, 0.0, rnd.uniform(0, 0.03)])) for _ in range(500)]
probs = [(p, q) for p, q in probs if (1 - q) / p > 1.0005]
r = node([["fairAmerican", [p, q]] for p, q in probs])
for (p, q), v in zip(probs, r):
    check(f"fair {p:.4f}/{q:.4f}", v, 100 if fair_american(p, q) == -100 else fair_american(p, q))
grid = [(rnd.uniform(0.05, 0.9), rnd.choice([0.0, rnd.uniform(0, 0.04)]), rnd.choice(prices), rnd.choice([1000.0, 1000.0, 250.0, 2500.0, 1234.56])) for _ in range(1500)]
r = node([["kelly", [p, q, american_to_decimal(a), b, {"kelly_fraction": cfg["kelly_fraction"], "max_bet_percent": cfg["max_bet_percent"]}]] for p, q, a, b in grid])
for (p, q, a, b), v in zip(grid, r):
    full, stake = kelly_stake(p, q, a, b, cfg)
    check(f"kelly stake p={p:.4f} q={q:.4f} {a} br={b}", v["stake"], stake)
    check(f"kelly full p={p:.4f} {a}", v["full"], full, 1e-12)

# Live payload checks: every engine number the UI derives must agree with the engine's own figure.
nfl = json.load(urllib.request.urlopen(f"{API}/api/nfl", timeout=60))
legs = [l for g in nfl["games"] for l in g["legs"]]
calls = []
for l in legs:
    d = american_to_decimal(l["price"])
    calls.append(["evPerDollar", [l["odin_p"], d, l["push"]]])
    calls.append(["fairAmerican", [l["odin_p"], l["push"]]])
r = node(calls)
for i, l in enumerate(legs):
    check(f"leg ev {l['key']}", r[2 * i], l["ev"], 1e-9)
    if l["fair_american"] is not None:
        check(f"leg fair {l['key']}", r[2 * i + 1], 100 if l["fair_american"] == -100 else l["fair_american"])
picks = nfl["bets"] + nfl["leans"]
br = nfl["bankroll"]["current"]
r = node([["kelly", [p["odin_probability"], p["push_probability"] or 0, american_to_decimal(p["price_american"]), br, cfg]] for p in picks])
for p, v in zip(picks, r):
    check(f"pick stake {p['leg_key']}", v["stake"], p["stake"])
r = node([["fairAmerican", [p["odin_probability"], p["push_probability"] or 0]] for p in picks])
for p, v in zip(picks, r):
    check(f"pick fair {p['leg_key']}", v, 100 if p["odin_fair_american"] == -100 else p["odin_fair_american"])
keys = {l["key"] for l in legs}
for p in picks:
    check(f"pick has leg {p['leg_key']}", p["leg_key"] in keys, True)
# market no-vig: engine market_probability vs the same book's two-way prices
nv_ok = nv_n = 0
for l in legs:
    if l["opp"] and l["market_p"] is not None:
        nv_n += 1
        want = remove_vig([american_to_probability(l["price"]), american_to_probability(l["opp"]["price"])])[0]
        nv_ok += abs(want - l["market_p"]) < 1e-9
nba = json.load(urllib.request.urlopen(f"{API}/api/nba", timeout=60))
nlegs = [l for g in nba["games"] for l in g["legs"]]
r = node([["evPerDollar", [l["odin_p"], american_to_decimal(l["price"]), l["push"]]] for l in nlegs])
for l, v in zip(nlegs, r):
    if l["ev"] is not None:
        # the engine publishes NBA probabilities and ev_pct at 2 dp: allow the rounding of p (0.005 pts x decimal) plus 0.005
        check(f"nba ev {l['key']}", round(v * 100, 2), round(l["ev"] * 100, 2), 0.0051 + 0.005 * american_to_decimal(l["price"]) + 0.0001)
    check(f"nba book price {l['key']}", l["book_price_matches"], True)
print(json.dumps({"checks": checks, "failures": len(fails), "first_failures": fails[:15], "nfl_legs": len(legs), "nba_legs": len(nlegs),
                  "nfl_picks": len(picks), "market_p_equals_same_book_two_way_no_vig": f"{nv_ok}/{nv_n}"}, indent=1))
sys.exit(1 if fails else 0)
