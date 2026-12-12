"""The firm: wires the agents together and owns every side effect.

One cycle (a LangGraph graph, see graph.py), run once per closed bar:
    market data -> strategy agents -> research agent -> risk manager -> execution / approval queue -> monitor

Safety:
  * PAPER by default; this phase never builds a live broker (the live gate arrives in Phase 5)
  * kill switch: cancels every open order, squares off every position, stops all agents, rejects pending approvals,
    and blocks new trading until it is explicitly reset
  * every proposal, risk decision, approval, order, fill, setting change and kill-switch action is written to the
    hash-chained audit log and the activity feed
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from firm import audit
from firm.broker.base import Broker, BrokerOrder, Fill, OrderRequest, clean_tag
from firm.broker.paper import PaperBroker, _Pos
from firm.bus import EventBus
from firm.core.charges import ChargesCalculator
from firm.core.models import OrderType, Segment, Side, Timeframe, TradeProposal
from firm.db.models import (
    AgentEvent,
    AgentRow,
    ApprovalRow,
    BacktestRun,
    FillRow,
    KillSwitchEvent,
    OrderRow,
    ProposalRow,
    RiskDecisionRow,
    SettingRow,
    StrategyVersion,
)
from firm.risk.rules import AccountState, PositionView, RiskConfig, RiskDecision, Verdict, evaluate
from firm.sandbox.runner import run_job

from .execution import ExecutionAgent
from .live_feed import FyersTickSource, LiveFeed, TickSource
from .market_data import ReplayFeed
from .proposers import AgentSpec, ResearchAgent, StrategyAgent

log = logging.getLogger("firm")
IST = ZoneInfo("Asia/Kolkata")
OPEN = ("NEW", "PENDING", "PARTIAL")
SQUAREOFF = (15, 15)
LIVE_CONFIRM = "TRADE REAL MONEY"
ENTRY_TIMEOUT_TICKS = 3


def now_utc() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class Firm:
    def __init__(self, sf, bus: EventBus | None = None, broker: Broker | None = None, runner=run_job,
                 llm_client: Any = None, claude_model: str = "claude-sonnet-5-5", mode: str = "paper",
                 anthropic_api_key: str = "", fyers_app_id: str = "", fyers_access_token: str = "",
                 allow_live: bool = False):
        self.sf, self.bus = sf, bus or EventBus()
        self.runner, self.llm_client, self.claude_model, self.mode = runner, llm_client, claude_model, mode
        self.anthropic_api_key = anthropic_api_key
        self.lock = threading.RLock()
        self.risk_cfg = RiskConfig.model_validate(self._get("risk_config", {}))
        self.halted = bool(self._get("halted", False))
        self.broker = broker or PaperBroker(capital=self.risk_cfg.capital)
        self.paper_broker = self.broker
        self.allow_live = allow_live                        # MODE=live in .env (the UI confirmation is arm_live)
        self.live_since: datetime | None = None
        self.calc = ChargesCalculator()
        self.exec = ExecutionAgent(self.broker)
        self.fills: queue.Queue[tuple[BrokerOrder, Fill]] = queue.Queue()
        if hasattr(self.broker, "listeners"):
            self.broker.listeners.append(lambda o, f: self.fills.put((o, f)))
        self.feed: ReplayFeed | LiveFeed | None = None
        self.feed_info: dict[str, Any] = {}
        self.agents: dict[str, StrategyAgent | ResearchAgent] = {}
        self.running = False
        self.thread: threading.Thread | None = None
        self.step_s = 2.0
        self.tick_no = 0
        self.sim_now: datetime | None = None
        self.day: str | None = None
        self.day_start_equity = self.risk_cfg.capital
        self.squared: set[str] = set()
        self.entry_tick: dict[str, int] = {}
        self.owner: dict[str, str] = {}                     # symbol -> agent that opened the position
        self.last_reconcile: dict[str, Any] = {}
        self.fyers_app_id, self.fyers_token = fyers_app_id, fyers_access_token
        self.housekeeper: threading.Thread | None = None
        self.hk_stop = threading.Event()
        self.hk_last_reconcile = 0.0
        self._restore()
        from .graph import build_graph
        self.graph = build_graph(self)

    # ================================================================================== settings / logging
    def _get(self, key: str, default: Any) -> Any:
        with self.sf() as s:
            row = s.get(SettingRow, key)
            return row.value if row else default

    def _set(self, s, key: str, value: Any) -> None:
        row = s.get(SettingRow, key)
        if row:
            row.value = value
        else:
            s.add(SettingRow(key=key, value=value))

    def event(self, s, agent_id: str, kind: str, message: str, level: str = "info", data: dict | None = None) -> None:
        s.add(AgentEvent(agent_id=agent_id, kind=kind, message=message, level=level, data=data or {}))
        payload = {"message": message, "level": level, **(data or {})}
        after = s.info.get("after_commit")
        if after is None:
            self.bus.publish(kind, payload, agent_id=agent_id)
        else:                                   # publish once the row is committed, so readers can fetch it
            after.append(lambda: self.bus.publish(kind, payload, agent_id=agent_id))

    def note(self, agent_id: str, kind: str, message: str, level: str = "info", data: dict | None = None) -> None:
        with audit.tx(self.sf) as s:
            self.event(s, agent_id, kind, message, level, data)
            audit.append(s, agent_id, kind, "agent", agent_id, {"message": message, **(data or {})})

    def set_risk_config(self, cfg: RiskConfig, by: str = "dashboard") -> RiskConfig:
        with self.lock, audit.tx(self.sf) as s:
            old = self.risk_cfg.model_dump(mode="json")
            new = cfg.model_dump(mode="json")
            self._set(s, "risk_config", new)
            changed = {k: [old.get(k), v] for k, v in new.items() if old.get(k) != v}
            audit.append(s, by, "risk.config", "settings", "risk_config", {"changed": changed})
            self.event(s, "RISK", "config", f"risk settings changed: {', '.join(changed) or 'nothing'}", data={"changed": changed})
            self.risk_cfg = cfg
            if isinstance(self.broker, PaperBroker) and not self.broker.orders():
                self.broker.capital = cfg.capital
                self.day_start_equity = cfg.capital
        return cfg

    # ================================================================================== agents (config)
    def create_agent(self, kind: str, name: str, config: dict[str, Any], strategy_version_id: int | None = None,
                     by: str = "dashboard") -> dict[str, Any]:
        if kind not in ("strategy", "research"):
            raise ValueError("kind must be strategy or research")
        if not config.get("symbols"):
            raise ValueError("give at least one symbol")
        Timeframe(config.get("timeframe", "5m"))
        Segment(config.get("segment", "EQ_INTRADAY"))
        with self.lock, audit.tx(self.sf) as s:
            run_id = None
            if kind == "strategy":
                if not strategy_version_id or not s.get(StrategyVersion, strategy_version_id):
                    raise ValueError("pick a saved strategy version")
                run_id = s.scalar(select(BacktestRun.id).where(BacktestRun.strategy_version_id == strategy_version_id,
                                                                BacktestRun.status == "done").order_by(BacktestRun.id.desc()))
            n = (s.scalar(select(func.count()).select_from(AgentRow)) or 0) + 1
            aid = clean_tag(f"{'ST' if kind == 'strategy' else 'RS'}{n:03d}")
            while s.get(AgentRow, aid):
                n += 1
                aid = clean_tag(f"{'ST' if kind == 'strategy' else 'RS'}{n:03d}")
            row = AgentRow(id=aid, kind=kind, name=name.strip()[:120] or aid, strategy_version_id=strategy_version_id,
                           backtest_run_id=run_id, config=config, enabled=False, status="stopped")
            s.add(row)
            s.flush()
            audit.append(s, by, "agent.create", "agent", aid, {"kind": kind, "name": row.name, "config": config,
                                                               "strategy_version_id": strategy_version_id, "backtest_run_id": run_id})
            self.event(s, aid, "agent", f"agent {row.name} created" + ("" if run_id or kind == "research" else
                                                                      " (no saved backtest: paper only)"))
            return _agent_dict(row)

    def set_agent_enabled(self, aid: str, enabled: bool, by: str = "dashboard") -> dict[str, Any]:
        with self.lock, audit.tx(self.sf) as s:
            row = s.get(AgentRow, aid)
            if not row:
                raise KeyError("agent not found")
            if enabled and self.halted:
                raise ValueError("kill switch is active; reset it first")
            if enabled and self.mode == "live" and row.kind == "strategy" and not row.backtest_run_id:
                raise ValueError("a strategy cannot trade live without a saved backtest")
            row.enabled = enabled
            row.status = "running" if enabled and self.running else "stopped"
            audit.append(s, by, "agent.enable" if enabled else "agent.disable", "agent", aid, {})
            self.event(s, aid, "agent", f"agent {row.name} {'enabled' if enabled else 'disabled'}")
            self.agents.pop(aid, None)
            return _agent_dict(row)

    def _load_agents(self) -> None:
        self.agents = {}
        with self.sf() as s:
            for row in s.scalars(select(AgentRow).where(AgentRow.enabled.is_(True))):
                spec = AgentSpec(id=row.id, kind=row.kind, name=row.name, config=row.config)
                if row.kind == "strategy":
                    v = s.get(StrategyVersion, row.strategy_version_id)
                    if not v:
                        continue
                    spec.code = v.code_text
                    spec.params = {**v.params, **row.config.get("params", {})}
                    self.agents[row.id] = StrategyAgent(spec, self.runner)
                else:
                    self.agents[row.id] = ResearchAgent(spec, self.llm_client, self.claude_model, self.anthropic_api_key)

    # ================================================================================== run control
    def start(self, source: str = "sample", timeframe: str = "5m", days: int | None = None, step_seconds: float = 2.0,
              background: bool = True, by: str = "dashboard", feed: str = "replay",
              tick_source: TickSource | None = None) -> dict[str, Any]:
        """feed="replay": step through stored bars (any time of day). feed="live": real-time FYERS ticks during market
        hours; `source` is then where the warm-up history comes from. Both trade on the PAPER broker."""
        with self.lock:
            if self.halted:
                raise ValueError("kill switch is active; reset it first")
            if self.running:
                raise ValueError("already running")
            if self.mode == "live" and feed != "live":
                raise ValueError("LIVE mode trades on real-time FYERS ticks only (feed=live)")
            self._load_agents()
            if not self.agents:
                raise ValueError("enable at least one agent first")
            tf = Timeframe(timeframe)
            symbols = sorted({sym for a in self.agents.values() for sym in a.symbols})
            if feed == "live":
                src = tick_source or FyersTickSource(self.fyers_app_id, self.fyers_token)
                self.feed = LiveFeed.open(src, symbols, tf, warmup_source=source, warmup_days=days or 10)
                self.feed_info = {"source": source, "timeframe": tf.value, "symbols": symbols, "kind": "live"}
                self.step_s = max(0.2, float(step_seconds))
            elif feed == "replay":
                self.feed = ReplayFeed.load(source, symbols, tf, days)
                self.feed_info = {"source": source, "timeframe": tf.value, "symbols": symbols, "bars": len(self.feed.times),
                                  "start_index": self.feed.start_index, "kind": "replay"}
                self.step_s = max(0.0, float(step_seconds))
            else:
                raise ValueError("feed must be replay or live")
            self.running = True
            with audit.tx(self.sf) as s:
                for a in s.scalars(select(AgentRow).where(AgentRow.enabled.is_(True))):
                    a.status = "running"
                audit.append(s, by, "firm.start", "firm", "", {**self.feed_info, "agents": list(self.agents), "mode": self.mode})
                self.event(s, "FIRM", "firm", f"firm started ({self.mode.upper()}, {feed} {source} {tf.value}, {len(self.agents)} agents)")
            if background:
                self.thread = threading.Thread(target=self._loop, name="firm-loop", daemon=True)
                self.thread.start()
            return self.status()

    def stop(self, by: str = "dashboard", reason: str = "") -> None:
        with self.lock:
            was = self.running
            self.running = False
            if isinstance(self.feed, LiveFeed):
                self.feed.stop()
            with audit.tx(self.sf) as s:
                for a in s.scalars(select(AgentRow).where(AgentRow.status == "running")):
                    a.status = "stopped"
                if was:
                    audit.append(s, by, "firm.stop", "firm", "", {"reason": reason})
                    self.event(s, "FIRM", "firm", "firm stopped" + (f": {reason}" if reason else ""))

    def _loop(self) -> None:
        while self.running:
            t0 = time.monotonic()
            try:
                out = self.step()
                if out.get("done"):
                    self.stop(by="system", reason="replay finished")
                    break
            except Exception as e:                                          # noqa: BLE001 - keep the firm alive
                log.exception("cycle failed")
                self.note("FIRM", "error", f"cycle failed: {e}", level="error")
            time.sleep(max(0.0, self.step_s - (time.monotonic() - t0)))

    def step(self) -> dict[str, Any]:
        with self.lock:
            if self.halted:
                return {"done": True}
            return self.graph.invoke({"proposals": [], "approved": [], "notes": []})

    # ================================================================================== graph nodes
    def node_market(self) -> dict[str, Any]:
        assert self.feed is not None
        if isinstance(self.feed, LiveFeed):
            return self._market_live(self.feed)
        tick = self.feed.next()
        if tick is None:
            return {"done": True}
        self.tick_no += 1
        self._set_clock(_aware(tick.ts))
        for sym, b in tick.bars.items():
            path = [b["open"], b["low"], b["high"]] if b["close"] >= b["open"] else [b["open"], b["high"], b["low"]]
            for px in [*path, b["close"]]:
                if hasattr(self.broker, "on_price"):
                    self.broker.on_price(sym, px, tick.ts)
        self.bus.set_prices({s: b["close"] for s, b in tick.bars.items()})
        self.bus.publish("bar", {"ts": tick.ts.isoformat(), "bars": tick.bars}, agent_id="MARKET")
        return {"done": False, "ts": tick.ts.isoformat()}

    def _set_clock(self, now: datetime) -> None:
        self.sim_now = now
        day = now.astimezone(IST).date().isoformat()
        if day != self.day:
            self.day, self.squared = day, set()
            self.day_start_equity = self._equity()

    def _market_live(self, feed: LiveFeed) -> dict[str, Any]:
        """Every tick price goes to the paper broker; strategies only run when a bar has closed."""
        self.tick_no += 1
        self._set_clock(now_utc())                          # live: the risk rules use the real clock
        last: dict[str, float] = {}
        for sym, px, ts in feed.drain_prices():
            if hasattr(self.broker, "on_price"):
                self.broker.on_price(sym, px, ts)
            last[sym] = px
        self.bus.set_prices(last)
        if feed.done:
            return {"done": True}
        tick = feed.next()
        if tick is None:
            return {"done": False, "idle": True}
        self.bus.publish("bar", {"ts": tick.ts.isoformat(), "bars": tick.bars}, agent_id="MARKET")
        return {"done": False, "ts": tick.ts.isoformat()}

    def node_strategies(self) -> list[TradeProposal]:
        out: list[TradeProposal] = []
        held = self._held()
        eq = self._equity()
        for aid, a in self.agents.items():
            if not isinstance(a, StrategyAgent):
                continue
            if self.feed and a.timeframe.value != self.feed_info.get("timeframe"):
                continue
            try:
                props, notes = a.propose(self.feed, held, eq)            # type: ignore[arg-type]
                out.extend(props)
                for n in notes:
                    self.note(aid, "note", n)
                self._agent_ok(aid)
            except Exception as e:                                      # noqa: BLE001
                self._agent_error(aid, str(e))
        return out

    def node_research(self) -> list[TradeProposal]:
        out: list[TradeProposal] = []
        for aid, a in self.agents.items():
            if not isinstance(a, ResearchAgent) or not a.due():
                continue
            try:
                props, notes = a.propose(self.feed, self._account_view())  # type: ignore[arg-type]
                out.extend(props)
                msg = a.last_summary or "no summary"
                self.note(aid, "research", f"research: {len(props)} proposal(s). {msg[:400]}",
                          data={"usage": dict(a.usage), "notes": notes})
                self._agent_ok(aid)
            except Exception as e:                                      # noqa: BLE001
                self._agent_error(aid, f"{type(e).__name__}: {e}")
        return out

    def node_risk(self, proposals: list[TradeProposal]) -> list[int]:
        approved = []
        for p in proposals:
            pid, d = self.submit_proposal(p)
            if d.verdict is Verdict.AUTO_APPROVE:
                approved.append(pid)
        return approved

    def node_execute(self, approved: list[int]) -> None:
        for pid in approved:
            self.execute(pid, by="RISK")

    def node_monitor(self) -> None:
        self.sync_orders()
        self.cancel_stale_entries()
        self.protect_entries()
        self.cancel_orphan_protection()
        self.squareoff_if_due()
        self.sync_orders()
        self.expire_approvals()
        if self.tick_no % 10 == 0:
            self.reconcile()
        f = self.broker.funds()
        self.bus.publish("status", {"equity": f.get("equity"), "day_pnl": round(self._equity() - self.day_start_equity, 2),
                                    "tick": self.tick_no, "sim_time": self.sim_now.isoformat() if self.sim_now else None},
                         agent_id="MONITOR")

    # ================================================================================== risk + approvals
    def _held(self) -> dict[str, int]:
        return {p.symbol: p.qty for p in self.broker.positions() if p.qty}

    def _equity(self) -> float:
        f = self.broker.funds()
        return float(f.get("equity", self.risk_cfg.capital))

    def _account_view(self) -> dict[str, Any]:
        eq = self._equity()
        return {"equity": round(eq, 2), "day_pnl": round(eq - self.day_start_equity, 2),
                "positions": {p.symbol: {"qty": p.qty, "avg": p.avg_price, "ltp": p.ltp} for p in self.broker.positions() if p.qty},
                "limits": {"daily_loss_limit_pct": self.risk_cfg.daily_loss_limit_pct, "profit_target_pct": self.risk_cfg.profit_target_pct,
                           "max_position_pct": self.risk_cfg.max_position_pct, "max_risk_per_trade_pct": self.risk_cfg.max_risk_per_trade_pct,
                           "capital": self.risk_cfg.capital}}

    def account_state(self, p: TradeProposal) -> AccountState:
        eq = self._equity()
        positions = {x.symbol: PositionView(x.symbol, x.qty, x.avg_price, x.ltp) for x in self.broker.positions() if x.qty}
        has_bt = True
        with self.sf() as s:
            row = s.get(AgentRow, p.agent_id)
            if row is not None and row.kind == "strategy":
                has_bt = row.backtest_run_id is not None
            day0 = datetime.fromisoformat(self.day).replace(tzinfo=IST) if self.day else None
            trades = s.scalar(select(func.count()).select_from(OrderRow).where(
                OrderRow.purpose == "entry", OrderRow.created_at >= (day0 or now_utc()).astimezone(UTC))) or 0
        return AccountState(now=self.sim_now or now_utc(), realized_today=eq - self.day_start_equity,
                            total_pnl=eq - self.risk_cfg.capital, positions=positions, trades_today=trades,
                            halted=self.halted, live=self.broker.live, has_backtest=has_bt,
                            ltp=self._ltp(p.symbol))

    def submit_proposal(self, p: TradeProposal) -> tuple[int, RiskDecision]:
        """Persist a proposal, run the deterministic risk manager, queue for approval if needed."""
        with self.lock:
            st = self.account_state(p)
            d = evaluate(p, st, self.risk_cfg)
            with audit.tx(self.sf) as s:
                status = {Verdict.REJECT: "rejected", Verdict.AUTO_APPROVE: "approved", Verdict.NEEDS_HUMAN: "needs_human"}[d.verdict]
                row = ProposalRow(agent_id=p.agent_id, symbol=p.symbol, side=p.side.value, qty=p.qty,
                                  payload=p.model_dump(mode="json"), ltp=st.ltp, status=status)
                s.add(row)
                s.flush()
                snap = {"equity": round(self._equity(), 2), "day_pnl": round(st.day_pnl, 2), "total_pnl": round(st.total_pnl, 2),
                        "positions": {k: v.qty for k, v in st.positions.items()}, "sim_time": st.now.isoformat()}
                s.add(RiskDecisionRow(proposal_id=row.id, verdict=d.verdict.value, reasons=d.reasons,
                                      checks=[c.model_dump() for c in d.checks], state=snap,
                                      config=self.risk_cfg.model_dump(mode="json")))
                audit.append(s, p.agent_id, "proposal", "proposal", row.id, p.model_dump(mode="json"))
                audit.append(s, "RISK", f"risk.{d.verdict.value.lower()}", "proposal", row.id, {"reasons": d.reasons, "state": snap})
                side = "BUY" if p.side is Side.BUY else "SELL"
                self.event(s, p.agent_id, "proposal", f"proposed {side} {p.qty} {p.symbol} @ {p.entry or st.ltp} "
                           f"(conf {p.confidence:.2f}): {p.rationale[:160]}", data={"proposal_id": row.id})
                lvl = "warn" if d.verdict is Verdict.REJECT else "info"
                self.event(s, "RISK", "risk", f"#{row.id} {d.verdict.value}: {'; '.join(d.reasons)[:300]}", level=lvl,
                           data={"proposal_id": row.id, "verdict": d.verdict.value})
                if d.verdict is Verdict.NEEDS_HUMAN:
                    ap = ApprovalRow(proposal_id=row.id, reasons=d.reasons,
                                     expires_at=now_utc() + timedelta(seconds=self.risk_cfg.approval_ttl_s))
                    s.add(ap)
                    s.flush()
                    audit.append(s, "RISK", "approval.request", "approval", ap.id, {"proposal_id": row.id, "expires_at": ap.expires_at})
                    self.event(s, "RISK", "approval", f"approval needed for #{row.id}: {side} {p.qty} {p.symbol}",
                               data={"approval_id": ap.id, "proposal_id": row.id, "status": "PENDING"})
                return row.id, d

    def decide(self, approval_id: int, approve: bool, by: str = "dashboard", note: str = "") -> dict[str, Any]:
        with self.lock:
            self.expire_approvals()
            with audit.tx(self.sf) as s:
                ap = s.get(ApprovalRow, approval_id)
                if not ap:
                    raise KeyError("approval not found")
                if ap.status != "PENDING":
                    raise ValueError(f"approval is already {ap.status}")
                prop = s.get(ProposalRow, ap.proposal_id)
                assert prop is not None
                p = TradeProposal.model_validate(prop.payload)
            recheck = None
            if approve:                                    # the hard rules must still pass at the time of approval
                d = evaluate(p, self.account_state(p), self.risk_cfg)
                if d.verdict is Verdict.REJECT:
                    recheck = d.reasons
            with audit.tx(self.sf) as s:
                ap = s.get(ApprovalRow, approval_id)
                prop = s.get(ProposalRow, ap.proposal_id)
                ok = approve and not recheck
                ap.status = "APPROVED" if ok else "REJECTED"
                ap.decided_at, ap.decided_by = now_utc(), by
                ap.note = (note or "") + (f" | blocked at approval: {'; '.join(recheck)}" if recheck else "")
                prop.status = "approved" if ok else "rejected"
                audit.append(s, by, "approval.approve" if ok else "approval.reject", "approval", ap.id,
                             {"proposal_id": prop.id, "note": ap.note, "requested": "approve" if approve else "reject"})
                self.event(s, "HUMAN", "approval", f"#{prop.id} {'approved' if ok else 'rejected'} by {by}" +
                           (f" (risk re-check failed: {'; '.join(recheck)})" if recheck else ""),
                           data={"approval_id": ap.id, "proposal_id": prop.id, "status": ap.status})
                pid = prop.id
            if ok:
                self.execute(pid, by=by)
            return self.approval(approval_id)

    def expire_approvals(self) -> int:
        n = 0
        with self.lock, audit.tx(self.sf) as s:
            for ap in s.scalars(select(ApprovalRow).where(ApprovalRow.status == "PENDING")):
                if _aware(ap.expires_at) <= now_utc():
                    ap.status, ap.decided_at, ap.decided_by = "EXPIRED", now_utc(), "system"
                    prop = s.get(ProposalRow, ap.proposal_id)
                    if prop:
                        prop.status = "expired"
                    audit.append(s, "system", "approval.expire", "approval", ap.id, {"proposal_id": ap.proposal_id})
                    self.event(s, "RISK", "approval", f"approval for #{ap.proposal_id} expired: treated as REJECT", level="warn",
                               data={"approval_id": ap.id, "proposal_id": ap.proposal_id, "status": "EXPIRED"})
                    n += 1
        return n

    # ================================================================================== execution
    def execute(self, pid: int, by: str = "RISK") -> dict[str, Any] | None:
        with self.lock:
            with self.sf() as s:
                prop = s.get(ProposalRow, pid)
                if not prop or prop.status != "approved":
                    return None
                p = TradeProposal.model_validate(prop.payload)
            if self.halted:
                with audit.tx(self.sf) as s:
                    s.get(ProposalRow, pid).status = "failed"
                    audit.append(s, "EXECUTION", "order.blocked", "proposal", pid, {"reason": "kill switch"})
                return None
            held = self._held().get(p.symbol, 0)
            closing = bool(held) and ((held > 0) != (p.side is Side.BUY))
            otype = p.order_type if p.order_type in (OrderType.MARKET, OrderType.LIMIT) else OrderType.MARKET
            tag = clean_tag(self.owner.get(p.symbol, p.agent_id) if closing else p.agent_id)
            req = OrderRequest(symbol=p.symbol, side=p.side, qty=p.qty, tag=tag,
                               segment=p.segment, order_type=otype,
                               limit_price=p.entry if otype is OrderType.LIMIT else None, client_id=f"p{pid}")
            return self._place(req, proposal_id=pid, agent_id=p.agent_id, purpose="exit" if closing else "entry", by=by)

    def _place(self, req: OrderRequest, proposal_id: int | None, agent_id: str, purpose: str, by: str) -> dict[str, Any]:
        with audit.tx(self.sf) as s:
            existing = s.scalar(select(OrderRow).where(OrderRow.client_id == req.client_id))
            if existing:
                return _order_dict(existing)
            row = OrderRow(client_id=req.client_id, proposal_id=proposal_id, agent_id=agent_id, broker=self.broker.name,
                           symbol=req.symbol, side=req.side.value, qty=req.qty, order_type=req.order_type.value,
                           segment=req.segment.value, tag=req.tag, limit_price=req.limit_price,
                           trigger_price=req.trigger_price, status="NEW", purpose=purpose)
            s.add(row)
            s.flush()
            oid = row.id
            audit.append(s, "EXECUTION", "order.submit", "order", oid, {**_order_dict(row), "approved_by": by})
        bo, attempts, err = self.exec.submit(req)
        with audit.tx(self.sf) as s:
            row = s.get(OrderRow, oid)
            row.attempts = attempts
            if bo is None:
                row.status, row.message = "REJECTED", err[:500]
            else:
                row.broker_order_id = bo.order_id
                row.status, row.filled_qty, row.avg_price, row.message = bo.status.value, bo.filled_qty, bo.avg_price, bo.message
                if not hasattr(self.broker, "listeners"):  # polled broker: sync_orders records the fills from the book
                    row.filled_qty, row.avg_price = 0, None
                    if row.status in ("FILLED", "PARTIAL"):
                        row.status = "PENDING"
            if proposal_id and purpose in ("entry", "exit"):
                prop = s.get(ProposalRow, proposal_id)
                if prop:
                    prop.status = "failed" if row.status == "REJECTED" else "executed"
            if purpose == "entry" and row.status != "REJECTED":
                self.entry_tick[row.client_id] = self.tick_no
            act = "order.rejected" if row.status == "REJECTED" else "order.placed"
            audit.append(s, "EXECUTION", act, "order", oid, _order_dict(row))
            self.event(s, row.tag, "order", f"{purpose} {row.side} {row.qty} {row.symbol} {row.order_type}: {row.status}"
                       + (f" ({row.message})" if row.message else ""), level="warn" if row.status == "REJECTED" else "info",
                       data={"order_id": oid})
            out = _order_dict(row)
        self.sync_orders()
        return out

    # ================================================================================== monitor
    def sync_orders(self) -> None:
        """Pull order status from the broker, record fills (partial fills included)."""
        with self.lock:
            book = {o.order_id: o for o in self.broker.orders()}
            new_fills: list[tuple[BrokerOrder, Fill]] = []
            while True:
                try:
                    new_fills.append(self.fills.get_nowait())
                except queue.Empty:
                    break
            with audit.tx(self.sf) as s:
                for row in s.scalars(select(OrderRow).where(OrderRow.status.in_(OPEN), OrderRow.broker_order_id.is_not(None),
                                                         OrderRow.broker == self.broker.name)):
                    bo = book.get(row.broker_order_id or "")
                    if bo and not hasattr(self.broker, "listeners") and bo.filled_qty > row.filled_qty:
                        new_fills.append((bo, self._fill_from_book(row, bo)))   # polled broker: fill = qty delta
                    if bo and (bo.status.value != row.status or bo.filled_qty != row.filled_qty):
                        old = row.status
                        row.status, row.filled_qty, row.avg_price = bo.status.value, bo.filled_qty, bo.avg_price
                        row.message = bo.message or row.message
                        if old != row.status:
                            audit.append(s, "MONITOR", "order.status", "order", row.id, {"from": old, "to": row.status,
                                                                                         "filled": row.filled_qty})
                for bo, f in new_fills:
                    row = s.scalar(select(OrderRow).where(OrderRow.broker_order_id == f.order_id))
                    agent = row.agent_id if row else bo.tag
                    s.add(FillRow(order_id=row.id if row else None, broker_order_id=f.order_id, agent_id=agent, symbol=f.symbol,
                                  side=f.side.value, qty=f.qty, price=f.price, charges=f.charges, segment=bo.segment.value, ts=f.ts))
                    if row and row.purpose == "entry":
                        self.owner[f.symbol] = row.agent_id
                    audit.append(s, "BROKER", "fill", "order", row.id if row else f.order_id,
                                 {"symbol": f.symbol, "side": f.side.value, "qty": f.qty, "price": f.price, "charges": f.charges})
                    self.event(s, row.tag if row else bo.tag, "fill", f"filled {f.side.value} {f.qty} {f.symbol} @ {f.price}"
                               + (f" ({row.purpose})" if row else ""), data={"order_id": row.id if row else None})

    def _fill_from_book(self, row: OrderRow, bo: BrokerOrder) -> Fill:
        """A broker without push callbacks (FYERS REST): the new fill is the growth of filled_qty; its price follows
        from the change of the average price. Charges are our estimate (the contract note is the final word)."""
        delta = bo.filled_qty - row.filled_qty
        avg_new, avg_old = bo.avg_price or 0.0, row.avg_price or 0.0
        px = (avg_new * bo.filled_qty - avg_old * row.filled_qty) / delta if avg_old and row.filled_qty else avg_new
        px = round(px or avg_new or self._ltp(bo.symbol) or 0.0, 2)
        ch = round(self.calc.order(Segment(row.segment), Side(row.side), delta, px).total, 2) if px else 0.0
        return Fill(order_id=bo.order_id, symbol=row.symbol, side=Side(row.side), qty=delta, price=px, ts=now_utc(), charges=ch)

    def _ltp(self, symbol: str) -> float | None:
        px = self.broker.ltp(symbol) if hasattr(self.broker, "ltp") else None
        if not px and isinstance(self.feed, LiveFeed):
            px = self.feed.ltp.get(symbol)
        return px or None

    def protect_entries(self) -> None:
        """After an entry fills (fully, or partially and then cancelled), place its stop-loss and target orders."""
        with self.sf() as s:
            rows = list(s.scalars(select(OrderRow).where(OrderRow.purpose == "entry", OrderRow.filled_qty > 0,
                                                         OrderRow.status.in_(("FILLED", "CANCELLED")),
                                                         OrderRow.broker == self.broker.name)))
            todo = []
            for r in rows:
                if s.scalar(select(func.count()).select_from(OrderRow).where(OrderRow.client_id.in_((f"{r.client_id}s", f"{r.client_id}t")))):
                    continue
                prop = s.get(ProposalRow, r.proposal_id) if r.proposal_id else None
                if prop:
                    todo.append((r.client_id, r.proposal_id, r.agent_id, r.symbol, Side(r.side), r.filled_qty, Segment(r.segment),
                                 TradeProposal.model_validate(prop.payload)))
        held = self._held()
        for cid, pid, agent, sym, side, qty, seg, p in todo:
            if not held.get(sym):
                continue
            exit_side = Side.SELL if side is Side.BUY else Side.BUY
            qty = min(qty, abs(held[sym]))
            if p.stop_loss:
                self._place(OrderRequest(symbol=sym, side=exit_side, qty=qty, tag=clean_tag(agent), segment=seg,
                                         order_type=OrderType.SL_M, trigger_price=p.stop_loss, client_id=f"{cid}s"),
                            pid, agent, "stop", by="MONITOR")
            if p.target:
                self._place(OrderRequest(symbol=sym, side=exit_side, qty=qty, tag=clean_tag(agent), segment=seg,
                                         order_type=OrderType.LIMIT, limit_price=p.target, client_id=f"{cid}t"),
                            pid, agent, "target", by="MONITOR")

    def cancel_stale_entries(self) -> None:
        with self.sf() as s:
            stale = [(r.id, r.broker_order_id, r.client_id) for r in s.scalars(select(OrderRow).where(
                OrderRow.purpose == "entry", OrderRow.status.in_(("PENDING", "PARTIAL")), OrderRow.broker == self.broker.name))
                if self.tick_no - self.entry_tick.get(r.client_id, self.tick_no) >= ENTRY_TIMEOUT_TICKS]
        for oid, boid, _ in stale:
            if boid:
                self._cancel(oid, boid, "entry not filled in time")

    def cancel_orphan_protection(self) -> None:
        """OCO: once a position is flat (stop or target or an exit filled), cancel the remaining protective orders."""
        held = self._held()
        with self.sf() as s:
            rows = [(r.id, r.broker_order_id, r.symbol) for r in s.scalars(select(OrderRow).where(
                OrderRow.purpose.in_(("stop", "target")), OrderRow.status.in_(("PENDING", "PARTIAL")),
                OrderRow.broker == self.broker.name))]
        for oid, boid, sym in rows:
            if not held.get(sym) and boid:
                self._cancel(oid, boid, "position closed (one-cancels-other)")

    def _cancel(self, oid: int, boid: str, reason: str) -> None:
        bo, err = self.exec.cancel(boid)
        with audit.tx(self.sf) as s:
            row = s.get(OrderRow, oid)
            if bo:
                row.status, row.filled_qty = bo.status.value, bo.filled_qty
            row.message = (reason if not err else f"{reason}; cancel failed: {err}")[:500]
            audit.append(s, "EXECUTION", "order.cancel", "order", oid, {"reason": reason, "error": err})
            self.event(s, row.tag, "order", f"cancelled {row.purpose} {row.side} {row.qty} {row.symbol}: {reason}",
                       level="warn" if err else "info", data={"order_id": oid})

    def squareoff_if_due(self) -> None:
        if not self.sim_now or self.day in self.squared:
            return
        t = self.sim_now.astimezone(IST)
        if (t.hour, t.minute) < SQUAREOFF:
            return
        self.squared.add(self.day or "")
        intraday = [p for p in self.broker.positions() if p.qty and p.segment is Segment.EQ_INTRADAY]
        self._flatten([p.symbol for p in intraday], "squareoff", "intraday square-off at 15:15")

    def _flatten(self, symbols: list[str], purpose: str, reason: str) -> None:
        with self.sf() as s:
            open_rows = [(r.id, r.broker_order_id) for r in s.scalars(select(OrderRow).where(
                OrderRow.status.in_(("PENDING", "PARTIAL")), OrderRow.symbol.in_(symbols)))]
        for oid, boid in open_rows:
            if boid:
                self._cancel(oid, boid, reason)
        stamp = f"{int(time.time() * 1000)}"
        for p in self.broker.positions():
            if p.qty and p.symbol in symbols:
                agent = self.owner.get(p.symbol, "MONITOR")
                self._place(OrderRequest(symbol=p.symbol, side=Side.SELL if p.qty > 0 else Side.BUY, qty=abs(p.qty),
                                         tag=clean_tag(agent), segment=p.segment, client_id=f"{purpose[:2]}{stamp}{p.symbol}"[:40]),
                            None, agent, purpose, by="MONITOR")

    def reconcile(self) -> dict[str, Any]:
        """Positions implied by our recorded fills vs the broker's positions. Any mismatch is flagged."""
        with self.sf() as s:
            book: dict[str, _Pos] = defaultdict(lambda: _Pos(Segment.EQ_INTRADAY))
            q = select(FillRow).join(OrderRow, FillRow.order_id == OrderRow.id).where(OrderRow.broker == self.broker.name)
            if self.mode == "live" and self.live_since:
                q = q.where(FillRow.ts >= self.live_since)
            for f in s.scalars(q.order_by(FillRow.id)):
                book[f.symbol].apply(Side(f.side), f.qty, f.price)
        ours = {k: v.qty for k, v in book.items() if v.qty}
        theirs = self._held()
        diff = {k: {"ours": ours.get(k, 0), "broker": theirs.get(k, 0)} for k in set(ours) | set(theirs)
                if ours.get(k, 0) != theirs.get(k, 0)}
        self.last_reconcile = {"ts": now_utc().isoformat(), "ok": not diff, "diff": diff, "positions": len(theirs)}
        if diff:
            self.note("MONITOR", "reconcile", f"position mismatch with broker: {diff}", level="error", data={"diff": diff})
        return self.last_reconcile

    # ================================================================================== wall-clock housekeeping
    def housekeep_once(self, reconcile_every_s: float = 60.0) -> None:
        """Runs on wall-clock time, whether or not the trading loop is running: approvals expire on time (expired =
        REJECT) and positions are reconciled with the broker every minute."""
        with self.lock:
            self.expire_approvals()
            if time.monotonic() - self.hk_last_reconcile >= reconcile_every_s:
                self.hk_last_reconcile = time.monotonic()
                self.sync_orders()
                rec = self.reconcile()
                f = self.broker.funds()
                self.bus.publish("status", {"equity": f.get("equity"), "day_pnl": round(self._equity() - self.day_start_equity, 2),
                                            "tick": self.tick_no, "reconcile_ok": rec["ok"], "running": self.running,
                                            "halted": self.halted}, agent_id="MONITOR")

    def start_housekeeper(self, interval_s: float = 2.0, reconcile_every_s: float = 60.0) -> None:
        if self.housekeeper is not None and self.housekeeper.is_alive():
            return
        self.hk_stop.clear()

        def run() -> None:
            while not self.hk_stop.wait(interval_s):
                try:
                    self.housekeep_once(reconcile_every_s)
                except Exception:                                   # noqa: BLE001 - never let housekeeping die
                    log.exception("housekeeping failed")
        self.housekeeper = threading.Thread(target=run, name="firm-housekeeper", daemon=True)
        self.housekeeper.start()

    def stop_housekeeper(self) -> None:
        self.hk_stop.set()

    # ================================================================================== LIVE gate
    def live_blockers(self) -> list[str]:
        """Everything that must be true before real money can be traded (the dashboard shows this list)."""
        out = []
        if not self.allow_live:
            out.append("MODE=live is not set in .env")
        if self.running:
            out.append("pause the agents first")
        if self.halted:
            out.append("the kill switch is active: reset it first")
        with self.sf() as s:
            bad = [a.id for a in s.scalars(select(AgentRow).where(AgentRow.enabled.is_(True), AgentRow.kind == "strategy"))
                   if not a.backtest_run_id]
        if bad:
            out.append(f"strategy agents without a saved backtest are enabled: {', '.join(bad)}")
        return out

    def arm_live(self, broker: Broker, confirm: str, by: str = "dashboard", extra_blockers: list[str] | None = None) -> dict[str, Any]:
        with self.lock:
            if self.mode == "live":
                raise ValueError("LIVE is already armed")
            blockers = [*(extra_blockers or []), *self.live_blockers()]
            if not getattr(broker, "live", False):
                blockers.append("the broker is not a live broker")
            if confirm != LIVE_CONFIRM:
                blockers.append(f"type exactly: {LIVE_CONFIRM}")
            if blockers:
                with audit.tx(self.sf) as s:
                    audit.append(s, by, "live.arm_refused", "firm", "", {"blockers": blockers})
                raise ValueError("cannot go live: " + "; ".join(blockers))
            with audit.tx(self.sf) as s:                  # paper orders stay with the paper broker; stop tracking them
                for row in s.scalars(select(OrderRow).where(OrderRow.status.in_(OPEN), OrderRow.broker == self.paper_broker.name)):
                    row.status, row.message = "CANCELLED", "switched to LIVE"
            self.broker, self.exec, self.mode = broker, ExecutionAgent(broker), "live"
            self.live_since = now_utc()
            self.squared, self.entry_tick, self.owner = set(), {}, {}
            self.day_start_equity = self._equity()
            with audit.tx(self.sf) as s:
                audit.append(s, by, "live.arm", "firm", "", {"broker": broker.name, "equity": self.day_start_equity})
                self.event(s, "FIRM", "live", f"LIVE TRADING ARMED by {by}: real orders go to {broker.name}", level="warn")
            return self.status()

    def disarm_live(self, by: str = "dashboard", reason: str = "") -> dict[str, Any]:
        """Back to paper. Only when flat with no open orders: use the kill switch to get flat first."""
        with self.lock:
            if self.mode != "live":
                raise ValueError("LIVE is not armed")
            if self.running:
                raise ValueError("pause the agents first")
            open_pos = [p.symbol for p in self.broker.positions() if p.qty]
            open_orders = [o.order_id for o in self.broker.orders() if o.status.is_open]
            if open_pos or open_orders:
                raise ValueError(f"not flat (positions {open_pos}, open orders {len(open_orders)}): use the kill switch first")
            self.broker, self.exec, self.mode, self.live_since = self.paper_broker, ExecutionAgent(self.paper_broker), "paper", None
            self.day_start_equity = self._equity()
            with audit.tx(self.sf) as s:
                audit.append(s, by, "live.disarm", "firm", "", {"reason": reason})
                self.event(s, "FIRM", "live", f"back to PAPER (by {by})" + (f": {reason}" if reason else ""))
            return self.status()

    # ================================================================================== kill switch
    def kill(self, by: str = "dashboard", reason: str = "") -> dict[str, Any]:
        with self.lock:
            self.running = False
            self.halted = True
            with audit.tx(self.sf) as s:
                self._set(s, "halted", True)
                audit.append(s, by, "killswitch.activate", "firm", "", {"reason": reason})
            cancelled, flattened, errors = 0, 0, []
            for o in self.broker.orders():
                if o.status.is_open:
                    bo, err = self.exec.cancel(o.order_id)
                    cancelled += bo is not None
                    if err:
                        errors.append(err)
            positions = [p for p in self.broker.positions() if p.qty]
            stamp = f"{int(time.time() * 1000)}"
            for p in positions:
                agent = self.owner.get(p.symbol, "KILLSWITCH")
                req = OrderRequest(symbol=p.symbol, side=Side.SELL if p.qty > 0 else Side.BUY, qty=abs(p.qty),
                                   tag=clean_tag(agent), segment=p.segment, client_id=f"ks{stamp}{p.symbol}"[:40])
                o = self._place(req, None, agent, "killswitch", by=by)
                flattened += o["status"] != "REJECTED"
                if o["status"] == "REJECTED":
                    errors.append(f"{p.symbol}: {o['message']}")
            self.sync_orders()
            if self.broker.live and [p for p in self.broker.positions() if p.qty]:
                try:                                       # last resort: the broker's own "exit all positions"
                    self.broker.square_off_all(tag="KILLSWITCH")
                except Exception as e:                     # noqa: BLE001
                    errors.append(f"exit all: {e}")
            with audit.tx(self.sf) as s:
                for row in s.scalars(select(OrderRow).where(OrderRow.status.in_(OPEN))):
                    row.status, row.message = "CANCELLED", "kill switch"
                for ap in s.scalars(select(ApprovalRow).where(ApprovalRow.status == "PENDING")):
                    ap.status, ap.decided_at, ap.decided_by, ap.note = "REJECTED", now_utc(), "system", "kill switch"
                    prop = s.get(ProposalRow, ap.proposal_id)
                    if prop:
                        prop.status = "rejected"
                for a in s.scalars(select(AgentRow)):
                    a.enabled, a.status = False, "stopped"
                left = [p.symbol for p in self.broker.positions() if p.qty]
                result = {"cancelled_orders": cancelled, "squared_off": flattened, "positions_left": left, "errors": errors}
                s.add(KillSwitchEvent(action="ACTIVATE", by=by, reason=reason, result=result))
                audit.append(s, by, "killswitch.done", "firm", "", result)
                self.event(s, "FIRM", "killswitch", f"KILL SWITCH by {by}: {cancelled} orders cancelled, {flattened} positions "
                           f"squared off, all agents stopped" + (f"; NOT FLAT: {left}" if left else ""),
                           level="error", data=result)
            self.agents = {}
            return result

    def reset_kill(self, by: str = "dashboard", reason: str = "") -> None:
        with self.lock, audit.tx(self.sf) as s:
            self.halted = False
            self._set(s, "halted", False)
            s.add(KillSwitchEvent(action="RESET", by=by, reason=reason, result={}))
            audit.append(s, by, "killswitch.reset", "firm", "", {"reason": reason})
            self.event(s, "FIRM", "killswitch", f"kill switch reset by {by}; agents stay disabled until you enable them")

    # ================================================================================== startup
    def _restore(self) -> None:
        """Paper: rebuild positions from stored fills; orders that were open when the process stopped are cancelled."""
        if not isinstance(self.broker, PaperBroker):
            return
        with audit.tx(self.sf) as s:
            fills = list(s.scalars(select(FillRow).order_by(FillRow.id)))
            if fills:
                self.broker.restore([Fill(order_id=f.broker_order_id, symbol=f.symbol, side=Side(f.side), qty=f.qty, price=f.price,
                                          ts=f.ts, charges=f.charges) for f in fills],
                                    {f.symbol: Segment(f.segment) for f in fills})
                for f in fills:
                    if f.side and f.agent_id:
                        self.owner.setdefault(f.symbol, f.agent_id)
            stale = list(s.scalars(select(OrderRow).where(OrderRow.status.in_(OPEN))))
            resubmitted = 0
            for row in stale:                               # keep stop-loss / target protection alive across restarts
                remaining = row.qty - row.filled_qty
                if row.purpose in ("stop", "target") and remaining > 0:
                    bo = self.broker.place_order(OrderRequest(
                        symbol=row.symbol, side=Side(row.side), qty=remaining, tag=row.tag, segment=Segment(row.segment),
                        order_type=OrderType(row.order_type), limit_price=row.limit_price, trigger_price=row.trigger_price,
                        client_id=row.client_id))
                    row.broker_order_id, row.status = bo.order_id, bo.status.value
                    row.message = f"re-placed after restart (paper), {remaining} remaining"
                    resubmitted += 1
                else:                                       # unfilled entries/exits are stale after a restart
                    row.status, row.message = "CANCELLED", "process restarted (paper)"
            if fills or stale:
                audit.append(s, "system", "paper.restore", "firm", "", {"fills": len(fills), "orders_resubmitted": resubmitted,
                                                                        "orders_cancelled": len(stale) - resubmitted})
            for a in s.scalars(select(AgentRow).where(AgentRow.status == "running")):
                a.status = "stopped"
        self.day_start_equity = self._equity()

    # ================================================================================== read models
    def status(self) -> dict[str, Any]:
        f = self.broker.funds()
        eq = self._equity()
        return {"mode": self.mode, "broker": self.broker.name, "running": self.running, "halted": self.halted,
                "allow_live": self.allow_live, "live_since": self.live_since.isoformat() if self.live_since else None,
                "tick": self.tick_no, "sim_time": self.sim_now.isoformat() if self.sim_now else None, "feed": self.feed_info,
                "replay_progress": [self.feed.pos, len(self.feed.times)] if isinstance(self.feed, ReplayFeed) else None,
                "live": self.feed.info() if isinstance(self.feed, LiveFeed) else None,
                "housekeeper": self.housekeeper is not None and self.housekeeper.is_alive(),
                "funds": f, "day_pnl": round(eq - self.day_start_equity, 2), "total_pnl": round(eq - self.risk_cfg.capital, 2),
                "risk": self.risk_cfg.model_dump(mode="json"), "reconcile": self.last_reconcile,
                "agents_loaded": list(self.agents)}

    def approval(self, aid: int) -> dict[str, Any]:
        with self.sf() as s:
            ap = s.get(ApprovalRow, aid)
            if not ap:
                raise KeyError("approval not found")
            return _approval_dict(ap, s.get(ProposalRow, ap.proposal_id))


