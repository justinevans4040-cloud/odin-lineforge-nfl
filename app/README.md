# ODIN LINEFORGE NFL 1.0.1

ODIN LINEFORGE NFL is a headless, auditable NFL handicapping, learning, and parlay engine. It produces an original mathematical forecast for every game, freezes that forecast, and only then compares it with sportsbook prices.

## Core contract

1. **ODIN CORE is market-free.** Sportsbook lines, odds, consensus picks, public betting percentages, and market movement are forbidden CORE inputs.
2. **Every scheduled game gets a forecast.** A `NO BET` is still predicted, audited, settled, and used for learning.
3. **Market analysis is downstream.** Once CORE is frozen and hashed, the MARKET layer computes no-vig probabilities, edge, EV, and action/pass decisions.
4. **Learning is gated.** Results train challenger models; production changes require chronological out-of-sample improvement plus explicit promotion.
5. **Workers compute; the Ubuntu controller decides.** Distributed nodes can simulate frozen forecasts but cannot modify the authoritative database, audit ledger, model registry, or picks.
6. **No profitability claim.** The engine quantifies probability and uncertainty; it does not guarantee winning wagers.

## What ODIN uses

Implemented free/public data paths include:

- nflverse / nflreadpy: historical play-by-play, schedules, rosters, depth charts, snap counts, and related NFL data.
- Historical PBP-derived features: team strength, QB EPA, offense/defense EPA, success rate, explosive rate, pressure, red zone, turnover regression, pace, third/fourth down, early-down efficiency, field position, neutral pass rate, special teams, recent form, long-term form, turf sensitivity, and adverse-weather sensitivity.
- Current depth-chart/roster context plus prior-season OL snap continuity.
- NWS weather first, Open-Meteo fallback.
- GDELT news/context evidence for injuries, practice status, workload, personnel, and surface/weather context.
- The Odds API for current h2h/spreads/totals when `ODDS_API_KEY` is configured.
- Offline Odds-API-shaped JSON snapshots when no odds credential is available.
- Source snapshots archived with timestamps and hashes.

The source registry also records additional free/public sources that can be added without changing CORE interfaces.

### Current injury-feed limitation

The nflverse injury source does not provide current post-2024 injury data. ODIN therefore fails soft on that feed and uses current depth/roster/news evidence rather than treating an empty injury table as "everyone healthy."

## Ubuntu controller — recommended deployment

From the extracted ODIN directory on Ichabod Crane:

```bash
chmod +x Install-ODIN-Ubuntu.sh
./Install-ODIN-Ubuntu.sh
```

The installer creates:

- app: `~/.local/share/odin-lineforge-nfl/app`
- authoritative data/SQLite ledger: `~/.local/share/odin-lineforge-nfl/data`
- Python venv: `~/.local/share/odin-lineforge-nfl/venv`
- private config: `~/.config/odin-lineforge-nfl/odin.env`
- 30-minute live-cycle systemd timer
- weekly settlement/challenger-learning timer
- authenticated simulation-worker service bound to the Tailscale IPv4 address when available

Check it:

```bash
systemctl --user status odin-nfl-cycle.timer --no-pager
systemctl --user status odin-nfl-learning.timer --no-pager
systemctl --user status odin-nfl-worker.service --no-pager
journalctl --user -u odin-nfl-cycle.service -n 100 --no-pager
```

Run the controller immediately:

```bash
systemctl --user start odin-nfl-cycle.service
```

## Historical commissioning before the regular season

Replay prior seasons with point-in-time features, settle all forecasts, train the margin/total/win challenger, and print the model registry:

```bash
~/.local/share/odin-lineforge-nfl/app/scripts/odin-bootstrap-history.sh
```

Default history: `2022 2023 2024 2025`. The hardened bootstrap runs **one season at a time**, writes a timestamped log, prevents duplicate concurrent runs with a lock file, prints live progress, and wraps each season/training step in a watchdog timeout so a bad data pull cannot hang overnight with no output.

Override with environment values in `odin.env`, for example:

```bash
ODIN_HISTORY_SEASONS="2020 2021 2022 2023 2024 2025"
ODIN_HISTORY_SIMULATIONS=5000
ODIN_HISTORY_SEASON_TIMEOUT=120m
ODIN_HISTORY_TRAIN_TIMEOUT=60m
```

Live bootstrap logs land in:

```bash
~/.local/share/odin-lineforge-nfl/data/logs/history-bootstrap-*.log
```

If a run is interrupted, rerun the same command. Backfill is idempotent and skips existing baseline forecasts.

Historical replay never uses target-week or future plays to construct a target game's features. Structural training uses expanding walk-forward validation for margin MAE, total MAE, and Brier score. A candidate can become promotion-eligible, but promotion remains an explicit operator action.

Inspect candidates:

```bash
~/.local/share/odin-lineforge-nfl/venv/bin/python -m odin_nfl \
  --root ~/.local/share/odin-lineforge-nfl/data models
```

Promote only after review:

