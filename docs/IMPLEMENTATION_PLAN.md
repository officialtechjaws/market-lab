# AI Firm Dashboard: Implementation Plan (awaiting approval)

Principle: **extend, don't rewrite.** `app.py`, `lab/`, `sm/`, `sx/`, `web/` stay untouched, except a README section and a
link in `web/index.html`. Everything new lives in `firm/` (backend) and `dashboard/` (frontend).

## 1. Architecture

```
                ┌──────────────── VPS with static IP (whitelisted with FYERS) ───────────────┐
 Browser ─HTTPS─┤ caddy ─┬─> dashboard (Next.js)                                               │
 Telegram ──────┤        ├─> api (FastAPI, REST + WebSocket /ws)  ──┐                          │
                │        └─> research (legacy app.py :8810, unchanged)                         │
                │                                                   │                          │
                │  postgres <── monitor-agent <── order updates ── execution-agent ──> FYERS  │
                │     ▲              ▲                                ▲ (ONLY broker caller)   │
                │     │          redis pub/sub + streams ─────────────┤                          │
                │     │              ▲            ▲                   │                          │
                │  market-data-agent ┘   strategy agents ──> risk-manager (deterministic) ──┘    │
                │  (FYERS WS)            (sandboxed, no broker)     │ NEEDS_HUMAN → approval queue │
                │                                                   └─> Telegram bot          │
                │  sandbox (network: none, no secrets): runs uploaded strategy code            │
                └──────────────────────────────────────────────────────────────────────────────┘
```

**Enforcing "only Execution can call the broker":** broker credentials are mounted *only* into the
`execution` container. The `BrokerAdapter` order methods exist only in `firm/execution/`. An import-linter
contract in CI forbids `firm.agents.*` from importing `firm.brokers`.

**Bus:** Redis **Streams** (persistent, consumer groups, replayable) for proposals, decisions and orders; pub/sub only for
ticks/UI fan-out. Channels: `md.tick.{sym}`, `md.bar.{tf}.{sym}`, `proposals`, `risk.decisions`, `approvals`,
`orders.cmd`, `orders.events`, `agent.activity`, `control` (kill switch).

**LangGraph graph (per proposal):** `strategy_node → risk_node →
{reject | auto_approve → execute | needs_human → interrupt() → (approve→execute | reject | expire→reject)}`.
LangGraph's `interrupt()` + a Postgres checkpointer give the human-in-the-loop pause with durable state.
Claude (tool calling) is used **only** inside research/strategy nodes to write rationale and propose trades. Risk and
execution are plain Python. The model is configurable; the default goes in `.env`.

## 2. Files to add

```
firm/
  config.py                 pydantic-settings: MODE=paper|live, LIVE_CONFIRMED, limits, model ids
  core/
    models.py               Pydantic: Bar, Tick, Signal, TradeProposal, RiskDecision, Order, Fill, Position
    instruments.py          instrument master (segment, lot size, tick size, expiry, option type) from broker CSV
    charges.py              ChargesCalculator, per segment; rates from charges.yaml (effective_from versions)
    calendar.py             wraps sm.market (IST, holidays, session times incl. MCX)
  data/
    provider.py             DataProvider protocol
    fyers_provider.py       history (chunked) + WS ticks
    yahoo_provider.py       wraps lab.bars (free fallback / demo)
    cache.py                Parquet cache + migrate_pickles.py
  strategy/
    base.py                 BaseStrategy, Signal, StrategyContext (positions, cash, indicators, params)
    adapter.py              VectorStrategyAdapter for lab.strategies / lab.swing STRATS
    template.py             copy-me template
    examples/ema_crossover.py, examples/rsi_mean_reversion.py
    loader.py               validate: AST pre-check, hash, version, sandbox dry-run
  sandbox/
    runner.py               subprocess host: rlimits, timeout, audit hook, JSON-lines protocol
    worker.py               runs inside the sandbox container
  backtest/
    engine.py               event-driven: signal at bar close → fill at next bar open; SL/TP intrabar with
                            gap-through fills; position sizing (fixed qty, % equity, fixed risk, lots)
    metrics.py              net P&L, CAGR, Sharpe, Sortino, maxDD, win rate, PF, avg W/L, expectancy, exposure,
                            monthly returns matrix
    optimize.py             grid search (process pool) + walk-forward (rolling/anchored IS/OOS)
  brokers/
    base.py                 BrokerAdapter protocol (place/modify/cancel, orders, positions, funds, ws)
    fyers.py                FYERS v3 adapter (token-bucket rate limiter, order tag, retries, idempotency)
    paper.py                PaperBroker (same interface; fills from live ticks, applies charges + slippage)
    zerodha.py, dhan.py     stubs raising NotImplementedError (interface proven by paper + fyers)
  risk/
    rules.py                pure functions, one per rule, each returns RuleResult
    manager.py              RiskManager.evaluate(proposal, state) -> REJECT|AUTO_APPROVE|NEEDS_HUMAN + reasons
  agents/
    market_data.py, strategy_agent.py, research_llm.py, risk_agent.py, execution.py, monitor.py
    graph.py                LangGraph definition + Postgres checkpointer
  approvals/
    service.py              queue, expiry timer (default REJECT), audit
    telegram_bot.py         inline Approve/Reject, chat-id allow-list, signed callback data
  api/
    main.py, auth.py, ws.py, routers/{backtests,strategies,runs,approvals,orders,positions,agents,control}.py
  db/
    models.py (SQLAlchemy 2), alembic/ migrations
  killswitch.py             cancel all pending → square off → stop agents → flag in Redis + DB
dashboard/                  Next.js 15 app router + Tailwind + lightweight-charts + Recharts + TanStack Table
  app/(overview|agents|orders|approvals|backtest|backtest/[id]|compare|strategies|settings)
tests/                      pytest: charges, backtest engine, metrics, risk rules, sandbox, paper broker, API
docker-compose.yml, docker/{api,agents,sandbox,dashboard}.Dockerfile, Caddyfile
.env.example, pyproject.toml (ruff, mypy, pytest-cov, import-linter), .github/workflows/ci.yml
```

