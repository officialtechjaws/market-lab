# Phase 4 demo: live dashboard, Telegram approvals, real-time feed

Everything still trades on the **paper** broker. Live trading with real money is Phase 5.

## What is new

| Piece | What it does |
|---|---|
| Live dashboard | One WebSocket (`/api/ws`, proxied by Next.js) pushes every firm event. The panels it affects refresh in ~0.3 s. A **LIVE** dot in the header; if the socket drops, the app polls `/api/events` every 2 s (**POLLING**) and reconnects with back-off. |
| Header | Equity and today's P&L everywhere; the kill switch never shrinks or leaves the screen on a phone. |
| Housekeeper | Wall-clock thread: approvals expire on time (= REJECT) and positions are reconciled with the broker every 60 s, also while agents are paused. |
| Telegram bot | Approval cards with ✅ Approve / ❌ Reject buttons, edited in place when decided anywhere. `/status`, `/pending`, `/pause`, `/kill KILL <reason>`. Only your chat id is obeyed; strangers are logged. Decisions go through the same code path as the dashboard, so hard risk rules are re-checked and everything is audited (`by = telegram:<user id>`). |
| Real-time feed | FYERS v3 data socket → ticks → bars (a bar reaches strategies only once it has closed) → strategies. Every tick price goes to the paper broker so stops and targets fill realistically. Prices also go to Redis (`firm:ltp`). |
| Event ordering fix | Bus events are now published **after** the database commit, so a listener (dashboard, Telegram) never reads a row that is not saved yet. |

## Screenshots (Docker stack, replay of synthetic 5-minute data, 2 strategy agents)

| # | Screen |
|---|---|
| 1 | `phase-4/1-agents-live.jpg`: agents page with the LIVE dot, last prices from the bar stream, per-agent stats by order tag, live activity |
| 2 | `phase-4/2-overview.jpg`: overview |
| 3 | `phase-4/3-approvals.jpg`: approval queue |
| 4 | `phase-4/4-risk-telegram-reconcile.jpg`: Telegram status card and the minute-by-minute reconciliation |
| 5–7 | `phase-4/5-mobile-overview.jpg`, `6-mobile-approvals.jpg`, `7-mobile-agents.jpg`: phone layout (iPhone 13) |

## Measured

- Reject an approval through the API while the approval page is open: the card disappears from the page **324 ms**
  later (pushed; the page's own polling is 15 s while live). Before Phase 4 this relied on 2–3 s polling.
- `GET /api/approvals` went from **1.7 s to 0.03 s**: it no longer waits for the trading cycle's lock (the
  housekeeper expires approvals instead).
- Checks: `ruff` clean; **192 tests pass**, coverage **95 %** (risk rules 100 %, paper broker 100 %, charges 100 %,
  engine 97 %, live feed 97 %, Telegram 86 %); `tsc` and `next build` pass; FYERS SDK 3.3.0 imports in the Docker image.

## Telegram flow (against a fake Telegram API: this build machine cannot reach api.telegram.org)

```
=== bot -> you ===
🟢 <b>BUY 102 SBIN</b>  (EQ_INTRADAY)
Agent <b>ST001</b> · confidence 0.60
Price ₹485.77 · stop ₹480.91 · target ₹495.49
Value ₹49,548.54
<i>fake buy</i>
Why you are asked: every trade needs approval (setting)
Approval #1 · proposal #1
⏳ Expires at 04:55:16 IST. No answer = REJECT.
[ ✅ Approve | ❌ Reject ]

=== you tap ✅ Approve -> popup ===
Approved ✅ order sent

=== card is edited in place ===
<b>✅ APPROVED</b> by telegram:4242 — via Telegram

=== /status ===
<b>▶️ RUNNING</b> · PAPER
Equity ₹9,99,968.97 · day P&amp;L -₹31.03 · total -₹31.03
Open positions: 1
  SBIN +102 @ ₹485.87 (unreal. -₹10.20)
```
(`<b>` / `<i>` are Telegram HTML formatting: they show as bold / italic in the app.)

## Known limits

- **Not tested against real Telegram or a real FYERS session** from here (network blocked). Both are covered by tests
  against fakes, and the FYERS adapter is checked against the real SDK's constructor and message keys. Try them first
  with the paper broker: Risk page → *Send test message*; Agents page → Feed *Live FYERS ticks* during market hours.
- An approve/reject click waits for the current trading cycle to finish (here ~2 s, because each cycle runs the
  strategies in the sandbox). The decision itself is never lost or doubled.
- The FYERS SDK pins very old dependencies, so the image installs it with `--no-deps` plus `requirements-fyers.txt`.
- The FYERS access token is valid for one day; the daily login flow comes in Phase 5.