def _agent_dict(r: AgentRow) -> dict[str, Any]:
    return {"id": r.id, "kind": r.kind, "name": r.name, "strategy_version_id": r.strategy_version_id,
            "backtest_run_id": r.backtest_run_id, "config": r.config, "enabled": r.enabled, "status": r.status,
            "last_run_at": r.last_run_at, "last_error": r.last_error, "created_at": r.created_at}


def _order_dict(r: OrderRow) -> dict[str, Any]:
    return {"id": r.id, "client_id": r.client_id, "proposal_id": r.proposal_id, "agent_id": r.agent_id, "broker": r.broker,
            "broker_order_id": r.broker_order_id, "symbol": r.symbol, "side": r.side, "qty": r.qty, "order_type": r.order_type,
            "segment": r.segment, "tag": r.tag, "limit_price": r.limit_price, "trigger_price": r.trigger_price,
            "status": r.status, "filled_qty": r.filled_qty, "avg_price": r.avg_price, "message": r.message,
            "attempts": r.attempts, "purpose": r.purpose, "created_at": r.created_at, "updated_at": r.updated_at}


def _approval_dict(ap: ApprovalRow, prop: ProposalRow | None) -> dict[str, Any]:
    return {"id": ap.id, "proposal_id": ap.proposal_id, "status": ap.status, "reasons": ap.reasons,
            "expires_at": ap.expires_at, "decided_at": ap.decided_at, "decided_by": ap.decided_by, "note": ap.note,
            "created_at": ap.created_at, "proposal": prop.payload if prop else None, "ltp": prop.ltp if prop else None}


# small helpers used by the graph / API
def agent_error(firm: Firm, aid: str, msg: str) -> None:
    firm._agent_error(aid, msg)


def _agent_status(firm: Firm, aid: str, error: str | None) -> None:
    with audit.tx(firm.sf) as s:
        row = s.get(AgentRow, aid)
        if row:
            row.last_run_at = now_utc()
            row.last_error = error
            row.status = "error" if error else ("running" if firm.running else row.status)
            if error:
                firm.event(s, aid, "error", f"agent failed: {error[:500]}", level="error")
                audit.append(s, aid, "agent.error", "agent", aid, {"error": error[:2000]})


Firm._agent_ok = lambda self, aid: _agent_status(self, aid, None)            # type: ignore[attr-defined]
Firm._agent_error = lambda self, aid, msg: _agent_status(self, aid, msg)     # type: ignore[attr-defined]
