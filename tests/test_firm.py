"""The agent pipeline end to end on the paper broker, with a fake sandbox runner (fast, deterministic) and a fake
Claude client. The real sandbox path is covered by test_firm_sandbox at the bottom."""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from firm import audit
from firm.agents.firm import Firm, now_utc
from firm.agents.proposers import AgentSpec, ResearchAgent, size_qty, snapshot
from firm.broker.base import OrderStatus
from firm.core.models import Sizing
from firm.db.models import (
    AgentRow,
    ApprovalRow,
    AuditLog,
    BacktestRun,
    FillRow,
    OrderRow,
    ProposalRow,
    StrategyRow,
    StrategyVersion,
    make_session_factory,
)


def buy_runner(job, timeout=60):
    """Pretend strategy: BUY the first symbol on every bar with a 1% stop and 2% target."""
    assert job["mode"] == "signals"
    sym, df = next(iter(job["data"].items()))
    c = float(df["close"].iloc[-1])
    return {"ok": True, "signals": [{"symbol": sym, "action": "BUY", "stop_loss": round(c * 0.99, 2),
                                     "target": round(c * 1.02, 2), "reason": "fake buy", "qty": None, "confidence": None}]}


@pytest.fixture
def sf(tmp_path, tmp_data):
    return make_session_factory(f"sqlite:///{tmp_path / 'firm.db'}")


def add_version(sf, backtest: bool = True) -> int:
    with sf.begin() as s:
        n = len(s.scalars(select(StrategyRow)).all())
        row = StrategyRow(name=f"fake{n}", kind="upload")
        s.add(row)
        s.flush()
        v = StrategyVersion(strategy_id=row.id, version=1, code_sha256="x" * 64, code_text="# fake", params={})
        s.add(v)
        s.flush()
        if backtest:
            s.add(BacktestRun(strategy_version_id=v.id, status="done", data_source="sample", config={}))
        return v.id


def make_firm(sf, runner=buy_runner, **risk) -> tuple[Firm, str]:
    f = Firm(sf, runner=runner)
    if risk:
        f.set_risk_config(f.risk_cfg.model_copy(update=risk))
    vid = add_version(sf)
    a = f.create_agent("strategy", "bot", {"symbols": ["SBIN"], "timeframe": "5m", "sizing": {"mode": "pct_equity", "pct": 5}}, vid)
    f.set_agent_enabled(a["id"], True)
    f.start("sample", "5m", days=10, step_seconds=0, background=False)
    return f, a["id"]


def orders(sf):
    with sf() as s:
        return list(s.scalars(select(OrderRow).order_by(OrderRow.id)))


def test_cycle_entry_protection_fills_and_audit(sf):
    f, aid = make_firm(sf)
    f.step()
    os_ = orders(sf)
    assert [o.purpose for o in os_] == ["entry", "stop", "target"]
    entry, stop, target = os_
    assert entry.status == "FILLED" and entry.tag == aid and entry.client_id.startswith("p")
    assert stop.order_type == "SL-M" and stop.status == "PENDING" and target.order_type == "LIMIT"
    f.step()                                                    # second BUY signal is skipped: position open
    assert len(orders(sf)) == 3
    with sf() as s:
        assert s.scalar(select(FillRow).where(FillRow.agent_id == aid)) is not None
        assert audit.verify(s)["ok"]
    assert f.reconcile()["ok"]
    st = f.status()
    assert st["running"] and st["tick"] == 2 and st["funds"]["exposure"] > 0


def test_oco_stop_fill_cancels_target(sf):
    f, _ = make_firm(sf)
    f.step()
    _, stop, target = orders(sf)
    f.broker.on_price("SBIN", stop.trigger_price * 0.98)
    f.node_monitor()
    by = {o.purpose: o for o in orders(sf)}
    assert by["stop"].status == "FILLED" and by["target"].status == "CANCELLED"
    assert f.broker.positions()[0].qty == 0


