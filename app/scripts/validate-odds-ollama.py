#!/usr/bin/env python3
"""Post-fetch odds sanity check: deterministic rules + Ollama GPU review."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_MODEL = os.environ.get("ODIN_OLLAMA_MODEL", "ministral-3:3b")
OLLAMA_URL = os.environ.get("ODIN_OLLAMA_URL", "http://127.0.0.1:11434")
SKIP_OLLAMA = os.environ.get("ODIN_ODDS_VALIDATE_SKIP_OLLAMA", "") in ("1", "true", "yes")
# A 12-game snapshot made the 3B model run out of tokens mid-JSON
# ("ollama_bad_json"). Review a few games per call with room to answer.
OLLAMA_CHUNK_EVENTS = max(1, int(os.environ.get("ODIN_ODDS_VALIDATE_CHUNK", "4")))
OLLAMA_NUM_PREDICT = int(os.environ.get("ODIN_ODDS_VALIDATE_NUM_PREDICT", "1024"))
OLLAMA_TIMEOUT_S = float(os.environ.get("ODIN_ODDS_VALIDATE_TIMEOUT", "90"))

AMERICAN_MIN, AMERICAN_MAX = -10000, 10000
JUICE_MIN, JUICE_MAX = -500, 500
SPREAD_MIN, SPREAD_MAX = -35.0, 35.0
TOTAL_MIN, TOTAL_MAX = 15.0, 80.0


def _flag(level: str, code: str, message: str, **extra: object) -> dict:
    row: dict = {"level": level, "code": code, "message": message}
    row.update(extra)
    return row


def bookmaker_stats(payload: list) -> dict:
    per_event = [len(e.get("bookmakers") or []) for e in payload]
    total = sum(per_event)
    avg = total / len(per_event) if per_event else 0.0
    return {
        "total_bookmakers": total,
        "avg_books_per_event": round(avg, 2),
        "min_books_per_event": min(per_event) if per_event else 0,
        "max_books_per_event": max(per_event) if per_event else 0,
    }


def deterministic_checks(payload: list) -> list[dict]:
    flags: list[dict] = []
    if not payload:
        flags.append(_flag("critical", "empty_snapshot", "No events in odds snapshot"))
        return flags

    stats = bookmaker_stats(payload)
    if stats["avg_books_per_event"] <= 1.0 and stats["total_bookmakers"] > 0:
        flags.append(
            _flag(
                "warn",
                "single_book_slate",
                "Snapshot averages <=1 bookmaker per event (ESPN free feed or missing Odds API key)",
                **stats,
            )
        )

    seen_ids: set[str] = set()
    for event in payload:
        eid = str(event.get("id") or "")
        if eid in seen_ids:
            flags.append(_flag("warn", "duplicate_event", f"Duplicate event id {eid}", event_id=eid))
        seen_ids.add(eid)

        home = event.get("home_team") or ""
        away = event.get("away_team") or ""
        if not home or not away:
            flags.append(_flag("critical", "missing_teams", f"Event {eid} missing home/away", event_id=eid))

        bookmakers = event.get("bookmakers") or []
        if not bookmakers:
            flags.append(_flag("warn", "no_bookmakers", f"No bookmakers for {away}@{home}", event_id=eid))

        for bm in bookmakers:
            for market in bm.get("markets") or []:
                mkey = market.get("key") or ""
                for outcome in market.get("outcomes") or []:
                    price = outcome.get("price")
                    name = outcome.get("name") or ""
                    point = outcome.get("point")

                    if price is None:
                        flags.append(_flag("warn", "missing_price", f"Missing price {mkey}/{name}", event_id=eid))
                        continue

                    try:
                        p = int(price)
                    except (TypeError, ValueError):
                        flags.append(_flag("critical", "bad_price_type", f"Non-int price {price!r}", event_id=eid))
                        continue

                    if p < AMERICAN_MIN or p > AMERICAN_MAX:
                        flags.append(_flag("critical", "price_out_of_range", f"Absurd american odds {p:+d}", event_id=eid, market=mkey, selection=name, price=p))
                    elif abs(p) > 1000 and mkey in ("spreads", "totals"):
                        flags.append(_flag("critical", "juice_anomaly", f"Spread/total juice {p:+d} looks corrupt (+10100 style)", event_id=eid, market=mkey, selection=name, price=p))
                    elif mkey in ("spreads", "totals") and (p < JUICE_MIN or p > JUICE_MAX):
                        flags.append(_flag("warn", "juice_suspicious", f"Unusual juice {p:+d}", event_id=eid, market=mkey, selection=name, price=p))

                    if point is not None:
                        try:
                            pt = float(point)
                        except (TypeError, ValueError):
                            flags.append(_flag("warn", "bad_line", f"Bad line {point!r}", event_id=eid))
                            continue
                        if mkey == "spreads" and (pt < SPREAD_MIN or pt > SPREAD_MAX):
                            flags.append(_flag("warn", "spread_out_of_range", f"Spread {pt}", event_id=eid, selection=name, point=pt))
                        if mkey == "totals" and (pt < TOTAL_MIN or pt > TOTAL_MAX):
                            flags.append(_flag("warn", "total_out_of_range", f"Total {pt}", event_id=eid, point=pt))

    return flags


def summarize_for_llm(payload: list, max_events: int = 12, offset: int = 0) -> str:
    rows = []
    for event in payload[offset:offset + max_events]:
        home = event.get("home_team")
        away = event.get("away_team")
        markets: dict = {}
        for bm in (event.get("bookmakers") or [])[:4]:
            for m in bm.get("markets") or []:
                key = m.get("key")
                if key not in markets:
                    markets[key] = []
                for o in m.get("outcomes") or []:
                    markets[key].append({"name": o.get("name"), "price": o.get("price"), "point": o.get("point")})
        rows.append({
            "id": event.get("id"),
            "matchup": f"{away}@{home}",
            "bookmakers": len(event.get("bookmakers") or []),
            "markets": markets,
        })
    return json.dumps(rows, separators=(",", ":"))


def ollama_review_chunked(payload: list, model: str, review=None) -> tuple[list[dict], str | None]:
    """Review the snapshot a few games at a time; retry a bad reply once.

    Returns (flags, summary) or (flags, 'ollama_...' error) when no chunk could be read.
    """
    review = review or ollama_review
    flags: list[dict] = []
    summaries: list[str] = []
    errors: list[str] = []
    for start in range(0, len(payload), OLLAMA_CHUNK_EVENTS):
        chunk = summarize_for_llm(payload, OLLAMA_CHUNK_EVENTS, start)
        got, res = review(chunk, model)
        if isinstance(res, str) and res.startswith("ollama_bad_json"):
            got, res = review(chunk, model)
        if isinstance(res, str) and res.startswith("ollama_"):
            errors.append(res)
            continue
        flags.extend(got)
        if res:
            summaries.append(res)
    reviewed = -(-len(payload) // OLLAMA_CHUNK_EVENTS) - len(errors)
    if reviewed <= 0 and errors:
        return flags, errors[0]
    note = f"{reviewed}/{reviewed + len(errors)} chunks reviewed"
    if errors:
        note += f"; unreadable: {errors[0][:80]}"
    return flags, "; ".join([note, *summaries[:3]])


def ollama_review(summary_json: str, model: str) -> tuple[list[dict], str | None]:
    prompt = (
        "You are an NFL odds QA checker. Review this odds JSON snapshot ONLY for clearly corrupt data."
        " Normal spread juice is about -110; mirrored spread points (+3.5/-3.5) are expected."
        " Flag CRITICAL only for absurd american prices (abs(price)>1000 on spreads/totals, e.g. +10100),"
        " impossible totals (below 10 or above 90), or missing home/away teams."
        " Flag WARN for mild inconsistencies. Do NOT flag standard -110 juice or normal h2h moneylines."
        ' Reply with ONLY valid JSON: {"flags":[{"level":"warn|critical","code":"snake_case",'
        '"message":"..."}], "summary":"one sentence"}. '
        'If clean, return {"flags":[],"summary":"ok"}.\n\n'
        f"SNAPSHOT:\n{summary_json}"
    )
    body = json.dumps({"model": model, "prompt": prompt, "stream": False, "format": "json",
                       "options": {"temperature": 0, "num_predict": OLLAMA_NUM_PREDICT}}).encode()
    req = urllib.request.Request(f"{OLLAMA_URL}/api/generate", data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT_S) as resp:
            data = json.load(resp)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return [], f"ollama_unreachable: {exc}"

    raw = (data.get("response") or "").strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            return [], f"ollama_bad_json: {raw[:200]}"
        try:
            parsed = json.loads(m.group())
        except json.JSONDecodeError:
            return [], f"ollama_bad_json: {raw[:200]}"

    flags = []
    for item in parsed.get("flags") or []:
        level = str(item.get("level") or "warn").lower()
        if level not in ("warn", "critical"):
            level = "warn"
        flags.append(_flag(level, str(item.get("code") or "ollama_flag"), str(item.get("message") or ""), source="ollama"))
    summary = str(parsed.get("summary") or "")
    return flags, summary or None


def merge_flags(*groups: list[dict]) -> list[dict]:
    seen: set[tuple] = set()
    out: list[dict] = []
    for group in groups:
        for f in group:
            key = (f.get("level"), f.get("code"), f.get("message"), f.get("event_id"))
            if key in seen:
                continue
            seen.add(key)
            out.append(f)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate NFL odds snapshot (deterministic + Ollama GPU)")
    parser.add_argument("odds_path", type=Path, help="Path to espn-current.json")
    parser.add_argument("--out", type=Path, default=None, help="Write odds-validation.json here")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--skip-ollama", action="store_true", default=SKIP_OLLAMA)
    args = parser.parse_args(argv)

    odds_path = args.odds_path
    out_path = args.out or odds_path.parent / "odds-validation.json"

    try:
        payload = json.loads(odds_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        report = {"ok": False, "checked_at": datetime.now(timezone.utc).isoformat(), "odds_path": str(odds_path),
                  "flags": [_flag("critical", "unreadable", str(exc))], "ollama_model": None, "ollama_summary": None}
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"ODDS_VALIDATE critical unreadable {odds_path}", file=sys.stderr)
        return 1

    if isinstance(payload, dict) and "events" in payload:
        payload = payload["events"]
    if not isinstance(payload, list):
        payload = []

    stats = bookmaker_stats(payload)
    det_flags = deterministic_checks(payload)
    ollama_flags: list[dict] = []
    ollama_summary = None
    ollama_error = None

    if not args.skip_ollama and payload:
        ollama_flags, result = ollama_review_chunked(payload, args.model)
        if isinstance(result, str) and result.startswith("ollama_"):
            ollama_error = result
        else:
            ollama_summary = result

    # The local model is an advisory second reader. Its flags are recorded but
    # never count as warnings or block odds: on the 2026-11-18 snapshot it
    # called ordinary -759/+550 moneylines "absurd". Only the deterministic
    # rules above decide critical/warn.
    for f in ollama_flags:
        f["level"] = "advisory"
        if not str(f.get("code", "")).startswith("ollama_"):
            f["code"] = f"ollama_{f.get('code', 'flag')}"
        if not str(f.get("message", "")).startswith("[ollama advisory]"):
            f["message"] = f"[ollama advisory] {f.get('message', '')}"

    flags = merge_flags(det_flags, ollama_flags)
    critical = [f for f in det_flags if f.get("level") == "critical"]
    warns = [f for f in flags if f.get("level") == "warn"]

    report = {
        "ok": len(critical) == 0,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "odds_path": str(odds_path),
        "events": len(payload),
        **stats,
        "flags": flags,
        "critical_count": len(critical),
        "warn_count": len(warns),
        "advisory_count": len(ollama_flags),
        "ollama_model": None if args.skip_ollama else args.model,
        "ollama_summary": ollama_summary,
        "ollama_error": ollama_error,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(
        f"ODDS_VALIDATE events={len(payload)} books={stats['total_bookmakers']} "
        f"avg={stats['avg_books_per_event']} critical={len(critical)} warn={len(warns)} "
        f"advisory={len(ollama_flags)} ollama={'ok' if ollama_summary else (ollama_error or 'skipped')[:40]} out={out_path}"
    )
    if critical:
        return 1
    if warns:
        return 2
    if ollama_error:
        print(f"ODDS_VALIDATE_ADVISORY_UNAVAILABLE: {ollama_error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
