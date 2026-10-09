> **CORRECTION, verified October 9, 2026:** This original document records an **initial, insufficiently conservative** deployment. A subsequent, more rigorous review found that the apparent improvement in historical 2-, 3- and 4-leg parlay probability adjustments did **not** have a positive lower 95% confidence bound when computed by independent held-out week. Those candidate parameters were **retired** on Ichabod, not marketed or retained as proven betting advantages. The historical replay remains connected to the prediction/market-learning pipeline; the active policy now uses ODIN's existing, unmodified probability baseline for categories lacking strong calibration evidence. Do not use the prior row labelled “Yes” as a claim of a verified profitable betting strategy. For current authoritative tests see `docs/ODIN_STATISTICAL_CALIBRATION_CORRECTION_20261009.md`.

# ODIN Unified Historical ↔ Live Intelligence: Code-Verified Deployment

**Date:** October 8, 2026 (America/Los_Angeles). **Authoritative host:** Ichabod. **Scope:** Connect the existing historical replay, adaptive-factor learning, current model, betting probabilities, win/loss grading, and 2–6-leg parlays into one continuous feedback system. Preserve existing private and read-only public sites and the user's preexisting 3-hour/manual engine schedule.

## What was actually in ODIN

Ichabod held 7,094 game rows (1999–2026), a 5.8 GB live SQLite store, 15,610 core forecasts, 256,951 recorded market quotes, 282,153 market decisions, 531 published selections, 531 grades, and 17 model versions at deployment audit. Historical research spans **27 recorded NFL seasons (1999–2025)**, **not 30 full play-by-play seasons**. 6,967 historical regular-season games had unique baseline 0.3 replay forecasts, final scores and PBP/schedule-derived features. Unlike an actual historic contemporaneous betting slip, those **retrospective** forecasts were calculated during a 2026 backfill. Their recorded source identifies a historical PBP replay, and the replay builder uses only PBP strictly prior to each target week. Historical sportsbook prices or executed bet slips are **not** present. Do not invent a historical ROI.

Adaptive football factors were already enabled with documented training and held-out learning (7,030 and 3,515 records in the active learning artifact). But *betting* calibration previously read **only 2026 published positions**, leaving every market category uncalibrated despite having the research archive.

## Now-connected research-to-market path

1. `app/src/odin_nfl/research_calibration.py` extracts one unique, source-provenanced, complete and labelled historical **baseline CORE 0.3 replay** per game and the corresponding final score. Rejects missing result, wrong distribution, unknown provenance, corrupt arrays and duplicates. Uses archive simulations (many of the older replays have 100 draws per game); this sampling uncertainty is not hidden. It does **not** produce historical sportsbook odds.
2. It grades, at the original game/season/week grain, the historical home winner; covers across a fixed labelled non-market **spread research grid**; over/under across a fixed **total research grid**; and a pre-outcome winner-ranked same-week 2–6-leg parlay for each year/week. Never cherry-picks outcomes. Synthetic grid thresholds are for mathematical evaluation, not historical book offers.
3. It fits a bounded **conditional logit confidence slope** on **1999–2022 only**, and freezes that candidate before evaluating on **2023, 2024 and 2025**. Push mass is preserved and opposing betting sides remain complementary. Activates an adjustment **only if** it beats the unchanged ODIN probability model on genuinely held-out seasons. If it doesn't improve, the baseline remains in use, but all those historical results are explicitly evaluated. A baseline left unchanged by evidence is intentional, not disconnected data.
4. `app/src/odin_nfl/historical_policy.py` publishes the winning historical category slopes into ODIN's **existing** `betting_policy_versions` database, with origin, yearly split, game counts, Brier baselines, challenge scores, validation status and SHA-256 fingerprint. Keeps later independently validated prospective policies higher priority. The daily `grade-and-learn-bets` pipeline now runs this training **before** the prospective optimizer so it continues to be linked automatically.
5. `app/src/odin_nfl/betting_optimizer.py` provides one shared `calibrate_market_probability` for winner, moneyline, spread, total and parlay market predictions. `market.py` uses it before evaluating sportsbook price/edge/EV and `report.py` uses it for the model winner, parlay probability, ODIN odds and LOCK picks. There is **no separate browser-side predictor**. The core field/margin/total adaptive model remains active as before.
6. Genuine eligible pregame **2026** records continue to enter `PublishedPickLedger`, are scored against settled game results, and are checked by the prospective `BettingOptimizer`. Future prospective policy changes still require at least 40 eligible training and 10 disjoint hold-out predictions in at least five game weeks and heldout improvement. No fabricated wager execution, ROI, or automatic retrospective quote reconstruction.
7. Fixed a real forecasting pipeline outage: after Thursday kickoff, `LiveWeekRunner` excludes games already started, but `context_readiness` incorrectly required a news record for **every** game in the full slate. The new optional `active_game_ids` requires news attribution solely for the actual eligible modeled matches **while retaining full-team roster/injury/schedule gates**. The user’s three-hour schedule, manual run button and all data-source validity checks are unchanged.

