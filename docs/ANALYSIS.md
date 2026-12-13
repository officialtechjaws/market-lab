# Market Lab: Repository Analysis (Step 0)

Base: `heysanjeevv/market-lab` @ `42e2a8b` (MIT licence). About 7,900 lines: about 5,100 Python and about 2,500 HTML/JS.
Purpose: build an "AI Firm Dashboard" (backtesting, multi-agent paper/live trading, human approval) on top of it.

---

## 1. What the repo is today

A **single-user, localhost-only, read-only** NSE market dashboard. It never places orders. Its README states this
outright as a design promise.

| Area | Implementation |
|---|---|
| Runtime | Python 3.10+, `numpy`, `pandas`, `tzdata`, `websocket-client`. No framework. |
| Server | `app.py`: stdlib `ThreadingHTTPServer` on `127.0.0.1:8810`. Hand-routed `do_GET`/`do_POST`, JSON responses, one SSE stream (`/api/rt/stream`). Background daemon threads for each data engine. |
| Frontend | 4 static pages in `web/` (`index`, `smart`, `sector`, `lab`): vanilla HTML/CSS/JS, **lightweight-charts 4.2 from the unpkg CDN**, polling `fetch()` every 3 s plus SSE for ticks. No build step, no npm. |
| Storage | Flat files in `data/` (git-ignored): `data/bars/{1d,5m,60m}/{SYM}.pkl` (pandas pickles, merged on every download), `trades_*.pkl`, `lab_summary.json`, `paper_journal.json`, `settings.json` (Angel keys). **No database.** |
| Market data | Yahoo Finance chart API (history and intraday), NSE public site (index lists, quotes, holidays, filings), Google News RSS, Wikipedia. Optional **Angel One SmartAPI WebSocket 2.0** (`lab/angel.py`) for real-time ticks, market data only. |
| Tests / CI / Docker | **None.** No `pyproject`, no type checking, no linter config. |

### Module map

```
app.py            HTTP server + view-models for Sector Map / stock page / charts (565 lines)
sm/               "Smart Money" engine: F&O tape (feed.py), replay of saved days, SMC structure
sx/               "Sector Map" engine: universe/classification, live prices, news
                  NOTE: sm/{smc,structure,market}.py and sx/{smc,structure,market}.py are byte-identical copies
lab/
  bars.py         Yahoo history downloader + pickle cache (polite, 429 back-off)      <- data layer
  features.py     Vectorised indicators (EMA/RMA/ATR/RSI/MACD/ADX/Supertrend/BB/KC/VWAP/CPR/pivots/
                  swings/candles/opening range...) -> dict of numpy arrays            <- highly reusable
  strategies.py   39 INTRADAY strategies as  fn(features) -> (signal[bool], stop[float])
  engine.py       Intraday research engine: next-bar-open entry, stop before entry, 8 exit rules
                  evaluated simultaneously, Indian intraday cost model, results in R-multiples, multiprocessing
  swing.py        23 SWING (daily, delivery) strategies + 7 exit rules + delivery cost model
  swing_pf.py     Portfolio simulator (Rs 10 L, K equal slots, MTM daily) + metrics (CAGR, maxDD, Sharpe, yearly)
  swing_live.py   Live radar of forming setups + per-symbol past trades for the chart
  live.py         Chart trade overlays + a PAPER journal of one "candidate" index system
  report/analyze/regime/adaptive/panel/gaps   offline research reports
  research.py     Plain-language company note (NSE filings, Wikipedia, peers, valuation)
  angel.py        Angel One login (TOTP), scrip-master token map, WebSocket tick hub (HUB dict + seq)
  setup.py        First-run pipeline: download -> classify -> swing backtest -> summary
```

---

## 2. What is reusable (and how)

| Asset | Reuse plan | Confidence |
|---|---|---|
| `lab/features.py` | Import as-is as the indicator library for the new engine and for strategy authors (`ctx.ind`). | High |
| `lab/strategies.py` + `lab/swing.py` STRATS (62 strategies) | Wrap with a **`VectorStrategyAdapter`** so every existing strategy runs inside the new `BaseStrategy` engine. That gives 60+ ready strategies on day one. | High |
| Look-ahead discipline | Both engines already use *signal on close, fill at next open, stop known before entry, gap-through-stop fills at the open*. The new engine keeps exactly these semantics, and the existing results serve as regression oracles. | High |
| Cost models (`engine.cost_frac`, `swing.cost_frac`) | The knowledge carries over. The code is replaced by a configurable per-segment `ChargesCalculator` (theirs is hard-coded fractions). | Medium |
| `swing_pf.simulate` / `metrics` | Equity-curve and metric logic carry over into the new `metrics.py` (extended to Sortino, PF, expectancy, exposure, monthly heatmap). | Medium |
| `lab/bars.py` | Becomes the `YahooDataProvider` (free fallback, no keys needed). The pickle cache migrates to Parquet. | High |
| `lab/angel.py` tick hub | Pattern for the FYERS WebSocket market-data agent. It also stays as an alternative market-data provider. | Medium |
| `sm/market.py` | IST clock, NSE holidays, `market_status()`. Used by the risk rule "order outside market hours". | High |
| Existing pages (`web/*.html`) | Kept and served unchanged, and linked from the new dashboard as "Research" (Smart Money, Sector Map, Swing Lab). | High |
| Security idea in `app._local()` | Origin/Host check + custom header for state-changing calls. The same idea carries over as real auth + CSRF in FastAPI. | High |

## 3. What is missing (everything in Features 1-2 beyond the above)

- A **pluggable strategy interface** (`on_bar(bar, ctx) -> list[Signal]`), uploads, sandboxed validation, versioning
- **Event-driven, currency-denominated backtester** with position sizing (the current engines report R-multiples per
  signal, not a capital-constrained portfolio for an arbitrary user strategy)
