# AI Firm: user guide

The `firm/` package and the `dashboard/` app add a strategy backtesting lab on top of Market Lab. The original
Market Lab app (`app.py`, port 8810) keeps working unchanged; the firm reuses its indicator and swing-rule code.

Status: **all 5 phases built.** Backtesting, agents, the deterministic risk manager, approvals (dashboard + Telegram),
the kill switch, the audit log, the real-time dashboard, the FYERS tick feed, owner login and the live-trading gate.
The app starts in **paper mode**. Real orders need the steps in [DEPLOY.md](DEPLOY.md). Demos: [demos/](demos/).

## Run it with Docker (recommended)

```bash
cp .env.example .env          # then set POSTGRES_PASSWORD to a long random string
docker compose up -d --build
```

Open **http://localhost:3000**. The API is on http://localhost:8000/api (docs at `/docs`). Both ports bind to
`127.0.0.1` only. Services:

| Service | What it does |
|---------|--------------|
| `dashboard` | Next.js UI |
| `api` | FastAPI: strategies, runs, data, results |
| `sandbox` | Runs uploaded strategy code. No network, read-only disk, no secrets, CPU/memory/process limits |
| `postgres` | Strategies, versions, runs, trades |
| `redis` | Event bus (`firm:events`) and last prices (`firm:ltp`) |
| `research` | The original Market Lab app (`docker compose --profile research up -d`, port 8810) |

Behind a TLS-intercepting corporate proxy, set `EXTRA_CA_CERT=/path/to/ca.crt` in `.env` so the image builds can
download packages.

## Run it without Docker (development)

```bash
python3.11 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
uvicorn firm.api.main:app --reload --port 8000        # SQLite in data/firm.db
cd dashboard && npm install && npm run dev            # http://localhost:3000
pytest                                                # tests + coverage
```

Locally the sandbox is a subprocess with the same limits, plus a private network namespace where Linux allows it.

## Data sources

| Source | Notes |
|--------|-------|
| `sample` | Deterministic synthetic prices, works offline. Good for trying the app; **not real market data**. |
| `csv` | Upload your own OHLCV file (columns: time/date, open, high, low, close, volume). |
| `yahoo` | Daily history through the existing `lab.bars` downloader. |
| `fyers` | FYERS API v3 history. Set `FYERS_APP_ID` and `FYERS_ACCESS_TOKEN` in `.env` (token is valid for one day). |

Downloaded bars are cached as Parquet in `data/parquet/{source}/{timeframe}/{SYMBOL}.parquet`.

## How the backtest works

- Your strategy sees a bar only after it closes. Orders fill at the **next bar's open**, with slippage against you.
- Stops and targets are checked inside each bar. A gap through the stop fills at the open. If one bar touches both,
  the stop is assumed first (configurable).
- Intraday positions are squared off at 15:15. Delivery (CNC) cannot short.
- Charges per fill follow `firm/core/charges.yaml`: brokerage, STT/CTT, exchange fee, SEBI fee, stamp duty, DP
  charge, GST. Rates are a dated draft; check them against your broker's current sheet and edit the YAML or override
  them in the form.
- Metrics: net P&L, CAGR, Sharpe, Sortino, Calmar, max drawdown, win rate, profit factor, average win/loss,
  expectancy, trades, exposure. Sharpe/Sortino use daily returns and 252 trading days.
- Grid search (up to 200 combinations) and walk-forward (rolling or anchored, stitched out-of-sample equity).

## Write a strategy

Start from the template in the **Strategies** page, or `firm/strategy/template.py`:

```python
from firm.strategy.base import BaseStrategy
from firm.strategy.indicators import ema, atr
from firm.core.models import Signal, Action


class Strategy(BaseStrategy):
    params = {"fast": 9, "slow": 21}
    param_grid = {"fast": [5, 9, 13], "slow": [21, 34]}   # optional, for grid search

    def on_bar(self, bar, ctx):
        n = max(self.params["slow"] + 2, 30)
        closes = ctx.closes(bar.symbol, n)
        if len(closes) < n:
            return []
        fast, slow = ema(closes, self.params["fast"]), ema(closes, self.params["slow"])
        pos = ctx.position(bar.symbol)
        if pos.is_flat and fast[-2] <= slow[-2] and fast[-1] > slow[-1]:
            stop = bar.close - 2 * atr(ctx.highs(bar.symbol, n), ctx.lows(bar.symbol, n), closes, 14)[-1]
            return [Signal(symbol=bar.symbol, action=Action.BUY, stop_loss=stop, reason="EMA cross up")]
        if pos.is_long and fast[-1] < slow[-1]:
            return [Signal(symbol=bar.symbol, action=Action.EXIT, reason="EMA cross down")]
        return []
```

- `on_bar(bar, ctx)` returns a list of `Signal`s: `BUY`, `SELL` (short) or `EXIT`, with optional `qty`,
  `stop_loss`, `target`, `reason`. Quantity defaults to the sizing chosen in the form.