def test_partial_fill_then_timeout_protects_filled_qty(sf):
    f = Firm(sf, runner=buy_runner)
    f.broker.max_fill_qty = 1
    vid = add_version(sf)
    a = f.create_agent("strategy", "bot", {"symbols": ["SBIN"], "timeframe": "5m", "sizing": {"mode": "fixed_qty", "qty": 50}}, vid)
    f.set_agent_enabled(a["id"], True)
    f.start("sample", "5m", days=10, step_seconds=0, background=False)
    for _ in range(4):
        f.step()
    entry = orders(sf)[0]
    assert entry.status == "CANCELLED" and 0 < entry.filled_qty < 50
    stop = next(o for o in orders(sf) if o.purpose == "stop")
    assert stop.qty <= entry.filled_qty


def test_needs_human_approve_and_reject(sf):
    f, _ = make_firm(sf, approve_all=True)
    f.step()
    assert orders(sf) == []
    with sf() as s:
        ap = s.scalar(select(ApprovalRow))
    assert ap.status == "PENDING"
    out = f.decide(ap.id, True, by="test", note="ok")
    assert out["status"] == "APPROVED" and orders(sf)[0].status == "FILLED"
    with pytest.raises(ValueError):
        f.decide(ap.id, False)
    f.kill(reason="flatten")
    f.reset_kill()
    f.set_agent_enabled(f.create_agent("strategy", "b2", {"symbols": ["TCS"]}, add_version(sf))["id"], True)
    f.start("sample", "5m", days=10, step_seconds=0, background=False)
    f.step()
    with sf() as s:
        ap2 = s.scalars(select(ApprovalRow).where(ApprovalRow.status == "PENDING")).first()
    assert f.decide(ap2.id, False, note="no")["status"] == "REJECTED"
    with pytest.raises(KeyError):
        f.decide(999, True)


def test_approval_rechecks_hard_rules(sf):
    f, _ = make_firm(sf, approve_all=True)
    f.step()
    with sf() as s:
        ap = s.scalar(select(ApprovalRow))
    f.set_risk_config(f.risk_cfg.model_copy(update={"blocked_symbols": ["SBIN"]}))
    out = f.decide(ap.id, True)
    assert out["status"] == "REJECTED" and "block list" in out["note"]
    assert orders(sf) == []


def test_approval_expires_as_reject(sf):
    f, _ = make_firm(sf, approve_all=True)
    f.step()
    with sf.begin() as s:
        s.execute(update(ApprovalRow).values(expires_at=now_utc() - timedelta(seconds=1)))
    assert f.expire_approvals() == 1
    with sf() as s:
        assert s.scalar(select(ApprovalRow)).status == "EXPIRED"
        assert s.scalar(select(ProposalRow)).status == "expired"


def test_kill_switch(sf):
    f, aid = make_firm(sf)
    f.step()
    assert any(p.qty for p in f.broker.positions())
    res = f.kill(reason="test")
    assert res["squared_off"] == 1 and res["positions_left"] == [] and res["cancelled_orders"] == 2
    assert all(o.status in ("FILLED", "CANCELLED") for o in orders(sf))
    assert not f.running and f.halted
    with sf() as s:
        assert not s.get(AgentRow, aid).enabled
        ks = next(o for o in s.scalars(select(OrderRow)) if o.purpose == "killswitch")
        assert ks.tag == aid                                   # exit carries the owning agent's tag
    with pytest.raises(ValueError):
        f.set_agent_enabled(aid, True)
    with pytest.raises(ValueError):
        f.start()
    assert f.step() == {"done": True}
    f2 = Firm(sf, runner=buy_runner)                            # halted survives a restart
    assert f2.halted
    f2.reset_kill(reason="ok")
    assert not f2.halted and f2.broker.positions()[0].qty == 0   # paper positions restored from fills


def test_squareoff_at_1515(sf):
    f, _ = make_firm(sf, enforce_market_hours=False)
    for _ in range(80):
        f.step()
    assert any(o.purpose == "squareoff" for o in orders(sf))


