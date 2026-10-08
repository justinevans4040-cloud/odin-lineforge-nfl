#!/usr/bin/env python3
"""Render phone-friendly picks.html from latest weekly report JSON."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from odin_nfl.display import pretty_sportsbook
from odin_nfl.custom_parlay import fair_american

DISPLAY_DIR = Path.home() / ".local/share/odin-vizio-display"
TZ = ZoneInfo("America/Los_Angeles")

# Strip state tags only when attached to a book brand — never touch team abbrevs (LA, etc.).
_BOOK_STATE_RE = re.compile(
    r"\b(BetMGM|DraftKings|DK|FanDuel|BetRivers|Caesars|bet365|Bet365|Hard Rock|ESPN Bet)"
    r"\s+(NJ|NY|NV|PA|WV|OH|AZ|CO|IL|IN|IA|KS|KY|LA|MD|MA|MI|MS|MO|NH|NM|NC|OR|RI|TN|VA|VT|WY|DC)\b",
    re.IGNORECASE,
)

def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def _atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(f"{destination.name}.tmp")
    shutil.copy2(source, temp)
    temp.replace(destination)


def _public_label(text: str) -> str:
    """Forward-facing pick text — brand books only, no state codes on books."""
    s = (text or "").strip()
    if not s:
        return s
    return _BOOK_STATE_RE.sub(r"\1", s)



def _find_report(root: Path, season: int, season_type: str, week: int | None) -> tuple[Path, Path]:
    if season_type.upper() != "REG":
        raise ValueError(f"REGULAR_SEASON_ONLY (requested={season_type})")
    reports = root / "data" / "reports"
    pointer = reports / "current-published.json"
    if not pointer.is_file():
        raise FileNotFoundError(f"no guarded publication pointer under {reports}")
    payload = json.loads(pointer.read_text(encoding="utf-8"))
    if (
        int(payload.get("season") or -1) != int(season)
        or str(payload.get("season_type") or "").upper() != "REG"
    ):
        raise ValueError("guarded publication pointer does not match the requested regular season")
    txt = Path(str(payload.get("report_txt") or ""))
    js = Path(str(payload.get("report_json") or ""))
    if not txt.is_file() or not js.is_file():
        raise FileNotFoundError("guarded publication pointer targets are missing")
    if txt.resolve().parent!=reports.resolve() or js.resolve().parent!=reports.resolve():
        raise ValueError("guarded report paths must be inside canonical report directory")
    if week is not None and int(payload.get("week") or -1)!=week:
        raise ValueError("requested week does not match current ODIN publication")
    return txt, js


def _format_straight_label(
    *,
    away: str,
    home: str,
    selection: str,
    market_type: str,
    price_american: int,
    line: float | None,
    sportsbook: str,
) -> str:
    matchup = f"{away} @ {home}"
    line_s = ""
    if line is not None:
        line_s = f" {line:+g}" if market_type == "spreads" else f" {line:g}"
    core = f"{matchup} {selection}{line_s} {price_american:+d}"
    book = pretty_sportsbook(sportsbook)
    label = f"{core} @ {book}" if book else core
    return _public_label(label)


def _straights_from_db(root: Path, meta: dict, limit: int = 6) -> list[str]:
    ids = meta.get("straight_decision_ids") or []
    if not ids:
        return []
    db = root / "data" / "odin_nfl.sqlite3"
    if not db.is_file():
        return []
    use_ids = ids[:limit]
    placeholders = ",".join("?" for _ in use_ids)
    query = f"""
        SELECT g.away_team, g.home_team, q.selection, q.market_type, q.price_american, q.line, q.sportsbook
        FROM market_decisions d
        JOIN market_quotes q ON d.quote_id = q.quote_id
        JOIN games g ON q.game_id = g.game_id
        WHERE d.decision_id IN ({placeholders})
        ORDER BY d.ev DESC
    """
    con = sqlite3.connect(db)
    try:
        rows = con.execute(query, use_ids).fetchall()
    finally:
        con.close()
    return [
        _format_straight_label(
            away=r[0], home=r[1], selection=r[2], market_type=r[3],
            price_american=int(r[4]), line=r[5], sportsbook=str(r[6] or ""),
        )
        for r in rows
    ]


def _straight_from_pick_dict(p: dict) -> str:
    away = str(p.get("away") or "").strip()
    home = str(p.get("home") or "").strip()
    selection = str(p.get("selection") or "").strip()
    market_type = str(p.get("market_type") or "h2h")
    line = p.get("line")
    fair_probability = float(p.get("fair_probability") or 0.0)
    odin_fair = p.get("odin_fair_american")
    if odin_fair is None and 0.0 < fair_probability < 1.0:
        odin_fair = fair_american(fair_probability, float(p.get("push_probability") or 0.0))
    if away and home and selection and odin_fair is not None:
        line_s = ""
        if line is not None:
            line_s = f" {float(line):+g}" if market_type == "spreads" else f" {float(line):g}"
        return (
            f"{away} @ {home} {selection}{line_s} · ODIN {fair_probability:.1%} · "
            f"ODIN odds {int(odin_fair):+d}"
        )
    label = str(p.get("label") or "").strip()
    if label:
        return label
    return ""


def _straights_for_display(root: Path, meta: dict, text: str, limit: int | None = None) -> list[str]:
    picks = meta.get("straight_picks") or []
    if picks:
        chosen = picks if limit is None else picks[:limit]
        out = [_straight_from_pick_dict(p) for p in chosen if isinstance(p, dict)]
        return [x for x in out if x]
    return []


def _model_picks_for_display(meta: dict, limit: int | None = None) -> list[str]:
    out = []
    picks = meta.get("model_picks") or []
    for pick in picks if limit is None else picks[:limit]:
        if not isinstance(pick, dict):
            continue
        selection = str(pick.get("selection") or "")
        probability = float(pick.get("win_probability") or 0.0)
        spread = float(pick.get("fair_spread") or 0.0)
        total = float(pick.get("fair_total") or 0.0)
        odds = int(pick.get("odin_odds") or 0)
        away = str(pick.get("away") or "")
        home = str(pick.get("home") or "")
        away_score = float(pick.get("expected_away_score") or 0.0)
        home_score = float(pick.get("expected_home_score") or 0.0)
        confidence = str(pick.get("confidence") or "MODEL PICK")
        if selection and 0.0 < probability < 1.0:
            out.append(
                f"{selection} to win · ODIN {probability:.1%} · "
                f"ODIN odds {odds:+d} · {away} {away_score:.1f} - {home} {home_score:.1f} · "
                f"ODIN spread {selection} {spread:+.1f} · ODIN total {total:.1f}"
            )
    return out


def _parse_straights(text: str, limit: int = 6) -> list[str]:
    picks: list[str] = []
    in_section = False
    for line in text.splitlines():
        if line.startswith(("ODIN PICKS", "BEST STRAIGHT PICKS")):
            in_section = True
            continue
        if in_section:
            if not line.strip():
                break
            if (line.startswith("BEST ") and "PARLAY" in line) or line.startswith("ODIN 2-LEG PICK"):
                break
            m = re.match(r"\d+\.\s+.+?\s+(.+?)\s+\|\s+ODIN", line)
            if m:
                picks.append(m.group(1).strip())
            if len(picks) >= limit:
                break
    return picks


def _parlay_block(text: str, meta: dict) -> tuple[str, str, str]:
    parlays = meta.get("parlays") or {}
    published = None
    for n in (2, 3, 4, 5, 6):
        t = parlays.get(str(n))
        if t and t.get("odin_odds") is not None:
            published = (n, t)
            break
    if published:
        n, ticket = published
        legs = ticket.get("legs") or []
        leg_parts = []
        for x in legs[:6]:
            if isinstance(x, dict):
                leg_parts.append(_public_label(str(x.get("label") or x.get("decision_id") or "")))
            else:
                leg_parts.append(_public_label(str(x)))
        leg_txt = " + ".join(p for p in leg_parts if p)
        fair = int(ticket.get("odin_odds"))
        probability = float(ticket.get("odin_probability") or 0) * 100
        return (
            f'<p class="verdict spec">ODIN {n}-leg pick</p>',
            f"<p>ODIN {probability:.1f}% · ODIN odds {fair:+d} · {leg_txt}</p>",
            "",
        )

    best_neg = ""
    stretch = ""
    m = re.search(
        r"BEST 2-LEG PARLAY\nUnavailable: (.+?)(?:\n\n|\Z)",
        text,
        re.DOTALL,
    )
    if m:
        reason = m.group(1).strip().splitlines()[0]
        best_neg = f"<p>{reason}</p>"

    return (
        '<p class="verdict skip">SKIP — no official parlay</p>',
        "<p>ODIN parlays unavailable.</p>",
        "",
    )


def render(txt_path: Path, json_path: Path, out_html: Path, out_txt: Path, *, root: Path) -> None:
    text = txt_path.read_text(encoding="utf-8")
    meta: dict = {}
    if json_path.exists():
        try:
            meta = json.loads(json_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            meta = {}

    if not meta or not meta.get("model_version"):
        raise RuntimeError("published ODIN engine model missing; output withheld")
    db=root/"data"/"odin_nfl.sqlite3"
    if db.is_file():
        with sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro",uri=True) as conn:
            row=conn.execute(
                "SELECT version FROM model_versions WHERE status='active' "
                "AND model_type='adaptive_factor' ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        current=row[0] if row else None
        declared=meta.get("learning_version") if meta.get("learning_applied") else None
        if current!=declared:
            raise RuntimeError("ODIN model updated: refusing to publish old predictions")
    report_sha=hashlib.sha256(json_path.read_bytes()).hexdigest()[:12]
    model_id=hashlib.sha256(str(meta["model_version"]).encode()).hexdigest()[:12]
    model_stamp=f"Ichabod model {model_id} | published report {report_sha}"

    ts = meta.get("generated_at_local") or meta.get("generated_at_utc")
    if ts:
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            stamp = dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S %Z")
        except ValueError:
            stamp = str(ts)
    else:
        stamp = datetime.now(tz=TZ).strftime("%Y-%m-%d %H:%M:%S %Z")

    week = meta.get("week", "?")
    stype = str(meta.get("season_type", "REG")).upper()
    if stype != "REG":
        raise ValueError(f"REGULAR_SEASON_ONLY (report={stype})")
    title_week = f"Week {week}"
    model_only = str(meta.get("mode") or "").upper() == "OFFLINE_MODEL_ONLY"
    honesty = ""

    parlay_head, parlay_body, parlay_extra = _parlay_block(text, meta)
    # These are the *published* ODIN model combinations, not new calculations.
    if not model_only:
        components=[]
        for n in range(2,7):
            ticket=(meta.get("parlays") or {}).get(str(n))
            if not ticket or ticket.get("odin_odds") is None:
                continue
            legs=" + ".join(html.escape(str(x.get("label") or "")) for x in ticket.get("legs",[]) if isinstance(x,dict))
            prob=float(ticket["odin_probability"])
            price=int(ticket["odin_odds"])
            calibration=str(ticket.get("calibration_status") or "UNVALIDATED")
            components.append(
                f'<p><b>ODIN {n}-leg model combination</b><br>'
                f'ODIN {prob:.1%} ? estimated fair odds {price:+d} ? '
                f'{html.escape(calibration)} calibration<br>{legs}</p>'
            )
        if components:
            parlay_head='<p class="verdict spec">ODIN published 2 to 6 leg model combinations</p>'
            parlay_body="".join(components)
            parlay_extra='<p class="note">Model-derived estimates, not executable bookmaker parlays. Cross-game dependence is not established.</p>'
    straights = _model_picks_for_display(meta)
    if not model_only:
        straights.extend(_straights_for_display(root,meta,text))
    if model_only:
        parlay_head = '<p class="verdict skip">ODIN parlays unavailable</p>'
        parlay_body = ''
        parlay_extra = ''
    empty_text = "No local model picks available" if model_only else "No actionable straights"
    straight_items = "\n".join(f'<li class="pick">{html.escape(s)}</li>' for s in straights) or f"<li>{html.escape(empty_text)}</li>"

    mobile_txt_lines = [f"ODIN NFL {title_week}", stamp, model_stamp, ""]
    parlay_txt = "MODE: OFFLINE MODEL-ONLY" if model_only else "ODIN PARLAYS: UNAVAILABLE"
    for n in (2, 3, 4, 5, 6):
        t = (meta.get("parlays") or {}).get(str(n))
        if t and t.get("odin_odds") is not None:
            parlay_txt = "ODIN PARLAYS: 2–6 LEG PICKS PUBLISHED"
            break
    mobile_txt_lines.append(parlay_txt)
    if straights:
        label = "ODIN MODEL PICKS:" if model_only else "ALL ODIN PICKS:"
        mobile_txt_lines.extend(["", label] + [f"- {s}" for s in straights])
    _atomic_write_text(out_txt, "\n".join(mobile_txt_lines) + "\n")

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
<meta http-equiv="refresh" content="60">
<title>ODIN Picks</title>
<style>
:root {{ --bg:#0d1117; --card:#161b22; --text:#e6edf3; --muted:#8b949e; --green:#3fb950; --red:#f85149; --gold:#d4a72c; --blue:#58a6ff; }}
* {{ box-sizing: border-box; }}
body {{ margin:0; padding:16px; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background:var(--bg); color:var(--text); font-size:17px; line-height:1.45; }}
h1 {{ font-size:1.35rem; margin:0 0 4px; }}
.meta {{ color:var(--muted); font-size:0.85rem; margin-bottom:20px; }}
.card {{ background:var(--card); border-radius:12px; padding:16px; margin-bottom:14px; border:1px solid #30363d; }}
.card h2 {{ font-size:1rem; margin:0 0 10px; color:var(--blue); text-transform:uppercase; letter-spacing:.04em; }}
.verdict {{ font-size:1.1rem; font-weight:700; }}
.skip {{ color:var(--red); }}
.spec {{ color:var(--gold); }}
ul {{ margin:8px 0 0; padding-left:1.2em; }}
li {{ margin:6px 0; }}
.pick {{ font-weight:600; }}
.note {{ color:var(--muted); font-size:0.9rem; margin-top:8px; }}
a {{ color:var(--blue); }}
</style>
</head>
<body>
<h1>ODIN LineForge — NFL</h1>
<p class="meta">{html.escape(stamp)} | {html.escape(title_week)}<br>{html.escape(model_stamp)}<br>Model {html.escape(str(meta["model_version"]))}</p>
<div class="card">
<h2>Parlay</h2>
{parlay_head}
{parlay_body}
{parlay_extra}
</div>

<div class="card">
<h2>{"ODIN model picks" if model_only else "All ODIN picks"}</h2>
<ul>
{straight_items}
</ul>
{honesty}
</div>

<p class="meta">Auto-refresh 60s · <a href="/">Full slate</a> · <a href="/picks.html">This page</a></p>
</body>
</html>
"""
    _atomic_write_text(out_html, page)
    _atomic_copy(out_html, DISPLAY_DIR / "picks.html")
    _atomic_copy(out_txt, DISPLAY_DIR / "picks.txt")
    print(f"PICKS_RENDER html={out_html} vizio={DISPLAY_DIR / 'picks.html'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=os.environ.get("ODIN_ROOT", str(Path.home() / ".local/share/odin-lineforge-nfl/data")))
    parser.add_argument("--season", type=int, default=int(os.environ.get("ODIN_SEASON", "2026")))
    parser.add_argument("--season-type", default=os.environ.get("ODIN_SEASON_TYPE", "REG"))
    parser.add_argument("--week", type=int, default=None)
    args = parser.parse_args(argv)
    root = Path(args.root)
    txt, js = _find_report(root, args.season, args.season_type, args.week)
    out_html = root / "picks-mobile.html"
    out_txt = root / "picks-mobile.txt"
    render(txt, js, out_html, out_txt, root=root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

