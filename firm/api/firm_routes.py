"""Phase 3 API: agents, proposals, approvals, orders, positions, risk settings, kill switch, audit, live events."""
from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from firm import audit
from firm.agents.firm import Firm, _agent_dict, _approval_dict, _order_dict
from firm.broker.paper import _Pos
from firm.core.models import Segment, Side
from firm.db.models import AgentEvent, AgentRow, ApprovalRow, AuditLog, FillRow, KillSwitchEvent, OrderRow, ProposalRow, RiskDecisionRow
from firm.risk.rules import RiskConfig

router = APIRouter(prefix="/api")


def F(request: Request) -> Firm:
    return request.app.state.firm


# ------------------------------------------------------------------------------------------------ firm
class StartIn(BaseModel):
    source: Literal["sample", "csv", "yahoo", "fyers"] = "sample"
    timeframe: Literal["1m", "5m", "15m", "60m", "1d"] = "5m"
    days: int | None = Field(default=None, ge=5, le=3650)
    step_seconds: float = Field(default=2.0, ge=0, le=60)
    feed: Literal["replay", "live"] = "replay"           # live = real-time FYERS ticks (market hours), still PAPER


@router.get("/firm/status")
def firm_status(request: Request) -> dict[str, Any]:
    return F(request).status()


@router.post("/firm/start")
async def firm_start(body: StartIn, request: Request):
    return await run_in_threadpool(lambda: F(request).start(body.source, body.timeframe, body.days, body.step_seconds,
                                                            feed=body.feed))


@router.post("/firm/stop")
def firm_stop(request: Request):
    F(request).stop()
    return F(request).status()


@router.post("/firm/reconcile")
def firm_reconcile(request: Request):
    return F(request).reconcile()


# ------------------------------------------------------------------------------------------------ agents
class AgentIn(BaseModel):
    kind: Literal["strategy", "research"]
    name: str = Field(min_length=1, max_length=120)
    strategy_version_id: int | None = None
    symbols: list[str] = Field(min_length=1, max_length=50)
    timeframe: Literal["1m", "5m", "15m", "60m", "1d"] = "5m"
    segment: Segment = Segment.EQ_INTRADAY
    sizing: dict[str, Any] = Field(default_factory=lambda: {"mode": "pct_equity", "pct": 10})
    params: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=0.6, ge=0, le=1)
    every_n_bars: int = Field(default=10, ge=1, le=500)
    max_proposals: int = Field(default=2, ge=1, le=10)


@router.get("/agents")
def list_agents(request: Request):
    f = F(request)
    stats = agent_stats(f)
    with f.sf() as s:
        return [{**_agent_dict(a), "stats": stats.get(a.id, _empty_stats())} for a in s.scalars(select(AgentRow).order_by(AgentRow.id))]


@router.post("/agents", status_code=201)
def create_agent(body: AgentIn, request: Request):
    cfg = body.model_dump(exclude={"kind", "name", "strategy_version_id"}, mode="json")
    cfg["symbols"] = [x.strip().upper() for x in body.symbols if x.strip()]
    return F(request).create_agent(body.kind, body.name, cfg, body.strategy_version_id)


@router.post("/agents/{aid}/enable")
def enable_agent(aid: str, request: Request):
    return F(request).set_agent_enabled(aid, True)


@router.post("/agents/{aid}/disable")
def disable_agent(aid: str, request: Request):
    return F(request).set_agent_enabled(aid, False)


def _empty_stats() -> dict[str, Any]:
    return {"orders": 0, "rejected_orders": 0, "fills": 0, "proposals": 0, "approved": 0, "rejected": 0, "needs_human": 0,
            "realized": 0.0, "charges": 0.0, "net": 0.0, "wins": 0, "losses": 0, "open_qty": 0}