- Configurable **segment-wise charges** (equity intraday/delivery, futures, options, MCX commodity)
- **Saved runs**, run comparison, grid search, walk-forward
- **Any broker order path**: broker adapter interface, FYERS v3 (REST + order/data WebSockets), paper broker
- **Database** (Postgres), **Redis bus**, **FastAPI**, **LangGraph / Claude agents**, **risk engine**, **approval
  queue**, **Telegram**, **audit log**, **kill switch**, **authentication**
- F&O / MCX instrument master (lot sizes, expiries, option type), which risk rules need for lots and naked selling
- Tests, typing, Docker, CI

## 4. Conflicts and risks with the requested features

| # | Conflict | Impact | Proposed resolution |
|---|---|---|---|
| C1 | **Product promise:** the README says the app "never places orders". | The fork changes the product's nature. | Keep the original app untouched. All order capability lives in a new `firm/` package, **paper by default**. Update the README to state the fork's scope. |
| C2 | **Server stack:** stdlib `http.server` vs required FastAPI. | Rewriting `app.py` would violate "extend, don't rewrite". | New FastAPI service `firm/api` **imports `lab/`, `sm/`, `sx/` as libraries**. `app.py` keeps running unchanged as the "research" service (its own container). The new dashboard links to it, and FastAPI proxies `/research/*`. |
| C3 | **Frontend:** the repo uses vanilla HTML + lightweight-charts (no build). Your spec says "reuse the repo's stack; if none, Next.js". | Ambiguous: there *is* a stack, but it is not suited to a stateful real-time app with an approval queue, sortable tables and a WebSocket store. | **Question Q2.** Recommendation: Next.js + Tailwind + lightweight-charts (same chart library as the repo, so the visual language carries over) + Recharts for metric charts. |
| C4 | **Strategy model:** vectorised `fn(f) -> (sig, stop)` vs requested event-driven `on_bar`. | The two are incompatible as-is. | The `on_bar` engine is the canonical one (it is also what the live agents run, so backtest code = live code). An adapter runs the vectorised library through it. |
| C5 | **Data source:** Yahoo pickles vs FYERS history + Parquet. | Yahoo intraday is only 60 days of 5m; FYERS needs a daily token login. | `DataProvider` interface: `FyersDataProvider` (primary) and `YahooDataProvider` (fallback/demo). Parquet cache `data/parquet/{exchange}/{tf}/{symbol}.parquet` + DuckDB/pyarrow reads. A one-off migration script converts existing pickles. |
| C6 | **Binding:** `127.0.0.1` only, no auth. SEBI static IP implies a **VPS**. | A kill switch and approvals exposed on the internet without auth is unacceptable. | Mandatory login (argon2 password + TOTP), HTTPS via Caddy, an IP allow-list for the UI, signed Telegram callbacks restricted to your chat ID. **Question Q4.** |
| C7 | **Survivorship bias:** the universe is *today's* Nifty 500. | Backtests on it are optimistic. | Flag it in results. Symbol lists in runs are explicit. Point-in-time constituents are out of scope (noted as a limitation). |
| C8 | **Sandboxing Python is hard.** In-process tricks (`audithook`, restricted builtins) are bypassable. | An uploaded strategy could exfiltrate keys. | Defence in depth: a separate **`sandbox` container** (`network_mode: none`, read-only rootfs, no secrets mounted, non-root, cgroup CPU/mem limits) runs each user strategy in a subprocess with `resource` rlimits + wall-clock timeout + an audit hook that blocks `socket`/`open`/`subprocess`/`ctypes`. Market data goes in and signals come out over stdin/stdout (JSON lines). The live strategy agents run uploaded code **in the same sandbox**, never in the API process. |
| C9 | **Duplicate modules** `sm/*` == `sx/*` (smc, structure, market). | Minor. | Don't touch them (extend, don't rewrite). The new code imports from `sm.*` only. |
| C10 | **Python 3.10** in the repo vs **3.11+** required. | None functionally. | New code targets 3.11+. Docker images use 3.12. Legacy code runs fine on 3.12. |
| C11 | **Charges and regulatory numbers change** (STT on F&O was revised in 2024 and 2026, SEBI's algo framework, FYERS order-tag format and rate limits). | Wrong defaults can mean silently wrong P&L or rejected orders. | All rates live in a versioned `charges.yaml` with an `effective_from` date, editable in the UI. Values are verified against current NSE/broker/FYERS docs in Phase 2/5 (this session's network blocks those sites, so I won't hard-code from memory). |
| C12 | **No git push** to `heysanjeevv/market-lab` (not your repo). | You asked for commits after each phase. | Work in a fork under your account. **Question Q1.** |

## 5. Facts to verify during implementation (not assumed)

- FYERS API v3: order-tag charset/length, per-second/minute/day rate limits, WebSocket symbol limits, history
  endpoint chunk limits per timeframe, auth token lifetime (daily login via TOTP is common practice but must be
  done by you or your own automation, within FYERS ToS).
- SEBI retail algo framework (as implemented by FYERS): static IP registration flow, algo-ID / tagging requirements,
  order-per-second threshold above which a strategy must be exchange-registered.
- Current statutory charges per segment (STT, exchange transaction, SEBI fee, stamp duty, GST, IPFT, DP).
- Lot sizes / freeze quantities come from the broker's instrument master (refreshed daily), never hard-coded.

## 6. Summary

The repo is a solid **research and data** base (indicators, 62 strategies, bias-aware fills, Indian cost
awareness, a tick-hub pattern). It has **no execution, persistence, service, or test infrastructure**. The plan
adds those as new packages beside the original code and leaves the original app running unchanged. See
[`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md).
