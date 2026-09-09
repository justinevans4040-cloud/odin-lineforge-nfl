# ODIN LINEFORGE NFL V1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a working headless NFL handicapping engine that independently forecasts every game, freezes and audits the math, separately compares current market prices, settles every forecast for learning, and emits weekly 2–6 leg parlays.

**Architecture:** Extend the recovered ODIN MLB shadow-engine principles into a clean NFL package with strict separation between market-free CORE forecasts and post-freeze MARKET pricing. Store immutable source/feature/forecast/decision/settlement records in SQLite and make every displayed number reconstructable from an audit payload.

**Tech Stack:** Python 3.11+, standard library SQLite/HTTP/JSON/dataclasses; optional `nflreadpy`, `polars`, `scikit-learn` installed through `pyproject.toml`; pytest for tests.

## Global Constraints

- Every scheduled NFL game gets a prediction, even when no wager is recommended.
- Sportsbook lines/prices/public picks are forbidden from ODIN CORE feature inputs.
- Market comparison runs only after the CORE forecast is frozen.
- Every prediction, parlay, settlement, and learning diagnostic is auditable.
- Every settled game enters forecast evaluation whether or not it entered the bet ledger.
- Champion/challenger learning may not silently mutate production weights from one result.
- Weekly output always includes 2-, 3-, 4-, 5-, and 6-leg parlay candidates with honest quality labels.
- Prefer free/public data and archive every point-in-time observation.
- No graphical UI and no automated wager placement in V1.

---

## File map

- `pyproject.toml` — package metadata, optional modeling/data dependencies, CLI entry point.
- `src/odin_nfl/config.py` — paths, thresholds, source settings, environment-variable credentials.
- `src/odin_nfl/domain.py` — canonical dataclasses and probability/odds math.
- `src/odin_nfl/db.py` — SQLite lifecycle and transactions.
- `src/odin_nfl/schema.sql` — immutable/raw/core/market/parlay/settlement/audit tables.
- `src/odin_nfl/sources/base.py` — source observation contracts and provenance.
- `src/odin_nfl/sources/odds_api.py` — free The Odds API adapter.
- `src/odin_nfl/sources/weather.py` — NWS/Open-Meteo normalized weather boundary.
- `src/odin_nfl/sources/nflverse.py` — nflverse/nflreadpy historical ingest helpers.
- `src/odin_nfl/features.py` — market-free feature validation and vector assembly.
- `src/odin_nfl/models.py` — deterministic baseline football model and model artifact interface.
- `src/odin_nfl/simulation.py` — seeded score/margin/total Monte Carlo.
- `src/odin_nfl/core.py` — CORE forecast creation/freeze/leakage guard.
- `src/odin_nfl/market.py` — American odds, no-vig, edge, EV and straight-market ranking.
- `src/odin_nfl/parlays.py` — 2–6 leg combination scoring and correlation safeguards.
- `src/odin_nfl/settlement.py` — all-game forecast scoring and residual diagnostics.
- `src/odin_nfl/audit.py` — hash-chained machine and human-readable math audits.
- `src/odin_nfl/report.py` — weekly console/JSON report.
- `src/odin_nfl/cli.py` / `__main__.py` — local commands.
- `tests/` — focused unit/integration tests plus fixtures.

### Task 1: Foundation, domain math, and immutable storage

**Files:** create `pyproject.toml`, package init/config/domain/db/schema, `tests/test_domain.py`, `tests/test_db.py`.

**Interfaces:**
- `american_to_probability(price: int) -> float`
- `remove_vig(probabilities: Sequence[float]) -> list[float]`
- `expected_value(probability: float, american_price: int) -> float`
- `Database(path: Path)` with `migrate()`, `transaction()`, `one()`, `all()`.

- [ ] Write failing tests for positive/negative American odds, no-vig normalization, EV, schema migration, uniqueness, and foreign keys.
- [ ] Run targeted tests and confirm failure.
- [ ] Implement minimal math/domain/storage code and migration schema.
- [ ] Run targeted tests and confirm pass.
- [ ] Commit `feat: add nfl engine foundation`.

### Task 2: Market-free feature contracts and baseline CORE model

**Files:** create `features.py`, `models.py`, `simulation.py`, `core.py`, `tests/test_core.py`.

**Interfaces:**
- `FeatureSnapshot(game_id, observed_at, values, missing, sources)`.
- `validate_core_features(values: Mapping[str,float]) -> None` rejects market-prefixed/forbidden fields.
- `BaselineFootballModel.predict(features) -> StructuralPrediction` with expected home/away score, margin, total, win probability and component contributions.
- `simulate_score_distribution(prediction, simulations, seed) -> SimulationSummary`.
- `CoreForecaster.forecast(game, feature_snapshot, model) -> CoreForecast` persists frozen feature/model hashes and `market_used_in_core=False`.

- [ ] Write failing leakage, deterministic simulation, expected-score and freeze tests.
- [ ] Confirm failures.
- [ ] Implement minimal structural model using dynamic-strength/QB/context feature groups and seeded discrete score simulation.
- [ ] Confirm targeted tests pass.
- [ ] Commit `feat: add market-free core forecasting`.

