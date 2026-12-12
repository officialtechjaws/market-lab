# Deploying the AI Firm on a VPS (static IP, HTTPS, live trading)

This is the path from "works on my laptop on paper" to "can place real FYERS orders". Do every step in order and stay
on **paper** for at least a few weeks before you arm live.

## 1. Why a VPS with a static IP

SEBI's retail algo framework is in force since **1 April 2026**. As implemented by FYERS
([notice](https://fyers.in/notice-board/new-sebi-framework-for-retail-algo-trading-from-april-01-2026)):

| Rule | What it means here |
|---|---|
| Orders only from a **static IP** registered (whitelisted) for your API app | Run the stack on a VPS with a fixed public IPv4 and enter that IP in the FYERS app settings. Orders from any other IP are rejected. Market data, positions and the order book work from any IP. |
| **Daily 2FA login**, no long-lived refresh-token sessions | Log in once every trading day from the dashboard's **Live trading** page. The token is kept in memory only. |
| Every API order is an **algo order** with an exchange algo ID | FYERS attaches it. We also tag each order with the agent id (`orderTag`, e.g. `ST001`), so every order can be traced to the agent that made it (dashboard → Agents, Orders). |
| Order rate: about **10 orders per second** | The FYERS adapter caps place/cancel at 10 per second and all API calls at 10/s and 200/min; reads are cached for 2 s so monitoring cannot starve orders. Sources disagree on whether 10/s is a hard cap or the threshold above which a strategy must be registered; staying under it avoids both questions. |
| MARKET orders become **market-price-protection** orders | A market order can be left unfilled in a fast market. The monitor cancels entries that do not fill within 3 cycles, and the kill switch falls back to FYERS "exit all positions" if positions remain. |

Check the current FYERS and exchange circulars before going live: these rules are new and still being clarified.

## 2. The server

- A VPS in India (Mumbai) with a **static public IPv4**, 2 vCPU / 4 GB RAM is enough (the sandbox runs strategies).
- Ubuntu 24.04 LTS, Docker Engine + Compose plugin (`curl -fsSL https://get.docker.com | sh`).
- Firewall: allow only 22 (SSH, keys only), 80 and 443. `ufw default deny incoming && ufw allow 22,80,443/tcp && ufw enable`.
  Docker publishes the API (8000) and dashboard (3000) on 127.0.0.1 only, so they are not reachable from outside.
- A domain (or sub-domain) whose DNS **A record** points to the static IP, e.g. `firm.example.com`.

## 3. Configure

```bash
git clone https://github.com/<you>/market-lab.git && cd market-lab
cp .env.example .env && chmod 600 .env
docker compose build
docker compose run --rm api python -m firm.auth      # owner password + authenticator key -> paste into .env
```

In `.env`:

| Key | Value |
|---|---|
| `POSTGRES_PASSWORD` | a long random string (`openssl rand -hex 24`) |
| `AUTH_PASSWORD_HASH`, `AUTH_TOTP_SECRET` | from `python -m firm.auth`; add the key to Google Authenticator / Authy / 2FAS |
| `COOKIE_SECURE` | `true` (HTTPS) |
| `DOMAIN` | `firm.example.com` |
| `CORS_ORIGINS` | `["https://firm.example.com"]` |
| `FYERS_APP_ID`, `FYERS_SECRET_KEY` | from your FYERS API app (below) |
| `FYERS_REDIRECT_URI` | `https://firm.example.com/api/fyers/callback` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | optional, see docs/FIRM.md → Telegram |
| `MODE` | `paper` until you are ready; `live` only *allows* arming live from the dashboard |

**FYERS API app** (myapi.fyers.in → Create App): redirect URL = exactly the `FYERS_REDIRECT_URI` above; permissions for
orders, positions, funds and market data; add the VPS **static IP** in the app's IP whitelist. Copy the App ID
(`XXXXXXX-100`) and the Secret.

## 4. Start with HTTPS

```bash
docker compose --profile https up -d          # postgres, redis, sandbox, api, dashboard + Caddy (Let's Encrypt)
docker compose ps
```

Open `https://firm.example.com`. You will get the login page. Caddy renews the certificate by itself.
Database schema changes are applied by the API at start-up (Alembic); an existing database is adopted without
losing data.

## 5. Every trading day

1. Log in to the dashboard (password + authenticator code).
2. **Live trading** → **Log in to FYERS** (FYERS' own 2FA) → you come back with "FYERS login ok".
3. If you trade live: check the checklist, type the confirmation, **Go live**. Then **Agents** → feed **Live FYERS ticks**
   → Start. Intraday positions are squared off at 15:15 IST.
4. After the close: pause the agents, check Orders & positions against the FYERS contract note.

Arming live is never remembered: if the API restarts (deploy, crash, reboot), it comes back on **paper** and the
agents stay stopped until you start them again.

## 6. Safety checklist before the first live rupee

- [ ] Weeks of paper trading with the same agents, settings and the live tick feed.
- [ ] Every enabled strategy agent has a saved backtest (the live gate enforces this).
- [ ] Risk settings match your rules: daily loss limit 10 %, profit target 30 % of the total account, capital equal
      to the money you actually put in the FYERS account (or less).
- [ ] Start small: low `max_position_pct`, `human_above_notional` low enough that big orders ask you first.
- [ ] Kill switch drill done on paper (dashboard and Telegram `/kill KILL`).
- [ ] Telegram approvals tested with the *Send test message* button.
- [ ] Backups: `docker compose exec postgres pg_dump -U firm firm | gzip > firm-$(date +%F).sql.gz` daily, kept off the VPS.

## 7. Updating

```bash
git pull && docker compose --profile https up -d --build
```
Pause the agents first; the restart returns the firm to paper (see 5).

## 8. Troubleshooting

| Symptom | Likely cause |
|---|---|
| FYERS order rejected, message mentions IP | the request did not come from the whitelisted static IP (check `curl ifconfig.me` on the VPS) |
| "FYERS login failed" | redirect URI in `.env` and in the FYERS app differ (scheme, host, path must match exactly), or the secret is wrong |
| Dashboard keeps sending you to the login page | `COOKIE_SECURE=true` while browsing over plain http, or the API restarted (sessions are in memory) |
| Header shows POLLING instead of REAL-TIME | the WebSocket is blocked by a proxy; the dashboard still works, it polls every 2 s |
| Reconcile: MISMATCH | a position exists at FYERS that the firm did not open (manual trade?) or a fill was missed: check Orders & positions, then the FYERS order book |