def agent_stats(f: Firm) -> dict[str, dict[str, Any]]:
    """Per agent, from what was recorded under its order tag."""
    out: dict[str, dict[str, Any]] = defaultdict(_empty_stats)
    with f.sf() as s:
        for o in s.scalars(select(OrderRow)):
            out[o.agent_id]["orders"] += 1
            out[o.agent_id]["rejected_orders"] += o.status == "REJECTED"
        for p in s.scalars(select(ProposalRow)):
            st = out[p.agent_id]
            st["proposals"] += 1
            st["approved"] += p.status in ("approved", "executed")
            st["rejected"] += p.status in ("rejected", "expired", "failed")
            st["needs_human"] += p.status == "needs_human"
        books: dict[tuple[str, str], _Pos] = {}
        for fl in s.scalars(select(FillRow).order_by(FillRow.id)):
            st = out[fl.agent_id]
            st["fills"] += 1
            st["charges"] += fl.charges
            pos = books.setdefault((fl.agent_id, fl.symbol), _Pos(Segment(fl.segment)))
            r = pos.apply(Side(fl.side), fl.qty, fl.price)
            if r:
                st["realized"] += r
                st["wins" if r > 0 else "losses"] += 1
        for (aid, _), pos in books.items():
            out[aid]["open_qty"] += abs(pos.qty)
    for st in out.values():
        st["realized"], st["charges"] = round(st["realized"], 2), round(st["charges"], 2)
        st["net"] = round(st["realized"] - st["charges"], 2)
    return dict(out)


# ------------------------------------------------------------------------------------------------ proposals / approvals
@router.get("/proposals")
def list_proposals(request: Request, limit: int = Query(200, le=2000), status: str | None = None):
    with F(request).sf() as s:
        q = select(ProposalRow).order_by(ProposalRow.id.desc()).limit(limit)
        if status:
            q = q.where(ProposalRow.status == status)
        rows = list(s.scalars(q))
        dec = {d.proposal_id: d for d in s.scalars(select(RiskDecisionRow).where(RiskDecisionRow.proposal_id.in_([r.id for r in rows])))}
        return [{"id": r.id, "agent_id": r.agent_id, "symbol": r.symbol, "side": r.side, "qty": r.qty, "status": r.status,
                 "ltp": r.ltp, "created_at": r.created_at, "proposal": r.payload,
                 "verdict": dec[r.id].verdict if r.id in dec else None, "reasons": dec[r.id].reasons if r.id in dec else []}
                for r in rows]


@router.get("/proposals/{pid}")
def get_proposal(pid: int, request: Request):
    with F(request).sf() as s:
        r = s.get(ProposalRow, pid)
        if not r:
            raise KeyError("proposal not found")
        d = s.scalar(select(RiskDecisionRow).where(RiskDecisionRow.proposal_id == pid))
        ap = s.scalar(select(ApprovalRow).where(ApprovalRow.proposal_id == pid))
        orders = [_order_dict(o) for o in s.scalars(select(OrderRow).where(OrderRow.proposal_id == pid))]
        return {"id": r.id, "agent_id": r.agent_id, "status": r.status, "created_at": r.created_at, "proposal": r.payload, "ltp": r.ltp,
                "decision": {"verdict": d.verdict, "reasons": d.reasons, "checks": d.checks, "state": d.state} if d else None,
                "approval": _approval_dict(ap, r) if ap else None, "orders": orders}


@router.get("/approvals")
def list_approvals(request: Request, status: str | None = None, limit: int = Query(100, le=1000)):
    f = F(request)              # no expire_approvals() here: it needs the firm lock (held during a cycle); the
    with f.sf() as s:           # housekeeper expires approvals every 2 s, and decide() re-checks expiry itself
        q = select(ApprovalRow).order_by(ApprovalRow.id.desc()).limit(limit)
        if status:
            q = q.where(ApprovalRow.status == status.upper())
        return [_approval_dict(a, s.get(ProposalRow, a.proposal_id)) for a in s.scalars(q)]


class DecideIn(BaseModel):
    note: str = Field(default="", max_length=500)


@router.post("/approvals/{aid}/approve")
async def approve(aid: int, body: DecideIn, request: Request):
    return await run_in_threadpool(F(request).decide, aid, True, "dashboard", body.note)


@router.post("/approvals/{aid}/reject")
async def reject(aid: int, body: DecideIn, request: Request):
    return await run_in_threadpool(F(request).decide, aid, False, "dashboard", body.note)


# ------------------------------------------------------------------------------------------------ orders / positions
@router.get("/orders")
def list_orders(request: Request, limit: int = Query(300, le=5000), agent: str | None = None):
    with F(request).sf() as s:
        q = select(OrderRow).order_by(OrderRow.id.desc()).limit(limit)
        if agent:
            q = q.where(OrderRow.agent_id == agent)
        return [_order_dict(o) for o in s.scalars(q)]