### Task 3: Free data source registry and adapters

**Files:** create `sources/base.py`, `sources/odds_api.py`, `sources/weather.py`, `sources/nflverse.py`, fixtures and `tests/test_sources.py`.

**Interfaces:**
- `SourceObservation(source, observed_at, retrieved_at, payload_hash, payload)`.
- `OddsApiClient(api_key).fetch_nfl_odds(...) -> SourceObservation` reading key from `ODDS_API_KEY` when omitted.
- `normalize_odds_api(payload) -> list[MarketQuote]` for h2h/spreads/totals.
- `NwsWeatherClient` and `OpenMeteoWeatherClient` normalize game-time weather.
- `NflverseLoader` exposes schedules/PBP/team/player data loading methods without market fields.

- [ ] Write fixture-based adapter tests with no live-network dependency.
- [ ] Confirm failures.
- [ ] Implement adapters with provenance hashes, timeouts, user-agent, schema validation, quota-conscious parameters, and no secret persistence.
- [ ] Confirm pass.
- [ ] Commit `feat: add free nfl data adapters`.

### Task 4: Post-freeze market pricing and straight-bet decisions

**Files:** create `market.py`, `tests/test_market.py`.

**Interfaces:**
- `MarketQuote(game_id, market_type, selection, sportsbook, price_american, line, observed_at)`.
- `MarketEvaluator.evaluate(core_forecast, quotes) -> list[MarketDecision]`.
- Decisions include fair probability, no-vig market probability when both sides exist, edge, EV, tier, reason codes.

- [ ] Write failing tests proving market inputs cannot alter frozen CORE forecast, correct spread/total probability extraction, no-vig calculation, EV and pass/actionable tiers.
- [ ] Confirm failure.
- [ ] Implement post-freeze pricing/evaluation.
- [ ] Confirm pass.
- [ ] Commit `feat: add market comparison engine`.

### Task 5: Parlay Forge for 2–6 legs

**Files:** create `parlays.py`, `tests/test_parlays.py`.

**Interfaces:**
- `ParlayForge.generate(decisions, leg_counts=(2,3,4,5,6)) -> dict[int, ParlayTicket]`.
- `ParlayTicket` stores legs, joint probability, quoted/fair decimal price, estimated EV, dependence method, quality label, weakness flags.

- [ ] Write failing tests for every requested leg count, contradiction rejection, duplicate-game correlation flags, independent probability math, weak-slate fallback, and deterministic ranking.
- [ ] Confirm failure.
- [ ] Implement bounded combination search, exposure/correlation penalties, independent cross-game math, and explicit speculative/high-risk labels where quality is weak.
- [ ] Confirm pass.
- [ ] Commit `feat: add two-to-six-leg parlay forge`.

### Task 6: Audit, settlement, residual learning ledger

**Files:** create `audit.py`, `settlement.py`, `tests/test_settlement.py`, `tests/test_audit.py`.

**Interfaces:**
- `AuditWriter.record_forecast(...)`, `record_market_decision(...)`, `record_parlay(...)`, `verify_chain()`.
- `SettlementEngine.settle_game(game_id, actual_home, actual_away, closing_quotes=None)` evaluates all forecasts for the game, not just bets.
- Evaluation stores binary correctness, margin/total error, Brier component, log loss, component residual diagnostics, and learning hypotheses.

- [ ] Write failing tests that a no-bet game is still evaluated, append-only settlement works, audit chain detects tampering, and human math audit contains component contributions and leakage assertion.
- [ ] Confirm failure.
- [ ] Implement audit/settlement/residual code.
- [ ] Confirm pass.
- [ ] Commit `feat: add full-game learning and math audits`.

### Task 7: Weekly report and operator CLI

**Files:** create `report.py`, `cli.py`, `__main__.py`, `tests/test_report.py`, `tests/test_cli.py`, sample fixtures.

**Interfaces:**
- `build_weekly_report(week, forecasts, decisions, parlays) -> WeeklyReport`.
- CLI commands: `migrate`, `demo-week`, `audit GAME_ID`, `report WEEK`, `doctor`.
- JSON plus readable console format.

- [ ] Write failing report tests requiring every game, ranked straight picks, avoid/no-bet games and all 2–6 parlay sections.
- [ ] Confirm failure.
- [ ] Implement report and CLI.
- [ ] Confirm pass.
- [ ] Commit `feat: add weekly operator output`.

### Task 8: End-to-end demo, documentation, and verification

**Files:** create `README.md`, `examples/demo_week.json`, `tests/test_end_to_end.py`.

**Interfaces:** run `python -m odin_nfl --root <path> demo-week` to ingest deterministic sample game/features/quotes, freeze CORE, evaluate market, generate parlays, settle sample outcomes, and print audits.

- [ ] Write failing end-to-end test covering migrate → forecasts for every game → post-freeze market evaluation → 2–6 parlays → settlement of all games → audit verification.
- [ ] Confirm failure.
- [ ] Implement demo orchestration and operator documentation, including environment variables for free API credentials and source registry notes.
- [ ] Run full test suite.
- [ ] Run demo and audit verification.
- [ ] Commit `test: verify odin nfl v1 end to end`.
