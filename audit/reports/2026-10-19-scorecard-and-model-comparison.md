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
