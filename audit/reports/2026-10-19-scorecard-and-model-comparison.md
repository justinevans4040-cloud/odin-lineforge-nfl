# ODIN pregame scorecard and paired-model audit
**Runtime:** Ichabod, 2026-10-19 Pacific. **Research record, not a betting-profit claim.**

## Ledger root cause and remediation
- The prior dashboard mixed winner forecasts, moneylines, spreads, totals and parlay outcomes, treating each category as one independent trial. The 40.49% combined figure was not football-game accuracy.
- Its `all_recorded_summary()` graded selections irrespective of model activation date and kickoff time. In the forensic archive: 2,990 raw publication records reduce to 382 distinct historical selections, including 39 post-kickoff and 21 future-model references.
- Scorecard v2 counts the latest **eligible** pregame selection per game and market, and the latest separately suggested parlay **per week and leg count**. Model-revision history and all original records stay intact.
- Live published scorecard immediately after recalculation: **25 game-winner wins, 21 losses, 1 tie/push, 1 pending, 54.35% on decided games**. Tracked pregame positions across all market categories: 151. A total of 2,779 eligible publication revisions are archived, not scored as new independent betting outcomes. No verified wagers are inferred.
- Other live scorecard categories: h2h 16-11, spreads 17-14, totals 10-16. Their outcomes are paper selections, not documented sportsbook results.

## Same-snapshot, genuine pregame forecast comparison
Method: for each settled 2026 Week 5–6 game, select only the **latest actually created pre-kickoff** feature snapshot and the contemporaneously archived champion forecast. Run the present transparent baseline on that *same* frozen feature vector, both with and without the current defensive-availability input. Compare against the settlement. Do not backfill model predictions from postgame features.

| Week | Settled, n | Active correct | Baseline correct | Active Brier | Baseline Brier | Active total MAE | Baseline total MAE |
|---|---:|---:|---:|---:|---:|---:|---:|
| 5 | 14 | 11 | 9 | 0.2002 | 0.2133 | 12.267 | 12.266 |
| 6 | 13 | 3 | 5 | 0.2901 | 0.3160 | 11.549 | 11.103 |

**Interpretation:** Active model's Week 6 winner accuracy is terrible (3/13), and baseline would have called 5/13, but baseline's Week 6 Brier score is worse. Across these few weeks, neither replacing the champion with baseline nor removing defensive injuries is a justified improvement. Week 6 defense-ablated baseline Brier was 0.3147 vs 0.3160 original baseline; W5 difference negligible. The Week 6 active margin MAE was 8.071 versus baseline 7.806. This is a diagnostic, **not** out-of-sample proof of a superior replacement.

## Safeguards and remaining work
- Core game predictions do not import market odds; the predictive model and paper betting calibration remain distinct.
- All 235 regression and integration tests passed after the ledger, CLI, control API and frontend changes. Release SHA-256 manifest rotated on Ichabod, previous manifest backed up.
- A live prospective challenger currently evaluates a totals/injury adjustment. It must meet its predeclared multiweek game quorum and score gates before promotion; no speculative model swap or prediction rewriting based on Sunday's games.
- Archived all-recorded history remains an accessible forensic input, but not the main accuracy metric. The public picks-only mirror remains a separate intentionally restricted view.
- **Unresolved:** Prospective margin/total calibration and sportsbook-verified profitability. A working data feed and passing software tests do not prove a betting advantage. Further honest model development needs disjoint real-game holdouts and category-specific comparisons.

## Monday-night live-week selection defect
The existing `detect_active_week` explicitly rolled forward when `day >= cur_max`, which selected Week 7 on **Monday October 19**, while the remaining Week 6 Washington/San Francisco game had not yet begun. Week 7 official NFL injury reports were unavailable, so the correctly fail-closed publication contract reported `official_injury_team_coverage` and the cycle failed. A failing Week 6/Week 7 boundary test was added first. The conditional was repaired to `day > cur_max` to keep Monday night in Week 6. The full suite then passed **236 tests**. The injury coverage gate was not weakened. A new live cycle was started afterward for separate validation; do not interpret test success as confirmed cycle success until its service exits successfully.


## Completed full engine forecast recovery, 2026-10-19

The first strict published-pick-only dashboard was defective as a measure of *the engine*: Week 3 and Week 4 each appeared as `1 W / 1 L` because only 2 of their sixteen published game-winner selections passed timing/provenance gates. The underlying `core_forecasts` table still preserved time-stamped, pregame engine predictions for essentially the whole schedule. The earlier `54.35%` metric was **not a complete season-wide engine hit rate**.

The independent `engine_performance.build_engine_scorecard` now:
- Derives the 2026 regular-season game schedule from the canonical archived `winner` game IDs; it never merges preseason fixtures sharing a numbered week.
- For each game, chooses exactly the latest core forecast whose forecast `created_at` and feature `observed_at` are both pregame using the authoritative New York timezone kickoff logic; additionally rejects adaptive model versions that did not exist when generated.
- Scores against the latest stored verified final settlement. A missing forecast remains a visible missing item; a not-yet-final game remains pending. Counts one game once.
- Explicitly separates engine forecast accuracy from time-valid *published-pick* outcomes, market paper selections, parlays and verified real wagers.
- Gives the operator dashboard an expandable per-game ledger for every week with exact forecasts and final scores.

| Week | Verified engine pregame forecasts | Wins | Losses | Ties | Pending | Missing |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 16/16 | 11 | 5 | 0 | 0 | 0 |
| 2 | 16/16 | 10 | 6 | 0 | 0 | 0 |
| 3 | 15/16 | 9 | 6 | 0 | 0 | 1 |
| 4 | 16/16 | 11 | 5 | 0 | 0 | 0 |
| 5 | 15/15 | 11 | 3 | 1 | 0 | 0 |
| 6 | 14/14 | 3 | 10 | 0 | 1 | 0 |
| **TOTAL** | **92/93** | **55** | **35** | **1** | **1** | **1** |

**55 / (55+35) = 61.11% on 90 decided games.** Week 3 Atlanta at Green Bay (`2026_03_ATL_GB`) lacks any qualifying archived pregame core forecast. Never manufacture it. These are archived core predictions and are not proof of contemporaneous publication or actual placed betting tickets.

**Distinct valid-published-pick result remains 25 wins, 21 losses, 1 push, 1 pending** across verified game-winner publications; it is kept as a separate visible metric. The original mixed-category archive remains preserved as supporting forensic evidence.

Verification: 240 automated tests passed, including 3 new core-forecast provenance/coverage tests plus 1 new end-to-end publication-schema test. The manual learning service successfully materialized the revised current-performance.json with all six weekly results. Both operator `8900` and full public `8901` APIs returned 55W/35L and correct source metadata after control-service restart. Headless Chromium at the operator URL verified rendered DOM for Week 1 `ENGINE: 11 W / 5 L`, Week 3 `ENGINE: 9 W / 6 L`, Week 6 `ENGINE: 3 W / 10 L`, overall `61.11%`, per-game expansion and missing record. `LIVE_RELEASE.sha256` now verifies 51 live files, preserved before-rotation originals in dated host archive.

Independent live model calibration and sportsbook-verifiable profitability are still unproven. The engine's Week 6 3/13 outcome remains poor and has not been hidden or reclassified.
