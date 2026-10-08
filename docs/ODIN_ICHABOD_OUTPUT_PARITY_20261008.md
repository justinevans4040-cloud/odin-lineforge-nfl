# ODIN LINEFORGE: Ichabod Publication and Display Parity (2026-10-08)

## Authority
The authoritative calculation path is Ichabod's `app/src/odin_nfl`, database `data/data/odin_nfl.sqlite3`, and guarded publication `data/data/reports/current-published.json`. The Tailscale operator dashboard at `100.77.131.28:8900`, readonly public mirror at `127.0.0.1:8901`, legacy mobile summary, and Vizio mirrors are presentation consumers, not alternative prediction engines.

## Defects repaired
- Removed fixed HTML "500,000 full-season simulations", prewritten championship predictions, team rankings, and percentages which were not live engine publications. Replaced with active model fingerprint, report SHA-256, learning state, odds timestamp, and engine provenance.
- Fixed previously hidden +EV underdogs: operator previously filtered bookmaker positions with less than 50% probability despite positive expected value. It now publishes all selections already chosen by engine's pregame market logic.
- Operator and readonly mirror now expose identical report and model fingerprints, game and betting selections, parlay odds, and engine-grade win/loss ledger. Readonly mirror redacts private full model version, sportsbook IDs and betting metadata.
- The control app verifies the active model version in the authoritative SQLite database. Until a refreshed report matches, it returns `ok=false` and **no stale picks**. Browser clears picks on disconnection/version mismatch; refreshes every 60 seconds, on focus, and on tab return even with a parlay selected.
- Custom parlay calculations use the existing canonical `odin_nfl.custom_parlay` simulation engine, restricted to the published forecast model, timestamp, exact market selection and spread/total line. Responses are keyed by report content hash, never by an unrelated later forecast. Same-game correlation comes from joint Monte Carlo simulations; cross-game joint probabilities remain an unvalidated independence assumption. Quoted prices are ODIN theoretical estimates, not executable bookmaker offers.
- The canonical engine grading CLI now writes atomic `data/data/reports/current-performance.json` with category win/loss/push statistics, percentages and validation state. The web merely displays these fields and does not independently calculate predictive results.
- The legacy phone/Vizio renderer now derives all 49 current selections (15 model winners, 34 bookmaker-qualified lines), all five 2–6-leg model parlays, active model/version fingerprint and publication SHA-256 from the same JSON. Guarded publication pointer and active model validation prevent stale output. Offline model-only mode remains supported; only actual published selections are shown.
- Browser payoff calculations are simple arithmetic applied to published ODIN odds, not separate predicted probabilities or alternative pick selection.

## Production evidence
At the final verified Week 5 publication:
- Active source model: `nfl-core-baseline-0.3+adaptive-factors-20261008T062446411663Z`; public ID `8fc1f3c15ef3`, published report ID `0276d858edf8`.
- 15 games modeled, 250,000 Monte Carlo draws per game, 49 published singles and five parlay combinations. Operator and public `/api/status` yielded HTTP 200, matching fingerprints/counts, with server `Cache-Control: no-store`.
- Canonical pregame grading ledger: 33 W, 23 L, 58.93% win percentage over eligible recorded category selections. 39 archived late picks excluded; pending positions not counted as losses. Categories are intentionally scored separately, so these are not 56 unique games or bets placed.
- Betting-specific calibration is **NOT ACTIVE**: insufficient verified pregame samples; status is shown as such.
- Identical operator/public `/api/odin-parlay` two-leg test: joint probability `0.268471136464`, identical report hash, `ODIN_SIMULATION_ESTIMATE_NOT_SPORTSBOOK`. Public security redaction verified.
- Engine suite: 157 passed after renderer parity patch (prior 156 passed); controller suite: 25 passed. Live services `odin-nfl-control.service`, `odin-nfl-public.service`, and scheduled cycle/learning timers active when checked. Rendered mobile file matched Vizio output content byte-for-byte.
- Authoritative live backups, immutable pre-change source, SHA-256 file manifests and test staging:
  `~/.local/share/odin-lineforge-nfl/archives/ODIN_UI_ENGINE_PARITY_20261008/`.

## Boundaries
Forward model improvement and long-run profitability are not guaranteed by historical replay or by software correctness. Model parlay odds do not imply sportsbook acceptance. A browser-local payout calculator is not a separate ODIN probability engine. Do not overwrite the verified live source with an older GitHub tree; compare before any deployment.