## Exact historical held-out result (baseline comparison)

| Category | Unique train game/week groups | Unique validation groups | Baseline holdout Brier | Challenger holdout Brier | Eligible historic adjustment |
| --- | ---: | ---: | ---: | ---: | --- |
| Moneyline winner | 6,137 | 815 | .2389419 | .2388510 | **No**, gain .0000909 below .0001 threshold |
| Spread probability (research lines) | 6,151 | 816 | .1949999 | .1949999 | **No**, baseline best |
| Total probability (research lines) | 6,151 | 816 | .2114491 | .2114417 | **No**, gain below threshold |
| Two-leg parlay | 408 | 54 | .2529752 | .2508089 | **Yes**, logit slope 0.55 |
| Three-leg parlay | 407 | 54 | .2292418 | .2271365 | **Yes**, logit slope 0.75 |
| Four-leg parlay | 406 | 54 | .1828461 | .1819067 | **Yes**, logit slope 0.95 |
| Five-leg parlay | 405 | 54 | .1408728 | .1419177 | **No**, candidate regressed |
| Six-leg parlay | 404 | 54 | .0839781 | .0859143 | **No**, candidate regressed |

These category samples are correlated repeated analyses of the **same 6,967 games** and are **not independent real-money wagers**. The play-by-play feature builder enforces season/week chronology, but archived historical injury/game-condition data and historical CORE 0.3 tuning can carry retrospective limitations. Therefore heldout improvement of 3 parlay categories is a **research backtest** and does not prove real-money betting profitability.

### Production audit checks

- Historical research in the new unified path: **6,967** baseline replay games across **27 seasons**; **464** year-week groups; **0** excluded for inconsistent replay provenance in this collection.
- Database backup created with SQLite's online backup API at `~/.local/share/odin-lineforge-nfl/archives/ODIN_UNIFIED_CALIBRATION_20261009/odin_nfl_before_unified.sqlite3`, 5,823,983,616 bytes and `PRAGMA quick_check=ok`.
- Rehearsed actual historical activation and immediate prospective optimizer on **the backup**: exactly one active policy with three historically validated parlay category parameters; no unvalidated changes to winner, spread, total or 5–6-leg models.
- After source deployment, the live `grade-and-learn-bets` run activated those 3 historically validated parlay calibration categories in the existing DB, left the prospective calibration gate unchanged, and maintained the verified 2026 result record **19 wins / 16 losses** across eligible bet/pick-category observations.
- Tested deterministic push conservation, home/away probability complementarity, no historical bookmaker inventions, train/test chronological separation, live/engine shared market math, real 2/3-leg LOCK parity and news coverage for already-started games; **172 live and staging tests passed**, plus full new tests.
- No public or private HTML/UI changes, and no existing timer or engine-run control changes. Public picks mirror remains a read-only proxy to Ichabod's freshly published engine report.
- The daily learning and 3-hour forecast cycles use **the same newly deployed algorithms**. Final runtime publication requires success from the real ODIN source-evidence gates and has its own verification log.

## Non-negotiable evidence boundaries

The calibration system is mathematically connected end to end, but a historical simulation is not a bookmaker-issued quote or an executed wager. The research-origin backtest is a conditional baseline evaluation, not proof of prospective profitability. Values that do not pass heldout improvement keep the existing model. A future current NFL result updates the real 2026 grade/learning path, not historical results. Actual market ROI and optimal stakes cannot be certified without real archived book prices, acceptance and stake history. Absolutely no invented historical prices or winning tickets are permitted.
