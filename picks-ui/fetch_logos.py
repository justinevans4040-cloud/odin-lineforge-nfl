#!/usr/bin/env python3
"""Cache real logos locally: team logos from ESPN's public CDN, sportsbook and data-source
logos from each brand's own website (its declared apple-touch-icon / icon). Anything that
cannot be fetched is recorded as missing so the page shows a plain text badge instead."""
import json, re, sys, urllib.request, urllib.parse
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from server import BOOKS  # noqa: E402

OUT = Path(__file__).resolve().parent / "logos"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
NFL = "ARI ATL BAL BUF CAR CHI CIN CLE DAL DEN DET GB HOU IND JAX KC LAC LAR LV MIA MIN NE NO NYG NYJ PHI PIT SEA SF TB TEN WSH".split()
NBA = "atl bos bkn cha chi cle dal den det gs hou ind lac lal mem mia mil min no ny okc orl phi phx por sac sa tor utah wsh".split()
SOURCES = {"action_network": "actionnetwork.com", "odds_gap": "theoddsgap.com", "espn": "espn.com", "nfl_com": "nfl.com", "nws": "weather.gov",
           "google_news": "news.google.com", "nflverse": "nflverse.com", "gdelt": "gdeltproject.org"}
IMG = re.compile(rb"^(\x89PNG|\xff\xd8\xff|GIF8|RIFF....WEBP|\x00\x00\x01\x00|<svg|<\?xml)", re.S)


def get(url, limit=3_000_000):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.geturl(), r.headers.get("Content-Type", ""), r.read(limit)


def ext_for(data, ctype):
    if data.startswith(b"\x89PNG"): return ".png"
    if data.startswith(b"\xff\xd8"): return ".jpg"
    if data.startswith(b"GIF8"): return ".gif"
    if data[:4] == b"RIFF": return ".webp"
    if data.startswith(b"\x00\x00\x01\x00"): return ".ico"
    if b"<svg" in data[:500]: return ".svg"
    return None


def site_icon(domain):
    cands = []
    try:
        final, ctype, html = get(f"https://{domain}/", 800_000)
        for m in re.finditer(rb"<link[^>]+>", html, re.I):
            tag = m.group(0).decode("utf-8", "ignore")
            rel = re.search(r'rel=["\']([^"\']+)', tag, re.I)
            href = re.search(r'href=["\']([^"\']+)', tag, re.I)
            if not rel or not href or "icon" not in rel.group(1).lower():
                continue
            size = re.search(r'sizes=["\'](\d+)x', tag)
            score = (2 if "apple-touch" in rel.group(1).lower() else 1, int(size.group(1)) if size else 0)
            cands.append((score, urllib.parse.urljoin(final, href.group(1))))
    except Exception:
        final = f"https://{domain}/"
    cands.sort(reverse=True)
    urls = [u for _, u in cands] + [urllib.parse.urljoin(final, "/apple-touch-icon.png"), urllib.parse.urljoin(final, "/favicon.ico")]
    for u in urls:
        try:
            _, ctype, data = get(u)
            e = ext_for(data, ctype)
            if e and len(data) > 100:
                return u, data, e
        except Exception:
            continue
    return None, None, None


def main():
    manifest = {"teams": {"nfl": {}, "nba": {}}, "books": {}, "sources": {}}
    for lg, teams in (("nfl", NFL), ("nba", NBA)):
        (OUT / lg).mkdir(parents=True, exist_ok=True)
        for t in teams:
            url = f"https://a.espncdn.com/i/teamlogos/{lg}/500/{t.lower()}.png"
            try:
                _, _, data = get(url)
                assert data.startswith(b"\x89PNG")
                (OUT / lg / f"{t.lower()}.png").write_bytes(data)
                manifest["teams"][lg][t.lower()] = {"file": f"/logos/{lg}/{t.lower()}.png", "source_url": url}
            except Exception as exc:
                manifest["teams"][lg][t.lower()] = {"file": None, "source_url": url, "error": str(exc)}
    for group, items in (("books", {k: d for k, (_, d) in BOOKS.items()}), ("sources", SOURCES)):
        (OUT / group).mkdir(parents=True, exist_ok=True)
        done = {}
        for key, domain in items.items():
            if domain in done:
                manifest[group][key] = done[domain]
                continue
            u, data, e = site_icon(domain)
            if data:
                fn = f"{re.sub('[^a-z0-9]+', '_', domain)}{e}"
                (OUT / group / fn).write_bytes(data)
                ent = {"file": f"/logos/{group}/{fn}", "source_url": u, "domain": domain}
            else:
                ent = {"file": None, "domain": domain, "error": "no icon fetchable from the official site"}
            manifest[group][key] = done[domain] = ent
            print(group, key, ent.get("source_url") or ent.get("error"), flush=True)
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=1))


if __name__ == "__main__":
    main()
