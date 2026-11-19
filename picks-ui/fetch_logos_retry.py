#!/usr/bin/env python3
"""Second pass for logos the first pass could not fetch: try each brand's other official hosts.
Also replaces a logo that turned out to be a hosting provider's icon rather than the brand's."""
import json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_logos import site_icon, get, ext_for, OUT  # noqa: E402

ALT = {
    ("books", "betmgm"): ["sports.betmgm.com", "www.betmgm.com", "sports.nj.betmgm.com"],
    ("books", "caesars"): ["www.caesars.com", "sportsbook.caesars.com"],
    ("books", "betonline"): ["www.betonline.ag", "betonline.ag"],
    ("books", "espn_bet"): ["www.espnbet.com", "espnbet.com"],
    ("books", "kalshi"): ["www.kalshi.com", "kalshi.com"],
    ("books", "lowvig"): ["www.lowvig.ag", "lowvig.ag"],
    ("books", "pinnacle"): ["www.pinnacle.com", "www.pinnacle.ca"],
    ("books", "thescore_bet"): ["www.thescore.bet", "thescore.bet", "www.thescore.com"],
    ("sources", "espn"): ["www.espn.com", "espn.com"],
    ("sources", "nflverse"): ["nflreadr.nflverse.com", "nflverse.nflverse.com"],
}
DIRECT = {("sources", "nflverse"): ["https://nflreadr.nflverse.com/logo.png", "https://nflverse.nflverse.com/logo.png"]}

m = json.loads((OUT / "manifest.json").read_text())
for (group, key), hosts in ALT.items():
    ent = m[group].get(key) or {}
    wrong = key == "nflverse" and "github" in str(ent.get("source_url", ""))
    if ent.get("file") and not wrong:
        continue
    got = None
    for u in DIRECT.get((group, key), []):
        try:
            _, ct, data = get(u)
            e = ext_for(data, ct)
            if e and len(data) > 100:
                got = (u, data, e); break
        except Exception:
            pass
    if not got:
        for h in hosts:
            u, data, e = site_icon(h)
            if data and "github" not in str(u):
                got = (u, data, e); break
    if got:
        u, data, e = got
        fn = f"{re.sub('[^a-z0-9]+', '_', key)}_alt{e}"
        (OUT / group / fn).write_bytes(data)
        m[group][key] = {"file": f"/logos/{group}/{fn}", "source_url": u, "domain": hosts[0]}
    else:
        m[group][key] = {"file": None, "domain": hosts[0], "error": "no icon fetchable from the official site"}
    print(group, key, m[group][key].get("source_url") or "MISSING -> text badge", flush=True)
# keys sharing a brand (dk/draftkings, hard_rock) inherit
for a, b in (("draftkings", "dk"), ("draft_kings", "dk"), ("hard_rock", "hard_rock_bet")):
    if m["books"].get(b, {}).get("file"):
        m["books"][a] = m["books"][b]
(OUT / "manifest.json").write_text(json.dumps(m, indent=1))