@router.get("/fills")
def list_fills(request: Request, limit: int = Query(300, le=5000)):
    with F(request).sf() as s:
        return [{"id": x.id, "order_id": x.order_id, "agent_id": x.agent_id, "symbol": x.symbol, "side": x.side, "qty": x.qty,
                 "price": x.price, "charges": x.charges, "ts": x.ts}
                for x in s.scalars(select(FillRow).order_by(FillRow.id.desc()).limit(limit))]


@router.get("/positions")
def positions(request: Request):
    f = F(request)
    return [{"symbol": p.symbol, "qty": p.qty, "avg_price": p.avg_price, "ltp": p.ltp, "unrealized": round(p.unrealized, 2),
             "realized": p.realized, "segment": p.segment, "agent_id": f.owner.get(p.symbol)} for p in f.broker.positions()]


# ------------------------------------------------------------------------------------------------ risk
@router.get("/risk/config")
def get_risk(request: Request):
    return F(request).risk_cfg


@router.put("/risk/config")
def put_risk(body: RiskConfig, request: Request):
    return F(request).set_risk_config(body)


# ------------------------------------------------------------------------------------------------ kill switch
class KillIn(BaseModel):
    confirm: str
    reason: str = Field(default="", max_length=500)


@router.post("/killswitch")
async def killswitch(body: KillIn, request: Request):
    if body.confirm != "KILL":
        raise HTTPException(400, "type KILL to confirm")
    return await run_in_threadpool(F(request).kill, "dashboard", body.reason)


@router.post("/killswitch/reset")
def killswitch_reset(body: KillIn, request: Request):
    if body.confirm != "RESET":
        raise HTTPException(400, "type RESET to confirm")
    F(request).reset_kill("dashboard", body.reason)
    return F(request).status()


@router.get("/killswitch/events")
def killswitch_events(request: Request):
    with F(request).sf() as s:
        return [{"id": k.id, "ts": k.ts, "action": k.action, "by": k.by, "reason": k.reason, "result": k.result}
                for k in s.scalars(select(KillSwitchEvent).order_by(KillSwitchEvent.id.desc()).limit(50))]


# ------------------------------------------------------------------------------------------------ audit / activity
@router.get("/audit")
def audit_log(request: Request, limit: int = Query(200, le=5000), action: str | None = None):
    with F(request).sf() as s:
        q = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
        if action:
            q = q.where(AuditLog.action.like(f"{action}%"))
        return [{"id": a.id, "ts": a.ts, "actor": a.actor, "action": a.action, "entity": a.entity, "entity_id": a.entity_id,
                 "data": a.data, "hash": a.hash} for a in s.scalars(q)]


@router.get("/audit/verify")
def audit_verify(request: Request):
    with F(request).sf() as s:
        return audit.verify(s)


@router.get("/activity")
def activity(request: Request, limit: int = Query(100, le=1000), agent: str | None = None):
    with F(request).sf() as s:
        q = select(AgentEvent).order_by(AgentEvent.id.desc()).limit(limit)
        if agent:
            q = q.where(AgentEvent.agent_id == agent)
        return [{"id": e.id, "ts": e.ts, "agent_id": e.agent_id, "level": e.level, "kind": e.kind, "message": e.message}
                for e in s.scalars(q)]


@router.get("/events")
def events(request: Request, after: int = 0, limit: int = Query(200, le=2000)):
    return F(request).bus.since(after, limit)


# ------------------------------------------------------------------------------------------------ telegram
@router.get("/telegram")
def telegram_status(request: Request):
    bot = getattr(request.app.state, "telegram", None)
    return bot.info() if bot else {"enabled": False, "hint": "set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env, then restart"}


@router.post("/telegram/test")
async def telegram_test(request: Request):
    bot = getattr(request.app.state, "telegram", None)
    if not bot:
        raise HTTPException(400, "Telegram is not configured")
    out = await run_in_threadpool(bot.send_text, "👋 Test message from the AI Firm dashboard.")
    if not out:
        raise HTTPException(502, f"Telegram send failed: {bot.last_error}")
    return {"ok": True}


@router.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    f: Firm = websocket.app.state.firm
    loop = asyncio.get_running_loop()
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)

    def push(ev: dict[str, Any]) -> None:
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(lambda: q.full() or q.put_nowait(ev))
    f.bus.listeners.append(push)
    try:
        for ev in f.bus.since(0, 50):
            await websocket.send_json(ev)
        while True:
            await websocket.send_json(await q.get())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        with contextlib.suppress(ValueError):
            f.bus.listeners.remove(push)
