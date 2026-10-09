# ODIN: Independent public read-only mirror (October 8, 2026)

## Live public endpoint

**https://ichabodcrane.tail988b17.ts.net:10000/**

This is a globally reachable public HTTPS endpoint served from **Ichabod** through Tailscale Funnel on its own port 10000. It works for visitors who are **not members of the Tailscale tailnet** and do not have permission to use the private address `100.77.131.28:8900`. Live verification was performed by forcing public DNS relay addresses `208.111.34.11` and `208.111.35.209` via TLS, with certificate verification success and HTTP 200 for the page and report API. These are **shared Tailscale relay IPs**, **not a separately allocated dedicated numeric IP**. Visitors should use the HTTPS URL, not the raw relay IP alone, because TLS routing requires its hostname.

## Scope and isolation

* Private original ODIN operator app: `http://100.77.131.28:8900`; remains running on its **original process**. The private 3-hour model/learning timers were not modified.
* Existing private/local readonly facade: `127.0.0.1:8901`; remains running on its **original process**.
* New independent public facade: `127.0.0.1:8902`, hosted by its own systemd user unit `odin-nfl-public-share.service`; listening only on loopback, reachable worldwide via independent HTTPS Funnel port 10000.
* Previously configured Funnel routes on ports 443 and 8443 were compared to their stored before-snapshot, and **remain unchanged**. In particular port 443 continues pointing at its original different service on `127.0.0.1:4180`.
* A request to the public page, app.js, styles.css, parlay-calculator.js or status API is proxied against the **current private ODIN website** every time; this is a **live mirror**, not a copied static report. Cache-Control: no-store.
* The HTML is **byte-identical** to the private original after removing **only** the `RUN NFL ENGINE` button. The CSS and parlay calculator files are byte-identical.
* The public JavaScript is identical to the private original except the removed engine-run function, binding, and two lines changing the missing engine button state. The rest of the application, including LOCK picks, Super Bowl projections, win/loss performance, picks and custom-parlay calculator, remains intact.
* All **visible** JSON payload fields (published single bets with ODIN odds, sportsbook quote, EV and model probability; parlays, locked selections, performance, Super Bowl projection, model version and hashes) match the private original. Sensitive internal system filesystem paths and undisplayed model internals are not made public.
* Public `GET /api/run` responds **404**. `POST`, `PUT`, `PATCH`, `DELETE` and other writes respond **403**. Unlisted files and private endpoints return **404**. The independent facade runs inside a read-only `bwrap` namespace, with memory/thread/file-descriptor quotas.
* Shares no privileged token or secret with browsers; visitors have no authority to start, interrupt, edit or write to ODIN.

## Deployment and recovery

On Ichabod, runtime code: `~/.local/share/odin-lineforge-nfl/public-share/odin_public.py`.

Systemd unit: `~/.config/systemd/user/odin-nfl-public-share.service`. Service is enabled for persistence across normal user-session restarts. Uses `ODIN_PUBLIC_PORT=8902`, `ODIN_PUBLIC_UPSTREAM=http://100.77.131.28:8900` in its sandbox only. Source copied in the private GitHub repository as `ops/public/odin_public_share.py`.

Funnel configuration was **additive only**: `tailscale funnel --bg --https=10000 --yes http://127.0.0.1:8902`. To disable *this one share only*, use `tailscale funnel --https=10000 off`; do **not** reset the global Funnel configuration. The private service should never be stopped to change public access.

Original Tailscale config snapshot, private feed PIDs, code hash, deployment unit, and post-change checks are stored in:
`~/.local/share/odin-lineforge-nfl/archives/ODIN_PUBLIC_INDEPENDENT_20261008/`.

## Verification (October 8 2026)

* Public HTTPS GET `/` was **200**; no engine-run button. Public GET `/api/status` **200** with all 52 published selections and report/model identifiers equal to private.
* Public GET `/api/health` **200**.
* Existing public browser CSS and calculator unchanged; all picked probabilities, numbers and lines in the public API match the private original.
* Public GET `/api/run` **404**; public POST/PUT/DELETE `/api/run` **403**. No control source/files exposed.
* Both public HTTPS relay IPs `208.111.34.11` and `208.111.35.209` returned HTTP **200** with **TLS verification 0 (success)** for `/api/status`.
* Systemd PIDs for private ODIN control and existing public facade remained exactly the same before/after. Neither operator feed nor 3-hour cycle/learning timer was restarted.
