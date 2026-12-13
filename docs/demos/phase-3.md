# Phase 3 demo: agents, paper trading, approvals, kill switch

Everything runs on the **paper broker**. No real orders exist in this phase.

Run: `docker compose up -d --build`, open http://localhost:3000, then:
1. **Agents & paper trading**: create a strategy agent from a saved strategy, enable it, press *Start paper trading (replay)*.
2. Watch proposals → risk decisions → orders → fills in the live activity feed.
3. **Approval queue**: approve or reject trades the risk manager sent to you.
4. **Kill switch** (top right, always visible): type KILL. Reset it on **Risk settings** (type RESET).

The demo below used two EMA-crossover agents on synthetic `sample` 5-minute data: ST001 sized 5% of equity (auto-approved),
ST002 sized 10% (₹~1L per order) with the setting "ask me above ₹80,000", so its orders went to the approval queue.

| # | Screenshot | What it shows |
|---|------------|---------------|
| 1 | ![](phase-3/1-approval-queue.jpg) | Two trades waiting for the owner, with countdown, risk/reward and the risk manager's reason |
| 2 | ![](phase-3/2-agents.jpg) | Firm panel (equity, today/total P&L, exposure, market time), per-agent stats by order tag, live activity |
| 3 | ![](phase-3/3-orders-positions.jpg) | Positions, order book: entries, SL-M stop orders, one-cancels-other cancellations, reconcile status |
| 4 | ![](phase-3/4-risk-decisions.jpg) | Every proposal with its verdict (AUTO_APPROVE / NEEDS_HUMAN / REJECT) and reasons |
| 5 | ![](phase-3/5-risk-settings.jpg) | The owner's rules: 10% daily loss limit, 30% profit target (total account), "sure trade" confidence 0.8, unlimited trades |
| 6 | ![](phase-3/6-overview.jpg) | Overview with P&L, exposure, approvals waiting, latest activity |
| 7 | ![](phase-3/7-kill-switch-confirm.jpg) | Kill switch confirmation (type KILL) |
| 8 | ![](phase-3/8-kill-switch-done.jpg) | Result: positions squared off, agents stopped, trading halted |
| 9 | ![](phase-3/9-mobile-approvals.jpg) | Approval queue on a phone |
| 10 | ![](phase-3/10-audit-log.jpg) | Hash-chained audit log ("chain intact") and activity feed |

Bug found during this demo and fixed: rebuilding a container restarted the API, and the paper broker then cancelled open
stop-loss orders (screenshot 7 shows "process restarted (paper)" on two stops). Stop and target orders are now re-placed on
restart (`test_restart_keeps_protective_orders`).

## Risk rules (deterministic, no AI)

| Rule | Default | Result |
|------|---------|--------|
| Kill switch active | - | REJECT everything |
| Daily loss ≥ 10% of capital | 10% | confidence ≥ 0.8 → ask you; otherwise REJECT |
| Profit ≥ 30% of capital (total account; can switch to daily) | 30% | confidence ≥ 0.8 → ask you; otherwise REJECT |
| Trades per day | unlimited | optional cap |
| No stop-loss / stop on the wrong side | required | REJECT |
| Risk per trade, position size, total exposure, open positions | 2%, 20%, 200%, 10 | REJECT |
| Market hours (entries 09:15-15:00 IST), segment, block/allow lists, delivery short | on | REJECT |
| No pyramiding (already holding the symbol) | on | REJECT |
| Order above a ₹ amount / "approve every trade" | off | ask you |
| Live trading without a saved backtest | - | REJECT |
| Closing or reducing a position | - | always allowed (unless halted) |

No answer before the approval timer ends = REJECT. Approving re-checks the hard rules at that moment.

## Checks

- `pytest`: 177 tests pass; coverage 96% overall, risk rules 100%, paper broker 100%, audit 100%, backtest engine 97%,
  charges 100%.
- Agents run the same sandboxed strategy code that was backtested (`signals` mode in the sandbox container).
- Audit chain verified after the demo; tampering with any row is detected (`test_audit_detects_tampering`).

## Not in this phase

- Real-time feed: the replay feed steps through stored bars. FYERS WebSocket, Telegram approvals and WebSocket push to the
  dashboard come in Phase 4. Live trading (FYERS orders) needs Phase 5's live gate, login flow and static-IP checks; the
  FYERS order adapter exists and is tested against mocked responses only.
- The research agent (Claude) needs `ANTHROPIC_API_KEY`; it was tested with a fake client, not a real API call.
