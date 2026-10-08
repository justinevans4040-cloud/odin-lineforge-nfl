# ODIN LINEFORGE: Verified 2026 Season Through October 8, 2026

## Scope and rules of evidence
This is an independently checked, non-promotional snapshot of the actual ODIN system on Ichabod. It does **not** assert that an unverified prediction was issued before kickoff, a quote remained executable at a sportsbook, or a wager was placed. The official ESPN scoreboard was retrieved anew for every 2026 regular-season week 1–18; 272 scheduled games were found, 64 finished, and **all 64 final scores independently matched ODIN's persisted settlement data**, including DEN 10, KC 31 in Week 1. Another 208 games remain.

## Provenance defect identified and repaired
The archived Week 1 report claims generation on **July 28, 2026**, but it names an adaptive model actually created **September 15, 2026**. The real Week 1 results can be confirmed, but that report is **not trustworthy evidence of picks issued with that model before kickoff**. Its 16 winner choices and five 2–6-leg parlay positions (21 observations) are excluded with explicit `EXCLUDED_INVALID_PROVENANCE`, rather than being silently counted as wins or losses. This is not the same as saying Week 1 had no results.

All categories, with distinct lines and tickets deduplicated, were regraded after enforcing model-creation and kickoff chronology. In production the remaining eligible record is **19 wins, 16 losses, 54.29% across 35 selections**, broken down:

| Regular-season week | W | L | Win rate | Excluded or pending |
| --- | ---: | ---: | ---: | --- |
| 1 | 0 | 0 | Not verifiable | 21 positions citing future-created model |
| 2 | 9 | 11 | 45.00% | 1 after-kickoff publication |
| 3 | 6 | 2 | 75.00% | 19 after-kickoff publications |
| 4 | 4 | 3 | 57.14% | 19 after-kickoff publications |
| 5 | 0 | 0 | Pending | 70 distinct positions pending across multiple archived forecasts |

These are **categorical selection observations**, not 35 independent games, 35 placed wagers, or a demonstrated profitable strategy. Position-level P/L is hypothetical, not verifiable executed bankroll performance. The bet-specific learning calibration remains inactive until a meaningful prospective sample supports it.

## Fresh Super Bowl LXI projection, not a restored static pick
On **Oct 8, 2026**, ODIN actually completed **500,000 deterministic full-season simulations** from the **current active engine**, using the 272-game verified ESPN schedule, **all 64 actual final results**, and **208 remaining games**. The upcoming week's matchup probabilities are taken from the actual ODIN 250,000-draw/game weekly publication. Later games use the same current ODIN structural model and calibrated game-score distribution with currently available team-state snapshots. The playoff bracket is modeled with reseeding, conditional overtime and neutral Super Bowl probabilities.

| Team | Simulated Super Bowl champion probability |
| --- | ---: |
| Seattle Seahawks (SEA) | **14.9450%** |
| Buffalo Bills (BUF) | 11.3332% |
| Jacksonville Jaguars (JAX) | 10.0104% |
| San Francisco 49ers (SF) | 9.7376% |
| Baltimore Ravens (BAL) | 8.1682% |
| Kansas City Chiefs (KC) | 6.4250% |
| Los Angeles Rams (LA) | 5.6890% |
| Minnesota Vikings (MIN) | 4.8278% |

**Most frequent Super Bowl pairing: BUF vs SEA, occurring in 5.2542% of simulated seasons.** AFC title favorite BUF (20.8786%), NFC title favorite SEA (25.0496%). Across all 32 teams, simulated championship probabilities sum to 100.00%. Source/model/report hashes are embedded in `season-outlook-2026.json`. The program is deterministic under seed 20261008 and regenerates the entire projection after each successful new ODIN weekly report, fetching the ESPN 18-week schedule again.

**Material limitations:** This is **research, not an independently certified futures betting model**. Exact NFL multilevel tiebreakers are approximated; future injuries, weather, rosters and evolving team form are held unknown/fixed; future game simulation sample noise and model risk persist; and no real sportsbook futures quote or acceptance was verified. 500,000 simulation paths do not remove model error.

## Market-quote reality check
The ODIN weekly market report uses provider snapshots from Action Network/ESPN/other odds feeds, **not screenshots or receipts of actually accepted sportsbook bets**. Numerous odds providers mark timestamps as `retrieved_at` rather than original provider-side quote time. A bookmaker's price, limits, jurisdiction, line movement, offer cancellation and live bet acceptance must be separately reconfirmed. The UI now explicitly warns when a quote is >15 minutes old or lacks a timestamp, and does not claim the reported EV is bankable.

## Cross-surface integrity and deployment evidence
The actual operator dashboard `http://100.77.131.28:8900` and readonly public mirror serve an authenticated-to-local-file, hash-bound research projection that matches the **active ODIN model** and guarded current weekly publication. Both publish the *same* full-season favorite, top eight contenders, most likely pairing, and week-by-week verified grading from engine-generated JSON. Old July championship values were **not restored**. On model/report mismatch, the futures card is withheld. It refreshes along with the existing page every 60 seconds/on tab focus.

On Ichabod, after application of this change: **159 engine tests passed, 29 dashboard tests passed; bash and JavaScript syntax checks passed.** Confirmed HTTP200 at operator and readonly mirror with matching report/model IDs and result categories, and control/public service + learning/cycle timers active. The latest weekly UI displayed **50 individual current predictions and 5 parlay model combinations**, never confused with placed tickets.

Local audit materials, protected original application/control snapshots, consistent **5,621,379,072-byte** prechange SQLite database backup, independently fetched ESPN source JSON, SHA256 deployment manifest, and the 500,000-draw source/output:
`~/.local/share/odin-lineforge-nfl/archives/ODIN_FULL_SEASON_FORENSIC_20261008/`.

Live source:
- `app/scripts/project_full_season.py` current model-based projection, run again from `app/scripts/odin-cycle.sh` on each successful cycle;
- `app/src/odin_nfl/pick_ledger.py` provenance and weekly grading;
- `app/src/odin_nfl/cli.py` atomic engine grading output at `data/data/reports/current-performance.json`;
- `data/data/reports/season-outlook-2026.json` latest actual futures simulation;
- `control/odin_control.py` model/report hash gate;
- `control/odin_public.py` sanitized public mirror;
- `control/static/` user-visible views and odds warnings.

**Audit verdict:** The past game outcomes and new simulations are mathematically real and repeatable on ODIN, but market availability, independent prospective profitability, complete future context and the invalid Week 1 pick provenance **have not been proven**. Do not sell the 54.29% as a professional-grade audited return or the Seattle 14.945% model output as an executable wager.