def test_create_agent_validation(sf):
    f = Firm(sf, runner=buy_runner)
    with pytest.raises(ValueError):
        f.create_agent("bogus", "x", {"symbols": ["A"]})
    with pytest.raises(ValueError):
        f.create_agent("strategy", "x", {"symbols": []})
    with pytest.raises(ValueError):
        f.create_agent("strategy", "x", {"symbols": ["A"]}, strategy_version_id=None)
    vid = add_version(sf, backtest=False)
    a = f.create_agent("strategy", "x", {"symbols": ["A"]}, vid)
    assert a["backtest_run_id"] is None
    f.mode = "live"
    with pytest.raises(ValueError, match="saved backtest"):
        f.set_agent_enabled(a["id"], True)
    f.mode = "paper"
    with pytest.raises(KeyError):
        f.set_agent_enabled("NOPE", True)
    with pytest.raises(ValueError, match="enable at least one"):
        f.start("sample", "5m", days=10, background=False)


def test_strategy_error_marks_agent(sf):
    f, aid = make_firm(sf, runner=lambda job, timeout=60: {"ok": False, "error": "ZeroDivisionError: line 3"})
    f.step()
    with sf() as s:
        row = s.get(AgentRow, aid)
        assert row.status == "error" and "ZeroDivision" in row.last_error


def test_audit_detects_tampering(sf):
    f, _ = make_firm(sf)
    f.step()
    with sf.begin() as s:
        row = s.scalars(select(AuditLog).order_by(AuditLog.id)).all()[3]
        row.data = {**row.data, "qty": 999999}
    with sf() as s:
        v = audit.verify(s)
    assert not v["ok"] and v["broken_at"] == row.id


def test_size_qty():
    assert size_qty(Sizing(mode="fixed_qty", qty=7), 1e6, 100, None) == 7
    assert size_qty(Sizing(mode="lots", qty=2, lot_size=75), 1e6, 100, None) == 150
    assert size_qty(Sizing(mode="pct_equity", pct=10), 1e6, 100, None) == 1000
    assert size_qty(Sizing(mode="fixed_risk", risk_pct=1), 1e6, 100, 95) == 2000
    assert size_qty(Sizing(mode="fixed_risk"), 1e6, 100, None) == 0
    assert size_qty(Sizing(), 1e6, 0, None) == 0
    assert size_qty(Sizing(), 1e6, 100, None, qty=3) == 3


# ------------------------------------------------------------------ research agent (fake Claude)
def block(**kw):
    return SimpleNamespace(**kw)


class FakeClaude:
    def __init__(self, script):
        self.script, self.requests = list(script), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.requests.append(kw)
        content, stop = self.script.pop(0)
        return SimpleNamespace(content=content, stop_reason=stop, usage=SimpleNamespace(input_tokens=100, output_tokens=20))


def research_script(sym, qty=10, conf=0.7, stop_mult=0.97):
    return [
        ([block(type="tool_use", id="t1", name="get_market_snapshot", input={}),
          block(type="tool_use", id="t2", name="get_account", input={})], "tool_use"),
        ([block(type="tool_use", id="t3", name="submit_proposal",
                input={"symbol": sym, "side": "BUY", "qty": qty, "stop_loss": None, "target": None,
                       "rationale": "trend + pullback", "confidence": conf, "_stop_mult": stop_mult}),
          block(type="tool_use", id="t4", name="submit_proposal", input={"symbol": "NOPE", "side": "BUY", "qty": 1,
                                                                         "stop_loss": 1, "target": 2, "rationale": "x", "confidence": 0.5}),
          block(type="tool_use", id="t5", name="mystery", input={})], "tool_use"),
        ([block(type="text", text="Bullish on SBIN.")], "end_turn"),
    ]


