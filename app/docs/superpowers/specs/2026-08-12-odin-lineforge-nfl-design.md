# ODIN LINEFORGE NFL — Design Specification

Date: 2026-08-12
Status: Approved in conversation; implementation authorized by user (“make it happen”).

## Goal

Build a headless NFL handicapping engine for the 2026 season that makes original, auditable mathematical predictions for every game, learns from every settled game, compares its independent forecast to sportsbook prices only after the forecast is frozen, and emits weekly straight-bet rankings plus 2-, 3-, 4-, 5-, and 6-leg parlay candidates.

## Non-negotiable rules

1. Every scheduled NFL game gets a prediction, even when ODIN recommends no wager.
2. ODIN CORE must not use sportsbook lines, prices, public picks, or consensus as predictive features.
3. Market data is attached only after the CORE forecast is frozen and is used for price/edge/EV comparison.
4. Every prediction and market decision must be reproducible from an immutable audit record.
5. Every settled game contributes to postgame diagnostics and challenger training, regardless of whether it was wager-eligible.
6. Adaptive learning uses champion/challenger promotion gates; one game cannot silently rewrite production weights.
7. The weekly report always includes best available 2-, 3-, 4-, 5-, and 6-leg parlays, with explicit quality/risk labels even when the slate is weak.
8. Prefer free/public data. Archive all point-in-time observations so ODIN builds its own history.

## Architecture options considered

### A. Market-first residual model
Use the sportsbook consensus as the primary prior and predict residuals to it.

- Advantage: often strong short-term predictive baseline.
- Disadvantage: violates the requirement that ODIN produce an original independent handicap.
- Decision: rejected as the primary model. Retained only as an optional diagnostic/challenger family.

### B. Single monolithic machine-learning model
Feed every football, weather, injury, news, and market feature into one model.

- Advantage: simple serving path.
- Disadvantage: poor auditability, easy market leakage, fragile under data drift, hard to distinguish stable football effects from transient signals.
- Decision: rejected.

### C. Dual-channel ODIN design — selected
Build a market-free CORE forecast, freeze it, then run a separate MARKET comparison/decision layer. Learn through structural models, simulation, residual diagnostics, and gated challengers.

- Advantage: satisfies originality and auditability, isolates leakage, supports continual improvement.
- Disadvantage: more components and stricter data contracts.
- Decision: selected.

## System components

### 1. Source registry and raw archive
Adapters normalize free/public sources into immutable snapshots with provenance, retrieval time, source event time, content hash, schema version, and confidence/missingness flags.

Initial source families:
- nflverse/nflreadpy: schedules, play-by-play, rosters, player/team stats, snap counts, participation, NGS, FTN charting, QBR, officials, injuries where available.
- NFL official public data/pages: schedules, results, injury reports, game status.
- Weather: NWS/weather.gov for US venues; NOAA historical data; Open-Meteo fallback/international support.
- Odds: The Odds API free tier plus additional free providers where credentials/terms permit. All sportsbook observations are de-duplicated by underlying book/market/line/price/time.
- News: structured article/claim ingestion from free news endpoints and public sources. Duplicate syndications collapse to one underlying claim where identifiable.

### 2. Canonical identity layer
Maintain stable IDs for games, teams, players, venues, sportsbooks, markets, and source claims. Reject ambiguous joins rather than silently guessing.

### 3. Time-safe feature store
Produce pregame feature snapshots using only information available at the decision cutoff.

Feature families include:
- long- and short-window team strength
- offense/defense/special-teams ratings
- EPA/play, success rate, explosiveness, drive efficiency
- QB quality, pressure response, mobility, replacement delta
- skill-player usage and availability
- OL/DL pressure and protection proxies
- injuries and expected snap loss
- turnover expectation/regression
- pace and game-script tendencies
- red-zone, third/fourth-down, field-position efficiency
- coaching aggressiveness and tendencies
- rest, travel, time-zone, home field
- venue roof, surface, altitude
- weather and weather interactions
- formation, coverage, personnel and charting features when available
- player/context interaction features such as turf, roof, weather, pressure, coverage, rest, and opponent archetype
- structured news evidence with confidence and timestamp, never raw article popularity

### 4. ODIN CORE models
Market-free model family that outputs distributions, not only winners.

Initial stack:
- dynamic Elo/team-strength baseline
- logistic moneyline baseline
- margin and total regressions
- empirical/discrete residual distributions for NFL key-number behavior
- Monte Carlo score/game simulation
- later challenger: gradient-boosted residual model over structural forecasts

Outputs for every game:
- home/away win probability
- expected home/away score
- expected margin and total
- fair spread and fair total
- probability of covering arbitrary spread
- probability of over/under arbitrary total
- uncertainty/confidence intervals
- model/component disagreement

### 5. Forecast freeze and leakage guard
Before any sportsbook data is read by the pricing layer, persist the CORE forecast and its feature hash. The audit stores `market_used_in_core = false`. Automated tests fail if market feature names or market-derived values reach CORE model inputs.

