# ODIN: 10-Minute Live Odds Refresh Repair (2026-10-08)

## Root cause and observed failure
The full ODIN 250,000-simulations-per-game forecast and 500,000-season projection is scheduled by `odin-nfl-cycle.timer` at 07:00, 10:00, 13:00, 16:00, 19:00, 22:00 Pacific. The 13:00 run fetched the odds at 13:01:55 and took approximately 8m 46s overall. Consequently, the browser legitimately showed those same captured prices 124 minutes later. Replacing this with a disclaimer was not a fix.

## Implemented repair
- NEW separate systemd timer `odin-nfl-odds-refresh.timer` runs every ten minutes, on :05, :15, :25, :35, :45, :55, independently of the computationally expensive complete forecast.
- `app/scripts/refresh-live-odds.sh` sources the existing secure ODIN environment loader and runs `app/scripts/refresh-live-odds.py` on Ichabod. It uses the **same four original price feed sources**, preserving schedules and source manifest evidence.
- Price refresh acquires the existing ODIN cycle lock (nonblocking), so it cannot race a full forecast. At the end of a normal ODIN cycle, the new script is also called with `--from-existing --within-cycle` so freshly completed forecasts have the corresponding new quote overlay immediately.
- Price matching requires *exact* game, bookmaker, market type, betting side, and numerical handicap/total line. Repriced positions use only the ORIGINAL stored ODIN fair win/push probability and its original `american_to_decimal`, `american_to_probability`, `remove_vig`, and `publication_honesty_gate` functions. No new model predictions, simulations, adjustments to learning weights, or probabilistic algorithms were introduced.
- Prices fetched/observed more than **15 minutes** earlier are rejected. Odds moving to a different spread/total line are not combined with the old line's forecast probability. Bets whose new market price no longer supports a positive publishable EV, or whose exact quote has disappeared, are omitted, not carried forward under old odds.
- The new timestamped SHA-256 bound `current-live-markets.json` overlay is entirely separate from and does not mutate the immutable weekly reports, 250k-draw model forecasts, 500k-season projection, settlement data or database.
- The operator dashboard only publishes fresh overlay picks if overlay age <= 15 minutes and its original report SHA-256, model version and week still match the live forecast. Otherwise it displays model-only winner predictions without any old market prices. Public read-only mirrors the same sanitized live values. The existing 'Odds captured' area shows current source observation time.
- Removed the unrequested large brown warning card, without redesigning anything else.

## Production verification
- A staging fetch succeeded with all 15 games, 360 bookmaker listings across four sources.
- First production ten-minute fetch completed successfully in 1m22s on 2026-10-08 at **15:19:35 PDT**, with four successful sources, 15 matched games, **345** total book observations, avg 23/game.
- Exactly **32 of 35 previously published market selections** still matched an observed exact line/book and ODIN's positive-EV publication gate; three were excluded.
- HTTP 200 from operator `http://100.77.131.28:8900/api/status` and readonly mirror `http://127.0.0.1:8901/api/status` verified **47** current selections (15 model game-winners + 32 freshly repriced market positions), 5 model parlays, matching report/model fingerprints.
- Crosschecked EVERY live displayed price and EV against the new signed market artifact. Verified the original Super Bowl model predictions and learning version were untouched.
- The pre-existing model-only report is never discarded; a failed 10-minute fetch makes market quotes expire rather than showing unsubstantiated current pricing.

## Trust boundaries
A successful public odds-feed retrieval proves what the provider returned at that time, not that a bettor can execute that bet at that price. Sources labeled `retrieved_at` do not expose the bookmaker's original odds-change timestamp. Real stake limits, eligibility, market suspensions, or execution/acceptance require a direct sportsbook check. A matched and recent external quote must never be marketed as guaranteed execution or profit.

## Preservation
Unmodified source before deployment, staged implementation, unit tests, and SHA-256 manifest at:
`~/.local/share/odin-lineforge-nfl/archives/ODIN_LIVE_ODDS_REFRESH_20261008/`

Full simulation cadence, trained ODIN model weights, Super Bowl projection engine, Titan and AetherMesh are unchanged.