def test_research_agent_tool_loop(sf):
    f = Firm(sf)
    f.start  # noqa: B018
    a = f.create_agent("research", "analyst", {"symbols": ["SBIN"], "every_n_bars": 1, "timeframe": "5m"})
    f.set_agent_enabled(a["id"], True)
    f.start("sample", "5m", days=10, step_seconds=0, background=False)
    agent = f.agents[a["id"]]
    assert isinstance(agent, ResearchAgent)
    snap = snapshot(f.feed, ["SBIN"])[0]
    script = research_script("SBIN")
    script[1][0][0].input.update(stop_loss=round(snap["close"] * 0.97, 2), target=round(snap["close"] * 1.06, 2))
    script[1][0][0].input.pop("_stop_mult")
    fake = FakeClaude(script)
    agent.client = fake
    f.step()
    req = fake.requests[0]
    assert req["model"] == "claude-sonnet-5-5" and req["fallbacks"] == "default" and req["output_config"] == {"effort": "low"}
    assert any(t.get("strict") for t in req["tools"])
    tool_results = fake.requests[2]["messages"][-1]["content"]
    assert [r.get("is_error", False) for r in tool_results] == [False, True, True]
    with sf() as s:
        p = s.scalar(select(ProposalRow).where(ProposalRow.agent_id == a["id"]))
    assert p and p.symbol == "SBIN" and p.payload["confidence"] == 0.7
    assert agent.usage["calls"] == 3 and agent.last_summary == "Bullish on SBIN."


def test_research_refusal_and_limits(sf):
    spec = AgentSpec(id="RS001", kind="research", name="r", config={"symbols": ["SBIN"], "max_proposals": 1, "model": "claude-haiku-5-5"})
    f = Firm(sf)
    a = f.create_agent("research", "r", {"symbols": ["SBIN"], "every_n_bars": 1})
    f.set_agent_enabled(a["id"], True)
    f.start("sample", "5m", days=10, step_seconds=0, background=False)
    ag = ResearchAgent(spec, FakeClaude([([], "refusal")]))
    props, notes = ag.propose(f.feed, {"positions": {}})
    assert props == [] and notes == ["model declined this request"]
    assert "fallbacks" not in ag.client.requests[0]                # haiku: no server-side fallback
    loop = FakeClaude([([block(type="tool_use", id=f"t{i}", name="get_account", input={})], "tool_use") for i in range(8)])
    _, notes = ResearchAgent(spec, loop).propose(f.feed, {"positions": {}})
    assert notes == ["stopped after 8 model turns"]


# ------------------------------------------------------------------ the real sandbox
def test_firm_with_real_sandbox(sf):
    """EMA crossover builtin through the real sandbox 'signals' mode."""
    from pathlib import Path
    code = (Path(__file__).resolve().parents[1] / "firm/strategy/examples/ema_crossover.py").read_text()
    with sf.begin() as s:
        row = StrategyRow(name="ema", kind="builtin")
        s.add(row)
        s.flush()
        v = StrategyVersion(strategy_id=row.id, version=1, code_sha256="e" * 64, code_text=code,
                            params={"fast": 9, "slow": 21, "atr_period": 14, "atr_stop": 2.0, "rr_target": 0.0, "allow_short": False})
        s.add(v)
        s.flush()
        vid = v.id
    f = Firm(sf)
    a = f.create_agent("strategy", "ema", {"symbols": ["SBIN", "TCS"], "params": {"fast": 3, "slow": 8}}, vid)
    f.set_agent_enabled(a["id"], True)
    f.start("sample", "5m", days=10, step_seconds=0, background=False)
    for _ in range(12):
        f.step()
    with sf() as s:
        row = s.get(AgentRow, a["id"])
        assert row.last_error is None and row.last_run_at is not None
        n = len(list(s.scalars(select(ProposalRow))))
    assert n >= 1
    assert all(o.status != OrderStatus.REJECTED.value for o in orders(sf))


def test_restart_keeps_protective_orders(sf):
    f, _ = make_firm(sf)
    f.step()
    stop = next(o for o in orders(sf) if o.purpose == "stop")
    f.stop()
    f2 = Firm(sf, runner=buy_runner)                            # new process: fresh paper broker
    after = {o.id: o for o in orders(sf)}
    assert after[stop.id].status == "PENDING" and "re-placed" in after[stop.id].message
    assert f2.broker.positions()[0].qty != 0
    f2.broker.on_price("SBIN", stop.trigger_price * 0.97)
    f2.node_monitor()
    assert f2.broker.positions()[0].qty == 0                   # the stop still protects the restored position