### 6. MARKET comparison layer
After freeze:
- normalize current sportsbook moneyline/spread/total
- compute no-vig implied probabilities
- compare quoted line-price pairs to ODIN fair probabilities/distributions
- calculate model-market edge, expected value, price quality, and line movement diagnostics
- label straight markets as actionable/value lean/watchlist/pass/no edge/source dark

Market data does not retroactively alter the frozen CORE forecast.

### 7. Parlay Forge
For every weekly slate, generate best 2-, 3-, 4-, 5-, and 6-leg tickets.

Selection logic:
- candidate legs come from valid priced markets
- score marginal model probability, price EV, uncertainty and exposure
- de-duplicate effectively identical legs
- reject contradictions
- penalize/reject unmodeled correlation
- cross-game legs may use product approximation only when independence diagnostics pass
- same-game/correlated legs require direct joint simulation or a dependence model
- always emit one ticket per requested leg count, but label weak constructions as speculative/high risk rather than pretending confidence

Each ticket stores:
- legs
- marginal probabilities
- joint ODIN probability
- quoted combined price if available
- fair price
- EV
- correlation/dependence method
- simulation count/error when simulated
- quality grade and weakness flags

### 8. Forecast ledger vs bet ledger
Two permanent ledgers:

**Forecast ledger**
- every game
- every pregame probability/distribution
- always settled and scored
- used for calibration and model learning

**Bet ledger**
- only price-qualified decisions and parlays
- tracks quoted line/price, edge, EV, CLV, result, P/L and exposure

This prevents no-bet games from disappearing from model learning.

### 9. Postgame learning loop
After settlement:
- compare expected vs actual score, margin, total and binary outcomes
- calculate Brier/log loss, calibration residuals and distribution errors
- decompose residual diagnostics by feature families/interactions
- record hypotheses such as under/over-weighted conditions
- train challenger models on time-ordered data
- use walk-forward validation and promotion gates
- production champion changes only when a challenger demonstrates durable out-of-sample improvement

### 10. Math audit
Every prediction gets a human-readable audit and machine audit record containing:
- source snapshot IDs/hashes and cutoff
- raw and transformed features
- missing/imputed fields
- model/version and component weights
- feature/component contributions where supported
- simulation seed/count and distributions
- raw/calibrated probabilities
- expected scores/margin/total
- uncertainty
- market leakage assertion
- market snapshot and no-vig math (post-freeze)
- straight-bet decision and reason codes
- parlay membership/dependence math
- actual result, prediction errors, CLV and postgame diagnostics

### 11. Operator output
No full UI in v1. Provide a local CLI/console report with:
- full weekly slate and ODIN forecast for every game
- ranked straight bets
- best 2-leg parlay
- best 3-leg parlay
- best 4-leg parlay
- best 5-leg parlay
- best 6-leg parlay
- avoid/no-bet games
- per-game command to print full math audit
- JSON output for later UI integration

## Storage

Use SQLite WAL initially to stay compatible with the recovered MLB scaffold. Core tables include raw snapshots, canonical entities, feature snapshots, model registry, forecasts, market observations, decisions, parlays, settlements, evaluations, residual diagnostics, jobs, and hash-chained audits.

## Error handling

- Fail closed on ambiguous game/player identity.
- Mark source-dark/missing features; do not fabricate values.
- Preserve missingness indicators for model use.
- Reject post-cutoff data from pregame feature snapshots.
- Quarantine malformed source payloads.
- Never allow missing odds to suppress a CORE prediction.
- Never allow sportsbook data to enter CORE feature snapshots.

## Testing strategy

- unit tests for odds conversion, no-vig, spreads/totals/pushes, feature cutoff, identity mapping, distribution settlement and parlay math
- leakage tests proving market fields cannot reach CORE
- deterministic simulation tests with fixed seeds
- contract tests for source adapters using recorded fixtures
- chronological walk-forward model tests
- audit reconstruction tests
- settlement tests ensuring every forecast receives an evaluation whether or not a bet existed
- parlay tests for 2–6 leg generation, contradictions, correlation flags and weak-slate behavior

## V1 success criteria

1. Load historical NFL games/PBP and produce time-safe game-level feature rows.
2. Produce a market-free forecast for every game in a test slate.
3. Freeze that forecast before market comparison.
4. Import free market quotes and calculate no-vig/edge/EV separately.
5. Settle every forecast and write evaluation/residual records.
6. Generate 2-, 3-, 4-, 5-, and 6-leg weekly parlay candidates.
7. Print a readable weekly report and per-game math audit.
8. Pass automated leakage, audit, settlement and parlay tests.

## Scope intentionally deferred

- graphical UI
- automated wager placement
- paid data feeds
- consumer account/billing features
- unsupported claims of guaranteed profitability
