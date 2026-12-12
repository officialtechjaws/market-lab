# Phase 2 demo: backtesting engine + dashboard

Run: `cp .env.example .env` (set `POSTGRES_PASSWORD`), `docker compose up -d --build`, open http://localhost:3000.
Screenshots below were taken from that Docker stack (Postgres, sandbox container) using the `sample` data source,
which is **synthetic**, so the numbers show how the app works, not how the strategies would really perform.

| # | Screenshot | What it shows |
|---|------------|---------------|
| 1 | ![](phase-2/1-results.jpg) | RSI(2) dip run: metric cards, equity vs buy-and-hold, drawdown, monthly heatmap |
| 2 | ![](phase-2/2-intraday-trades.jpg) | EMA crossover on 5-minute bars with shorts: candles with trade markers, sortable trade log, CSV export, 15:15 square-off |
| 3 | ![](phase-2/3-grid-search.jpg) | 3x3 grid search over EMA fast/slow, ranked by the chosen objective, "full run" per row |
| 4 | ![](phase-2/4-walk-forward.jpg) | Walk-forward: in-sample best params per window, out-of-sample results, stitched OOS equity |
| 5 | ![](phase-2/5-compare.jpg) | Side-by-side comparison of saved runs (equity indexed to 100, metric table) |
| 6 | ![](phase-2/6-backtest-form.jpg) | Backtest form: symbols, timeframe, dates, capital, sizing, slippage, segment charges editor |
| 7 | ![](phase-2/7-upload-rejected.jpg) | A strategy that tries to download a file is rejected by the sandbox, with the line number |
| 8 | ![](phase-2/8-mobile.jpg) | Mobile layout with the kill-switch button always visible |

## Checks

- `pytest`: 108 tests pass. Coverage: engine 97%, charges 100%, metrics 98%, optimizer 96%, sandbox policy 100%.
- Includes a property test showing that appending future bars never changes past trades (no look-ahead).
- Sandbox container: no network (DNS fails), no secrets in its environment, read-only filesystem.

## Known limits

- FYERS history is tested with a mocked client only; this build machine cannot reach FYERS servers.
- Charge rates in `firm/core/charges.yaml` are a dated draft (2026-04); verify against your broker before relying on them.
- The kill switch button is visible but does nothing yet; it is wired up with the agents in Phase 3.