```bash
~/.local/share/odin-lineforge-nfl/venv/bin/python -m odin_nfl \
  --root ~/.local/share/odin-lineforge-nfl/data promote <MODEL_ID> --approved-by founder
```

## Automatic live week

Ubuntu defaults to `ODIN_WEEK=auto`. The controller identifies the active/upcoming week from the schedule and runs it automatically.

For the 2026 preseason, ODIN includes a complete 48-game seed because the main nflverse games file does not carry preseason games:

- `data/seed/2026-preseason-schedule.json` — PRE weeks 1–3, 48 games
- `data/seed/2026-PRE-week-1-schedule.json` — full 16-game Week 1 compatibility seed

Manual auto command:

```bash
python -m odin_nfl --root ./odin-data live-auto \
  --season 2026 --season-type PRE \
  --schedule-json ./data/seed/2026-preseason-schedule.json \
  --simulations 50000
```

Regular/postseason schedules are loaded from nflverse automatically.

## Preseason behavior

ODIN deliberately treats preseason as higher uncertainty:

- reduced home-field prior;
- wider score/margin distributions;
- high personnel uncertainty by default;
- current depth-chart QB/personnel context when available;
- every preseason forecast still enters the audit and learning ledger.

## Distributed simulation nodes

Ubuntu remains authoritative. Worker nodes receive only a frozen simulation job and return sample results. Requests and responses are authenticated with HMAC-SHA256 using `ODIN_WORKER_SECRET`.

### Termux worker

Copy/extract the ODIN package on the Android/Fire device, then set the controller-generated secret and start the worker:

```bash
export ODIN_WORKER_SECRET='<same secret as Ubuntu>'
chmod +x scripts/start-termux-worker.sh
./scripts/start-termux-worker.sh
```

The worker prefers its Tailscale IPv4 address and otherwise binds to localhost rather than exposing itself on every interface.

### Register workers on Ubuntu

Edit:

```bash
nano ~/.config/odin-lineforge-nfl/odin.env
```

Set, for example:

```bash
ODIN_WORKERS=http://100.x.x.x:8765,http://100.y.y.y:8765
```

Then:

```bash
systemctl --user restart odin-nfl-cycle.timer
systemctl --user start odin-nfl-cycle.service
```

If a worker fails during a run, its simulation partition falls back locally on the controller.

## Odds

CORE does not require odds. Without odds, ODIN still forecasts and audits every game.

For current market comparison set:

```bash
ODDS_API_KEY='<your free key>'
```

in `~/.config/odin-lineforge-nfl/odin.env`, or supply an offline current snapshot:

```bash
python -m odin_nfl --root ./odin-data live-week \
  --season 2026 --season-type PRE --week 1 \
  --schedule-json ./data/seed/2026-PRE-week-1-schedule.json \
  --odds-json ./current-odds.json
```

ODIN reconciles sportsbook team/event identities to canonical game IDs only **after** CORE forecasts are frozen.

## Weekly outputs

Each priced weekly run can produce:

- full-slate score projection;
- win probability;
- ODIN fair spread;
- ODIN fair total;
- ranked straight market opportunities;
- best 2-leg parlay;
- best 3-leg parlay;
- best 4-leg parlay;
- best 5-leg parlay;
- best 6-leg parlay;
- avoid/no-bet games;
- machine-readable JSON report.

Parlay construction rejects direct contradictions, prefers distinct-game legs when possible, and does not pretend correlated same-game legs are independent. If valid priced legs do not exist for a requested size, ODIN reports that instead of inventing a parlay.

## Audit

Status:

```bash
python -m odin_nfl --root ./odin-data status
```

Models:

```bash
python -m odin_nfl --root ./odin-data models
```

Forecast math audit:

```bash
python -m odin_nfl --root ./odin-data audit <FORECAST_ID>
```

The audit exposes:

- model and feature hashes;
- `MARKET USED IN CORE: FALSE`;
- expected score, margin, total, and win probability;
- source/missing-input record;
- normalized feature values actually entering the model;
- per-component mathematical contributions;
- deterministic simulation seed/count;
- append-only settlement/evaluation evidence.

The audit ledger is hash-chained and can be checked with:

```bash
python -m odin_nfl --root ./odin-data doctor
```

## Settlement and learning

Regular/postseason results can be reconciled automatically:

```bash
python -m odin_nfl --root ./odin-data settle-week --season 2026
```

Preseason results can be supplied as normalized JSON because the main nflverse games schedule omits preseason:

```bash
python -m odin_nfl --root ./odin-data settle-week --results-json ./preseason-results.json
```

Train the full structural challenger:

```bash
python -m odin_nfl --root ./odin-data train-structural --min-samples 200
```

Every settled forecast contributes evidence whether or not a wager was recommended.

## Windows fallback

The Windows launcher remains available:

```powershell
powershell -ExecutionPolicy Bypass -File .\Install-Run-ODIN-NFL.ps1
```

Ubuntu is the recommended permanent controller for the automated service/node architecture.
