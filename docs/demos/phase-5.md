# Phase 5 demo: live-trading gate, owner login, FYERS daily login, HTTPS, migrations

## What is new

| Piece | What it does |
|---|---|
| Live gate | `MODE=live` only *allows* it. Arming needs: owner login set up, today's FYERS login (token checked with `/profile`), agents paused, kill switch reset, a saved backtest for every enabled strategy agent, and typing `TRADE REAL MONEY`. Every refusal and every arm/disarm is audited. Arming never survives a restart. Back to paper only when flat (kill switch first). In live mode the agents run on real-time ticks only (no replay). |
| Owner login | Password (scrypt) + TOTP (RFC 6238, standard library). `python -m firm.auth` prints the `.env` lines and the authenticator key. Pure-ASGI middleware guards every `/api` route and the WebSocket; sessions are in-memory HttpOnly SameSite=Lax cookies; failed logins are rate-limited (5 per client / 5 min); a code works once. |
| FYERS daily login | Live trading page → FYERS (their 2FA) → back to `/api/fyers/callback` (state checked) → token kept in memory only. |
| FYERS adapter hardened | Checked against the fyers-apiv3 3.3.0 source. Order limiter 10/s (SEBI), API limiter 10/s + 200/min, 2 s read cache so the monitor cannot starve orders, normalised funds, correct exit-all payload. Fills are taken from order-book polling (quantity and average-price deltas), charges estimated from the charges table. |
| Kill switch, live | After flatten orders, if positions remain it calls FYERS "exit all positions". An unexpected broker exception no longer stops the kill switch halfway. |
| Monitoring per broker | Order sync, protection, OCO and reconciliation only look at the current broker's orders (paper orders are not sent to FYERS after arming). |
| Migrations | Alembic baseline of the whole schema, run by the API at start-up. The existing Docker Postgres database from Phases 2–4 was adopted (`alembic_version = 0001`) with its data intact. |
| HTTPS | `docker compose --profile https up -d` adds Caddy (Let's Encrypt, HSTS) in front of the dashboard. |
| Docs | [README](../../README.md) rewritten for the whole app, [DEPLOY.md](../DEPLOY.md) (VPS, static IP, SEBI rules, FYERS app, daily routine, live checklist, backups, troubleshooting). |

## Screenshots (Docker stack with a demo login and `MODE=live`)

| # | Screen |
|---|---|
| 1 | `phase-5/1-login-wrong-code.jpg`: owner login, wrong authenticator code refused |
| 2 | `phase-5/2-live-checklist.jpg`: Live trading page: still PAPER, the only blocker left is today's FYERS login, typed confirmation |
| 3 | `phase-5/3-mobile-live.jpg`: same on a phone |

Browser run: opening `/agents` without a session went to `/login?next=/agents`; a wrong code was refused; the right
code logged in and returned to `/agents`; log out → `/api/firm/status` answers 401 again.
The demo credentials were removed from `.env` afterwards; the stack runs on paper without login (localhost only).

## Checks

- `ruff` clean; **202 tests pass**, coverage **94 %** (auth 100 %, risk rules 100 %, paper broker 100 %, charges 100 %,
  engine 97 %, FYERS adapter 97 %, firm 94 %).
- New tests: password/TOTP (RFC 6238 vector), replay + lockout + expiry, every live-gate refusal, a full live cycle on a
  polled live-style broker (entry, fill from the order book, stop/target, reconcile, kill, disarm), kill-switch
  fallback to exit-all, the API flow (401 → login → WebSocket → FYERS callback with state → arm → disarm → logout),
  migrations (fresh DB equals the models; old DB adopted).
- `tsc` and `next build` pass; Docker stack healthy (`version 0.5.0`).

## Not tested from here (no network to FYERS)

- A real FYERS login, order, fill and exit-all. Everything is tested against fakes and the SDK's own definitions.
  Before risking money: do the daily FYERS login, press **Check token**, and run on paper with the live tick feed.
- Order-book status codes come from the FYERS API docs (the SDK does not list them).
- Let's Encrypt needs a real domain; the Caddy config was validated with `docker compose config` only.