- `ctx` gives `closes/opens/highs/lows/volumes/times(symbol, n)` (numpy arrays of closed bars), `position(symbol)`,
  `cash`, `equity`, `now`, `symbols`, `bars_seen(symbol)` and `log(msg)`.
- Allowed imports: `math`, `statistics`, `numpy`, `pandas`, `datetime`, `collections`, `dataclasses`, `typing`,
  and `firm.strategy.*` / `firm.core.models`. No files, network, `eval`/`exec`, or dunder tricks.
- **Validate** runs a static check and a short dry-run backtest; errors show the line number.
- Every saved change becomes a new version; each run records the exact version it used.

Built-in examples: EMA crossover, RSI(2) mean reversion, the template, and "Market Lab swing rules" (the 23 rules from
`lab.swing`).

## Agents (Phase 3)

```
market data -> strategy agents / research agent -> risk manager -> execution (or approval queue) -> monitor
```

- **Strategy agent**: runs a saved strategy version in the sandbox on the latest closed bars; emits proposals only.
- **Research agent**: Claude with tool calling (snapshot, account, submit_proposal). Needs `ANTHROPIC_API_KEY`;
  model from `CLAUDE_MODEL` (default `claude-sonnet-5-5`, cheaper: `claude-haiku-5-5`).
- **Risk manager**: plain Python rules (`firm/risk/rules.py`), see the table in `docs/demos/phase-3.md`.
- **Execution agent**: the only code that calls the broker. Order tag = agent id, rate limit 10/s and 200/min,
  retries with backoff, idempotent client ids. Places SL-M stop and LIMIT target after each entry fill; one cancels
  the other.
- **Monitor**: syncs orders and fills (partial fills included), squares off intraday positions at 15:15, expires
  approvals, reconciles positions with the broker.
- **Kill switch**: cancels all orders, squares off all positions, disables all agents, rejects pending approvals,
  and blocks trading until reset. Survives restarts.
- Every proposal, decision, approval, order, fill, setting change and kill-switch action goes to the hash-chained
  `audit_log` table (`GET /api/audit/verify`).

## Live dashboard, Telegram, real-time feed (Phase 4)

- **Live updates**: the dashboard keeps one WebSocket to `/api/ws`. Every firm event (bar, proposal, risk verdict,
  approval, order, fill, kill switch) refreshes the affected panels in about 0.3 s. The green **LIVE** dot in the header
  shows it is connected; amber **POLLING** means the socket is down and it polls `/api/events` every 2 s instead.
- **Housekeeper**: a wall-clock thread in the API. Every 2 s it expires unanswered approvals (= REJECT), and every
  `RECONCILE_INTERVAL_S` (60 s) it reconciles our fills with the broker's positions, also while the agents are paused.
  The result is on the Risk settings page.
- **Telegram** (optional):
  1. In Telegram open **@BotFather**, send `/newbot`, copy the token.
  2. Send your new bot any message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy
     `"chat":{"id": …}`.
  3. Put `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env`, run `docker compose up -d api`.
  4. Risk settings page → **Send test message**.

  Approval requests arrive with **✅ Approve / ❌ Reject** buttons; the card is edited when the trade is decided
  anywhere (dashboard, Telegram, expiry). Commands: `/status`, `/pending`, `/pause`, `/kill KILL <reason>`. Only your
  chat (and `TELEGRAM_ALLOWED_USER_IDS`, if set) is obeyed; other users are ignored and logged. The bot uses long
  polling, so no public URL or open port is needed.
- **Real-time feed**: Agents page → Feed **Live FYERS ticks**. The API subscribes to the FYERS v3 data socket for the
  agents' symbols, builds bars from ticks (a bar reaches a strategy only after it closes), and sends every tick price to
  the **paper** broker so stops and targets fill realistically. Needs `FYERS_APP_ID` and today's `FYERS_ACCESS_TOKEN`
  and market hours. Warm-up history comes from the chosen data source (use `fyers`).

## Safety notes

- Default `MODE=paper`. `MODE=live` only *allows* live trading; it is armed on the **Live trading** page after owner
  login, today's FYERS login, a saved backtest for every enabled strategy agent, paused agents, a reset kill switch,
  and typing `TRADE REAL MONEY`. Arming is audited and never survives a restart. Back to paper needs you flat (use the
  kill switch).
- Owner login: password (scrypt) + TOTP, generated with `python -m firm.auth`; the API refuses every `/api` call and
  the WebSocket without a session. Without `AUTH_PASSWORD_HASH` the API is open: localhost development only.
- Secrets live only in `.env`, which is git-ignored. The daily FYERS token is kept in memory, never on disk. The sandbox
  container never receives `.env`.
- VPS, static IP, HTTPS and the SEBI algo rules: [DEPLOY.md](DEPLOY.md).
