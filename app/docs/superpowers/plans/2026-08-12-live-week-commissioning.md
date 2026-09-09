# ODIN NFL Live-Week Commissioning Implementation Plan

**Goal:** Turn V1 from deterministic commissioning fixtures into a live free-data weekly runner ready for 2026 preseason and regular-season slates.

**Architecture:** Keep CORE market-free. Normalize nflverse schedule/PBP/injury data into time-safe team states and game context, archive source snapshots, enrich context with game-time weather/news, freeze forecasts, then optionally attach free sportsbook quotes and generate 2–6 leg parlays. Preseason games receive explicit higher uncertainty rather than being treated as regular season.

**Tech Stack:** Python 3.11+, sqlite3, nflreadpy/polars optional data extra, standard-library HTTP clients, NWS/Open-Meteo/GDELT/The Odds API adapters.

## Global constraints
- No sportsbook fields in CORE features.
- Every scheduled game gets a forecast even with missing odds/weather/news.
- Missing context is flagged, never silently fabricated.
- Preseason is a distinct phase with higher predictive uncertainty.
- All fetched source observations are hashed/archived.
- Live runner must be testable with fixture/fake clients and no network.

### Task 1: nflverse normalization and historical team-state builder
- Normalize schedule rows for PRE/REG/POST and target week.
- Compute rolling market-free TeamState objects from historical PBP.
- Extend NflverseLoader with injuries/depth charts/participation/team stats.
- Tests first.

### Task 2: game-time context and preseason uncertainty
- Select nearest weather hour to kickoff and normalize precipitation probability.
- Build GameContext from schedule metadata, injury rows and weather.
- Add simulation variance multiplier for preseason/uncertain starter usage.
- Tests first.

### Task 3: source archive and live-week orchestration
- Add source_snapshots and game_metadata tables without breaking V1 tables.
- Archive normalized source observations by hash.
- LiveWeekRunner dependency-injected for fixture tests.
- Freeze CORE before reading odds client.
- Tests first.

### Task 4: CLI and Windows operator launcher
- `live-week --season 2026 --season-type PRE --week 1`.
- Run without odds key: forecasts/audits still generated; market/parlays marked unavailable.
- Run with ODDS_API_KEY: attach h2h/spreads/totals and emit 2–6 leg parlays.
- Add one-copy/paste PowerShell installer/runner.
- Tests first.

### Task 5: verification and package
- Full pytest suite.
- compileall.
- secret scan.
- fixture live-week end-to-end run.
- package verified tree.