**Modified:** `README.md` (new section), `.gitignore` (+`dashboard/node_modules`, `.next`), `web/index.html` (link to
the dashboard), `requirements.txt` (unchanged; new deps go in `pyproject.toml` extras so the legacy install stays light).

## 3. New dependencies

Python: `fastapi`, `uvicorn[standard]`, `pydantic>=2`, `pydantic-settings`, `sqlalchemy>=2`, `asyncpg`, `alembic`,
`redis>=5`, `pyarrow`, `duckdb`, `fyers-apiv3`, `langgraph`, `langgraph-checkpoint-postgres`, `anthropic`,
`python-telegram-bot>=21`, `argon2-cffi`, `pyotp`, `httpx`, `tenacity`, `pyyaml`, `structlog`.
Dev: `pytest`, `pytest-asyncio`, `pytest-cov`, `hypothesis`, `fakeredis`, `ruff`, `mypy`, `import-linter`.
JS: `next`, `react`, `tailwindcss`, `lightweight-charts@4`, `recharts`, `@tanstack/react-table`, `zustand`.

## 4. Database schema (Postgres)

```
users(id, username, password_hash, totp_secret, role[admin|viewer], created_at)
strategies(id, name, kind[upload|builtin], created_by, created_at)
strategy_versions(id, strategy_id, version, code_sha256, code_text, params_schema jsonb, validated_at,
                  validation_log, UNIQUE(strategy_id, version))
backtest_runs(id, strategy_version_id, params jsonb, symbols text[], timeframe, start, end, capital,
              sizing jsonb, slippage jsonb, charges_profile jsonb, data_source, status, error,
              metrics jsonb, equity_curve bytea/parquet, created_at, kind[single|grid|walkforward], parent_run_id)
backtest_trades(id, run_id, symbol, side, qty, entry_ts, entry_px, exit_ts, exit_px, exit_reason,
                gross_pnl, charges, net_pnl, mae, mfe)
agents(id, name, type, strategy_version_id NULL, status, config jsonb, order_tag UNIQUE)
-- a strategy agent can be enabled for LIVE only if EXISTS(backtest_runs for its strategy_version_id, status=done)
proposals(id, agent_id, symbol, side, qty, order_type, entry, stop_loss, target, rationale, confidence,
          created_at, graph_thread_id)
risk_decisions(id, proposal_id, decision, reasons jsonb, rule_snapshot jsonb, state_snapshot jsonb, decided_at)
approvals(id, proposal_id, status[pending|approved|rejected|expired], channel[ui|telegram|auto|timeout],
          decided_by user_id NULL, decided_at, expires_at, note)
orders(id, proposal_id, agent_id, mode[paper|live], broker, broker_order_id, order_tag, client_order_id UNIQUE,
       symbol, side, qty, filled_qty, avg_px, order_type, product, limit_px, trigger_px, status, reject_reason,
       placed_at, updated_at)
fills(id, order_id, qty, px, ts, charges)
positions(id, agent_id, mode, symbol, qty, avg_px, sl, target, trail jsonb, opened_at, closed_at, realised_pnl)
pnl_daily(date, agent_id, mode, realised, unrealised, charges, trades, wins)
risk_config(id, version, config jsonb, changed_by, changed_at)        -- every limit change is versioned
audit_log(id, ts, actor[user:x|agent:y|system], action, entity, entity_id, payload jsonb, prev_hash, hash)
                                                                       -- hash-chained, append-only (DB role has no UPDATE/DELETE)
agent_events(id, ts, agent_id, kind[thought|proposal|info|error], payload jsonb)  -- activity feed
kill_switch_events(id, ts, actor, reason, cancelled jsonb, squared jsonb)
```

## 5. Key design decisions

- **Backtest = live code path.** Strategy agents call the same `BaseStrategy.on_bar` with a live `StrategyContext`.
- **No look-ahead:** the engine emits bar *i* to the strategy only after it closes. Market orders fill at bar *i+1* open
  (+slippage). Stops/targets are checked intrabar on *i+1…*. A gap through the stop fills at the open. If SL and TP fall in the same bar,
  **SL first** (pessimistic, configurable). The engine has a hypothesis test: strategies that peek at the future must fail.
