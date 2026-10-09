# ODIN Statistical Calibration Safety Audit | October 9, 2026

**Authoritative system:** Ichabod, ODIN LINEFORGE. This corrects prior initial October 8 research-calibration activation. **Do not market historical replay outputs as proven real-money winning picks.**

## Why a second evidence gate was necessary

ODIN has 6,967 settled, source-provenanced historical *retrospective* replay games across 1999–2025. Forecast features were assembled from PBP preceding the target week. It computes winner, non-bookmaker research-grid spread/total probabilities and deterministic 2–6-leg model-only parlays. Historical sportsbook quotes, actual ticket acceptance, stake amounts, and settled cash profit were not recovered. Historical replay predictions were **generated in 2026**, after the games, and are not contemporaneous pregame publications.

On October 8, a training/holdout split (1999–2022 vs. 2023–2025) initially passed a **small average Brier improvement** threshold on 2/3/4-leg model parlays and deployed confidence slopes 0.55 / 0.75 / 0.95. However, an independent statistical audit grouped the held-out research results by actual calendar week, rather than treating dependent simulated outcomes as separate bets. Three-year holdout **54 week groups per parlay category** produced the following paired Brier error-gain evidence:

| Category | Held-out weeks | Average Brier gain | Conservative 95% lower gain | Robust winner |
| --- | ---: | ---: | ---: | --- |
| 2-leg model parlay | 54 | +0.0021663 | **−0.0051481** | baseline |
| 3-leg model parlay | 54 | +0.0021054 | **−0.0092610** | baseline |
| 4-leg model parlay | 54 | +0.0009394 | **−0.0016034** | baseline |

Each lower confidence bound crosses zero; none supports a reliable claim of incremental advantage. The historical 5/6-leg candidate regressions were already rejected. Historical h2h, spread and total adjustments likewise failed the improvement/uncertainty gate. **No category-specific calibration adjustment from this historical replay is now promoted solely on this research.**

A second independent chronological expanding-window study scored every year against candidate slopes fitted on only prior years (2005–2025). Approximate gain confidence bounds were `2-leg +.0004394, CI [−.002041,+.002814]`; `3-leg −.0001311, CI [−.005627,+.005176]`; `4-leg −.0006738, CI [−.002403,+.001277]`. The naive three-year Brier gains were therefore not stable across years either.

## Production resolution

- Added `_paired_week_confidence` to the historical source module. It groups all correlated market-grid research lines into one year-week observation, compares the baseline versus candidate on the same held-out weeks, and requires a strictly positive **lower confidence bound exceeding 0.0001**, in addition to the original support, chronological training separation and mean-Brier improvement gates. It is a deliberately conservative approximate paired-week normal interval, not a proof of independent betting profitability.
- Updated the historical policy trainer so newly disqualified historical coefficients are retired **without deleting history or displacing any future independently prospective-validated market policy**. The historical research evidence remains available and is re-evaluated on every learning cycle. Model CORE and active adaptive structural learning are preserved.
- Rehearsed the update on the preserved 5.8 GB SQLite online backup and confirmed previously activated historical 2/3/4-leg policies are retired. A second identical evaluation reuses the stored statistical fingerprint without reactivating invalid coefficients.
- Deployed the guarded historical policy to Ichabod and executed the live `grade-and-learn-bets` pipeline. It verified 6,967 retrospective replay games, stored all candidate metrics, marked validated research categories `[]`, and left `betting_policy_versions` with **zero** active **historical category** adjustments. It did not erase the 2026 pregame settlement ledger.
- Verified 176 staged unit/integration tests passing, including checks that 54 different held-out weeks count as 54 observations even when 7 thresholds per week are generated; a consistent, genuinely strong improvement can still pass.

## What ODIN does now

Historical research, the active adaptive football model, score simulations, sportsbook EV decisions, 2026 recorded pregame picks, verified final-game settlement, LOCK picks, 2–6-leg model parlays and the private/public view all share ODIN's live source. If the historical research does **not** justify replacing an existing category model, retaining baseline is the correct mathematical output. The 2026 prospective betting optimizer continues to learn only from genuinely eligible time-ordered pregame results and needs real offered sportsbook prices for any financial ROI analysis. Simulated model parlay odds are not executable offers.

**No change to the authorized three-hour forecast schedule or the operator's manual engine button. No added private/public dashboard panels.**

## Evidence rule

Before representing ODIN performance to professional bettors, require independently timestamped pregame predictions, verified scores, actual original sportsbook offers, unit-stake return calculations and a materially positive out-of-sample prospective result. A large research archive cannot manufacture nonexistent historical sportsbook tickets or certainty of future winners.
