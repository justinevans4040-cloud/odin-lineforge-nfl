#!/usr/bin/env python3
"""Eye 'proven bucket' evidence v2 — built from the long out-of-sample history, checked against the live season.

A disagreement bucket (size of ODIN's disagreement with the closing market) is PROVEN for a market only when
  1. history: the walk-forward out-of-sample replay (nflverse real closing prices) in that bucket has at least
     MIN_HIST_N priced bets AND the lower bound of its 95% week-cluster bootstrap ROI CI is above zero; and
  2. live: the 2026 sample in that bucket does not contradict it (fewer than MIN_LIVE_N bets, or its ROI CI upper
     bound is above zero).
Thresholds are below with their reasons; nothing is tuned to produce picks.

usage: build_eye_evidence_v2.py SCORECARD_JSON OUT_JSON [OUT_JSON ...]
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone

# Why 300: with flat 1u bets at ~-110 the per-bet SD of profit is ~0.95u, so n=300 gives a ROI standard error of
# ~5.5%; below that a bootstrap CI over week clusters is too unstable to trust its lower bound.
MIN_HIST_N = 300
# Why 30: below ~30 bets a live bucket's CI spans roughly +-35% ROI and cannot contradict anything.
MIN_LIVE_N = 30
CI_LOWER_MUST_EXCEED = 0.0

GAP_MEASURE = {"spreads": "margin", "h2h": "margin", "totals": "total"}
GAP_TEXT = {"margin": "|ODIN expected home margin - market home margin| in points",
            "total": "|ODIN expected total - market total| in points"}


def record(x):
    return f"{x.get('W', 0)}-{x.get('L', 0)}-{x.get('P', 0)}" if x.get("n") else None


def main():
    sc_path, outs = sys.argv[1], sys.argv[2:]
    sc = json.load(open(sc_path))
    H, LV = sc["history"], sc["live_2026"]["markets"]
    buckets = []
    for market in ("spreads", "h2h", "totals"):
        for label, hb in H[market]["by_bucket"].items():
            lb = LV[market]["by_bucket"].get(label, {"n": 0})
            hist_ok = hb.get("n", 0) >= MIN_HIST_N and hb.get("roi_ci") and hb["roi_ci"][0] > CI_LOWER_MUST_EXCEED
            live_n = lb.get("n", 0)
            live_contra = bool(live_n >= MIN_LIVE_N and lb.get("roi_ci") and lb["roi_ci"][1] < 0)
            proven = bool(hist_ok and not live_contra)
            if proven:
                reason = "history ROI CI above zero and live season does not contradict"
            elif hb.get("n", 0) < MIN_HIST_N:
                reason = f"history too small (n={hb.get('n', 0)} < {MIN_HIST_N})"
            elif not hist_ok:
                reason = (f"no proven edge: {hb['n']} out-of-sample games, "
                          f"history ROI {hb['roi']:+.1%}, 95% CI [{hb['roi_ci'][0]:+.1%}, {hb['roi_ci'][1]:+.1%}] includes or is below zero")
            else:
                reason = f"history positive but live 2026 contradicts (ROI CI upper {lb['roi_ci'][1]:+.1%} < 0)"
            buckets.append({
                "market": market, "gap_min": hb["gap_min"], "gap_max": hb["gap_max"], "gap_measure": GAP_MEASURE[market],
                "live_label": label, "live_n": live_n, "live_roi": lb.get("roi"), "live_roi_ci": lb.get("roi_ci"),
                "live_record": record(lb), "live_contradicts": live_contra,
                "hist_n": hb.get("n", 0), "hist_record": record(hb), "hist_hit_rate": hb.get("hit_rate"), "hist_hit_ci": hb.get("hit_ci"),
                "hist_roi": hb.get("roi"), "hist_roi_ci": hb.get("roi_ci"),
                "hist_logloss_model": hb.get("logloss_model"), "hist_logloss_market": hb.get("logloss_market"),
                "proven": proven, "reason": reason})
    seasons = sorted(H["spreads"]["by_season"])
    out = {
        "version": 2,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scorecard": os.path.abspath(sc_path),
        "scorecard_generated_at": sc.get("generated_at"),
        "history_span": f"{seasons[0]}-{seasons[-1]} regular seasons, walk-forward (each season scored with settings fitted on prior seasons only)",
        "history_source": "nflverse closing spread/total/moneyline + prices; ODIN core-baseline replay forecasts",
        "live_source": "2026 settled games: ODIN's last forecast before kickoff vs nflverse closing prices",
        "min_hist_n": MIN_HIST_N, "min_live_n": MIN_LIVE_N, "min_n": MIN_LIVE_N,
        "gap_definition": GAP_TEXT["margin"] + " (spreads, h2h); " + GAP_TEXT["total"] + " (totals)",
        "gap_definitions": GAP_TEXT,
        "rule": ("A bucket is the size of ODIN's disagreement with the closing market. A bucket is PROVEN for a market only when "
                 f"(1) the {seasons[0]}-{seasons[-1]} walk-forward history in that bucket has at least {MIN_HIST_N} real-priced bets "
                 "and the lower bound of its 95% ROI confidence interval (week-cluster bootstrap) is above zero, and "
                 f"(2) the live 2026 sample in that bucket does not contradict it (fewer than {MIN_LIVE_N} bets, or its ROI CI upper "
                 "bound above zero). Totals are measured by the totals disagreement, not the margin."),
        "market_summary": {m: {"hist": {k: H[m]["all"].get(k) for k in ("n", "W", "L", "P", "hit_rate", "roi", "roi_ci", "logloss_model", "logloss_market")},
                               "live": {k: LV[m]["all"].get(k) for k in ("n", "W", "L", "P", "hit_rate", "roi", "roi_ci")},
                               "live_clv": LV[m].get("clv"),
                               "proven_buckets": sum(1 for b in buckets if b["market"] == m and b["proven"])}
                           for m in ("spreads", "h2h", "totals")},
        "buckets": buckets}
    for p in outs:
        d = os.path.dirname(os.path.abspath(p))
        fd, tmp = tempfile.mkstemp(prefix=".eye_evidence.", suffix=".json", dir=d)
        with os.fdopen(fd, "w") as fh:
            json.dump(out, fh, indent=1)
        os.replace(tmp, p)
        print("wrote", p)
    for b in buckets:
        print(b["market"], b["live_label"], "hist", b["hist_n"], b["hist_roi"], b["hist_roi_ci"], "live", b["live_n"], b["live_roi"], "PROVEN" if b["proven"] else "no")


if __name__ == "__main__":
    main()