- **Risk rules** are pure, ordered and individually tested: kill-switch → market hours → mandatory SL → whitelist →
  max open positions → max capital/trade → max lots (F&O, from the instrument master) → daily loss → naked option
  selling → VIX → confidence. Any hard breach → REJECT. Any soft "risky" condition → NEEDS_HUMAN. Otherwise AUTO_APPROVE.
  (Which conditions are hard vs soft is configurable, and defaults follow your spec.)
- **Live gating:** `MODE=live` in `.env` **and** `LIVE_CONFIRMED` set via a UI confirmation that requires re-entering the
  TOTP (stored in DB + audit) **and** a saved backtest per strategy version. Any one missing → PaperBroker.
- **Kill switch:** one Redis `control` message plus a DB flag. Execution cancels all open orders, squares off all positions
  (market/IOC limit), agents stop consuming, and the risk manager rejects everything until it is manually re-armed. It is
  also reachable from Telegram (`/kill`) and from a CLI (`python -m firm.killswitch`), so it works if the UI is down.
- **Execution:** client-side idempotency key per proposal (no double orders on retry), a token-bucket rate limiter set
  below the FYERS limits, exponential back-off with jitter only on retry-safe errors, partial-fill tracking via the order
  WebSocket + REST reconcile every 60 s (broker is the source of truth; drift raises an alert).

## 6. Phases and demo criteria

| Phase | Deliverable | Demo you can run |
|---|---|---|
| **1** | This analysis + plan | Docs (this commit) |
| **2** | `firm/core`, `data` (Yahoo + FYERS + Parquet), `strategy`, `sandbox`, `backtest`, charges; FastAPI backtest/runs routes; Postgres via compose; Next.js Backtest pages (form, results, charts, trade log, CSV, compare); grid search + walk-forward; tests | `docker compose up` → upload `ema_crossover.py` → run on RELIANCE 5y daily (Yahoo, no keys needed) → full results page → compare two runs |
| **3** | Broker interface, PaperBroker, FYERS adapter (order + data, paper-only wiring), Redis bus, LangGraph agents, risk manager, approval queue UI, kill switch, audit log | Replay a recorded day through the market-data agent → agents propose → risky ones land in the Approval Queue → approve → paper fills → positions |
| **4** | Live dashboard (overview, per-agent by tag, orders/positions + reconcile, activity feed, WebSocket), Telegram bot, mobile layout | Phone shows Telegram card → tap Approve → dashboard updates live |
| **5** | Live-mode gate, FYERS hardening (rate limits, tags, static-IP checks), auth/TOTP, Caddy/HTTPS, CI, coverage ≥80% on engine/charges/risk, README (VPS + static IP, writing strategies) | Live-mode dry-run checklist; kill-switch drill; coverage report |

Each phase ends with a commit on a feature branch and a short demo note in `docs/demos/phase-N.md`.

## 7. Decisions (answered after Phase 1)

| # | Decision |
|---|----------|
| Q1 | Work is pushed to the fork `officialtechjaws/market-lab`, one branch per phase. |
| Q2 | Next.js (App Router) + Tailwind + lightweight-charts + Recharts in `dashboard/`. |
| Q3 | NSE equity (intraday + delivery) and NSE futures first. Options and MCX later. |
| Q4 | Single user (the owner). Password + TOTP in Phase 5. |
| Q5 | Daily loss limit = 5% of capital (configurable 5-6%). After it is hit, new trades are REJECTED unless the strategy marks them high-confidence, which go to HITL (NEEDS_HUMAN). A daily **profit** target (owner said "30%", meaning still to be confirmed) also sends new trades to HITL once reached. |
| Q6 | A cheaper Claude model by default for agent calls; configurable via `CLAUDE_MODEL`. |

### Original questions (kept for the record)

- **Q1 Repository:** I can't push to `heysanjeevv/market-lab`. Should I push to a fork under your account
  (create `officialtechjaws/market-lab` on GitHub, empty or forked, and tell me), keep commits local only for now, or something else?
- **Q2 Frontend:** Next.js + Tailwind + lightweight-charts (recommended), or extend the repo's vanilla HTML pages?
- **Q3 Segments for v1:** NSE equity (intraday + delivery) + NSE F&O (futures + options) first, with MCX in Phase 5? Options
  backtesting needs historical option chains, which FYERS history provides per contract only. Is index/stock futures plus
  equity enough for backtests in v1?
- **Q4 Deployment/auth:** single user (you) with password + TOTP, or multiple users with roles (approver/viewer)?
- **Q5 Hard vs soft:** should "daily loss beyond Y%" be NEEDS_HUMAN (as written) *and* a separate hard "max loss/day" REJECT
  (as in the risk-manager list)? My reading: Y% = soft warning level, max-loss/day = hard stop. Confirm.
- **Q6 Claude model:** a cheaper model (Sonnet/Haiku class) for frequent research calls, or Opus for quality? This
  affects running cost per day.
