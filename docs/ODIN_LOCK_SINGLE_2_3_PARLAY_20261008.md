# ODIN LOCK PICKS: Engine-Owned Single, Two-Leg, Three-Leg

## Exact approved scope

Add one user-facing "LOCK PICKS" section to the existing ODIN app with three selections: Lock Single, Lock 2-Pick Parlay, and Lock 3-Pick Parlay. Existing three-hour engine timer, manual RUN NFL ENGINE button, learning system, data sources, forecast math, and other interface sections remain unchanged. No new timers, APIs, market refreshes, or alternative algorithms.

## Engine-authoritative selection

ODIN produces these recommendations in `app/src/odin_nfl/report.py`, using `odin_nfl.lock_picks.select_lock_picks`, then serializes them into the same immutable, signed weekly report as every other model prediction.

- **Lock Single**: highest-ranked **STRONG MODEL PICK** already selected by ODIN, with model win probability at or above its existing 62% strong-confidence threshold. This is ODIN's existing distinction, not a new score or handpicked team.
- **Lock 2-Pick Parlay**: exactly ODIN's *already published* 2-leg combination, but displayed in the Lock section only if both legs carry that same strong-confidence classification, are in distinct games and are still pregame at report generation.
- **Lock 3-Pick Parlay**: likewise only ODIN's already published 3-leg combination, provided all three legs are strong and pregame.
- Both parlay probabilities, push chances and quoted "ODIN ODDS" are copied **verbatim** from ODIN's existing `parlays['2']` and `parlays['3']` publications. There is **no new parlay math**, no independent price calculation, and no user-interface-side pick selection. Weak, contradictory, obsolete or nonmatching tickets are omitted rather than replaced or reconstructed.
- ODIN's control/API layer reads the published Lock section, checks selection ID, model winner, confidence, probability and kickoff time, and withholds individual or combined locks once games begin or the active model version changes.
- ODIN's public read-only mirror gets the same safe model-generated projections without any new write authority.

## Important interpretation

**LOCK = ODIN's highest existing confidence tier, not a sure thing.** The published cross-game parlay probability currently uses `unverified_independence_product`; it is an estimate and must not be advertised as a validated correlated joint probability, a quoted sportsbook offer or a profit guarantee. There are no new bankroll commitments or placed bets.

## Verification

The engine module has unit tests for stronger/weaker model tiers, report chronology, original-parlay identity, kickoff zone conversion, and refusal to invent altered tickets. The full staged engine suite passed **165 tests**, and staged dashboard/public contract passed **32 tests**. Updated application files are deployed only after checksum verification against preserved prechange copies at `~/.local/share/odin-lineforge-nfl/archives/ODIN_LOCK_PICKS_20261008`.

New locks refresh from the same canonical ODIN engine output on ordinary three-hour cycles and when the existing RUN NFL ENGINE button is used. No additional schedule was introduced.

## Initial publication from an existing signed ODIN report

The additional manual ODIN cycle on October 8, 2026 ran the existing four-source odds collection and simulations but **correctly refused to publish a new full report** because its existing news integrity gate failed on `news_matchup_attribution` and `news_source_loaded`. No confidence checks were weakened or bypassed, and the failed run did not replace the last good signed weekly forecast.

To deliver the requested locks immediately, the canonical ODIN `select_lock_picks` function was applied to the **existing valid Week 5 report**, dated 2026-10-08T23:08:38Z, which already contained the three strongest model predictions and original ODIN 2/3-leg parlay math. Its derived lock snapshot was atomically published as `data/data/reports/current-lock-picks.json`, bound to the existing weekly report's **full SHA-256**, model version, original report timestamp and week. The control app reads this snapshot only if all four identifiers match the current report; the normal full-engine forecast continues to publish locks embedded in subsequent reports. All locks are refused after each game's kickoff.

Production checks confirmed both operator and public APIs are HTTP 200 with identical model/report signatures, all 1+2+3 selected picks, and exact probabilities and odds equal to the original ODIN model publications. Current example: single **NE 71.416%**; 2-leg **NE + NYJ**, joint **46.29613616%** and ODIN-estimated **+107**; 3-leg **NE + NYJ + HOU**, joint **29.11082523%** and ODIN-estimated **+229**. As always, these are model estimates, not executable sportsbook ticket odds or guarantees. **33 dashboard tests passed** after signed-bootstrap extension; original three-hour engine and learning timers remain active, and the unauthorized 10-minute odds timer remains absent.
