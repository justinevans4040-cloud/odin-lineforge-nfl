# ODIN LINEFORGE: Hostile Production Audit (2026-10-07)

## Authority and methodology
Only source on Ichabod was modified after a full application snapshot and consistent 5.59 GB SQLite backup. Inspected SQLite schema, scheduled services, code-to-production integrity, historical and live forecast provenance, betting markets, evaluation semantics, model promotion gates, score-feed coverage, odds time boundaries, and immutable report archives. Relevant installed Data Analytics data-quality and validation skills informed checks. Evidence: local QA logs and hashes in `~/.local/share/odin-lineforge-nfl/archives/ODIN_HOSTILE_AUDIT_20261007`.

## Critical defects found and corrected
1. Archived-pick totals deduped by game/category instead of distinct `(game, market, side, line, parlay legs)`. Multiple distinct totals in one game could disappear from win/loss reporting. Preserved unique positions, without counting duplicate bookmaker quotes repeatedly.
2. A parlay with a **known losing leg and a different unfinished leg** incorrectly remained PENDING. A known losing leg now forces LOSS immediately.
3. Betting calibrator used a per-pick chronological 70/30 split, potentially training on outcomes from the same football week as validation. Training and holdout are now **whole-week disjoint**, with a multiweek holdout and sample-size gates.
4. Final-score coverage previously checked only records actually present in the fetched feed. If a partial feed omitted completed games, learning would proceed silently. Health now independently checks all scheduled completed REG games in the requested 2026 season/weeks against the retrieved final-score set, then verifies corresponding settlements.
5. Season/week report content could attribute a pick for a different game week to the report's week. Rejected mismatched registered-season/week events.
6. Game-resolution fallback could mix REG and PRE if opponents and numbered week matched. It now honors canonical phase metadata and provider phase.
7. Market quote sanity accepted invalid American odds between -99 and +99 and quotes from implausibly far in advance; now rejects invalid prices and out-of-window/future relative-to-forecast quotes.
8. Published parlay display stated 'validated calibrated probability' even when NO category-specific calibration was activated. That copy now accurately says 'NOT YET CALIBRATED'; parlays are visibly marked model-only with unverified executable bookmaker odds.
9. Adaptive challenger could displace an existing live model because a retrospective replay beat CORE 0.3, without any evidence gathered after incumbent activation. New challenger promotion needs at least 12 actual 2026+ settled games forecast **pregame** by the incumbent since its activation. Existing CORE 0.3 and active model were not overwritten to install this safeguard.

## Independent proof
- Baseline live tests: 145 passing.
- Hostile staging tests: 153 passing, including five+ regression assertions on market chronology, multi-line position accounting, source truncation, parlay partial loss, game-phase collision, and future-game promotion proof.
- Tested against a consistent 5.59 GB snapshot of real production data. Score coverage 64/64, zero unresolved scheduled completed REG games. Synthetic archive ledger shows 33 wins, 23 losses, 39 post-kickoff exclusions and 106 pending after the newly published Week 5 report. The full tally counts different categories separately, not actual placed bets.
- Betting calibration remains unactivated: current legitimate pregame samples are 4 h2h, 4 spread, 3 total, and 2 per parlay length. These are below the sample and independent-week gates.

## Remaining intrinsic risks, not disguised as completed functionality
- Historical 2020-2025 forecasts were reconstructed in 2026; their labeled kickoff-time feature snapshots are **replay timestamps**, not externally proven as-of pregame timestamps. The replay filters play-by-play by earlier weeks, but historical injuries and environmental context may contain hindsight. Do not market retrospective walk-forward validation as a fully independent live track record. Forward promotion guard added.
- Model parlay product probabilities still use an independence approximation. No demonstrated sportsbook-specific combined parlay price or true same-game correlation model. Reports now label that boundary.
- Observed hypothetical category returns are not proof of executed bet availability, real wagers, withdrawals, or long-term profitability. The system still requires accumulating genuinely forward, validated sample outcomes.
- Third-party odds and context feeds, source integrity, availability and regional sportsbook access remain external dependencies. Optional Ollama enrichment may fail and relies on safe fallback.

## Rollback and deployment record
Full source and database before this audit: `app_BEFORE/` and `odin_nfl_BEFORE.sqlite3`. Staged changes: `app_STAGING/`. Production deployment manifest records SHA-256 before/after each touched file and the exact final test results. Never overwrite the live source with an older GitHub branch.

**Verdict:** Material logic holes repaired; operational integrity notably stronger, but zero-risk / guaranteed-profit claims are not supported.

## Follow-up hostile coverage check
The provider's top-level `weeks` list can itself omit previously played weeks. Removed the dependency on that list and independently checked every elapsed registered REG game for the declared season. A dedicated malicious-week-list regression was added. The staged suite now passes **154/154** tests.

