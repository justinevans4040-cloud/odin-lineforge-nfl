# ODIN LineForge NFL

Private source mirror of the LIVE Ichabod install.

## LIVE (authoritative)

- Host: Ichabod (`ichabodcrane` / `100.77.131.28`)
- App: `~/.local/share/odin-lineforge-nfl/app`
- Control: `~/.local/share/odin-lineforge-nfl/control`
- Public runtime: `~/.local/share/odin-lineforge-nfl/public-runtime`
- Data (not in git): `~/.local/share/odin-lineforge-nfl/data`
- Release hashes: `LIVE_RELEASE.sha256`

## Layout

- `app/` — engine package, scripts, tests
- `control/` — private/public HTTP panels + static UI
- `public-runtime/` — public entry module
- `systemd-user/` — user unit files as installed on Ichabod

Secrets (`odin.env`, keys) and runtime databases are intentionally excluded.
