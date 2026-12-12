"""Proposal makers. They NEVER talk to the broker: they read market data and output TradeProposals only.

StrategyAgent  runs a saved, sandboxed strategy (the same code you backtested) on the latest closed bars.
ResearchAgent  asks Claude (tool calling) to look at a market snapshot and propose trades. Optional: needs
               ANTHROPIC_API_KEY. Uses the cheaper model from CLAUDE_MODEL (owner's choice)."""
from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np
import pandas as pd

from firm.backtest.engine import BacktestConfig
from firm.core.models import Action, OrderType, Segment, Side, Sizing, Timeframe, TradeProposal
from firm.sandbox.runner import run_job
from firm.strategy.indicators import atr, ema, rsi

log = logging.getLogger("firm.agents")


class MarketView(Protocol):
    def history(self, symbol: str, n: int) -> pd.DataFrame: ...
    def symbols(self) -> list[str]: ...


def size_qty(sizing: Sizing, equity: float, price: float, stop: float | None, qty: int | None = None) -> int:
    if qty:
        return int(qty)
    if price <= 0:
        return 0
    if sizing.mode == "fixed_qty":
        q = sizing.qty
    elif sizing.mode == "lots":
        q = sizing.qty * sizing.lot_size
    elif sizing.mode == "pct_equity":
        q = int(equity * sizing.pct / 100 / price)
    else:
        if not stop or stop == price:
            return 0
        q = int(equity * sizing.risk_pct / 100 / abs(price - stop))
    return (q // sizing.lot_size) * sizing.lot_size


@dataclass
class AgentSpec:
    id: str
    kind: str                                         # strategy | research
    name: str
    config: dict[str, Any] = field(default_factory=dict)
    code: str = ""                                    # strategy agents: the saved strategy version's code
    params: dict[str, Any] = field(default_factory=dict)


# ============================================================================================== strategy agent
class StrategyAgent:
    WINDOW = 300

    def __init__(self, spec: AgentSpec, runner=run_job):
        self.spec, self.runner = spec, runner
        c = spec.config
        self.symbols: list[str] = [s.upper() for s in c.get("symbols", [])]
        self.segment = Segment(c.get("segment", "EQ_INTRADAY"))
        self.sizing = Sizing.model_validate(c.get("sizing", {"mode": "pct_equity", "pct": 10}))
        self.confidence = float(c.get("confidence", 0.6))
        self.timeframe = Timeframe(c.get("timeframe", "5m"))

    def propose(self, view: MarketView, positions: dict[str, int], equity: float) -> tuple[list[TradeProposal], list[str]]:
        data = {s: view.history(s, self.WINDOW) for s in self.symbols}
        data = {s: df for s, df in data.items() if len(df) >= 2}
        if not data:
            return [], ["no market data for this agent's symbols"]
        cfg = BacktestConfig(symbols=list(data), timeframe=self.timeframe, segment=self.segment, capital=equity,
                             sizing=self.sizing, params=self.spec.params, allow_short=self.segment is not Segment.EQ_DELIVERY)
        r = self.runner({"mode": "signals", "code": self.spec.code, "config": cfg.model_dump(mode="json"), "data": data}, timeout=60)
        if not r.get("ok"):
            raise RuntimeError(r.get("error", "strategy failed"))
        out, notes = [], []
        for sig in r.get("signals", []):
            sym = sig["symbol"]
            px = float(data[sym]["close"].iloc[-1])
            held = positions.get(sym, 0)
            act = Action(sig["action"])
            closes = act is Action.EXIT or (held > 0 and act is Action.SELL) or (held < 0 and act is Action.BUY)
            if closes:
                if not held:
                    continue
                out.append(TradeProposal(symbol=sym, side=Side.SELL if held > 0 else Side.BUY, qty=abs(held),
                                         rationale=f"exit: {sig.get('reason') or act}", confidence=1.0,
                                         agent_id=self.spec.id, segment=self.segment, entry=px))
                continue
            if held:
                notes.append(f"{sym}: {act} signal ignored, position already open")
                continue
            side = Side.BUY if act is Action.BUY else Side.SELL
            stop = sig.get("stop_loss")
            qty = size_qty(self.sizing, equity, px, stop, sig.get("qty"))
            if qty < 1:
                notes.append(f"{sym}: sizing gave 0 qty")
                continue
            try:
                out.append(TradeProposal(symbol=sym, side=side, qty=qty, entry=px, stop_loss=stop, target=sig.get("target"),
                                         rationale=sig.get("reason") or f"{self.spec.name} {act}", agent_id=self.spec.id,
                                         confidence=float(sig.get("confidence") or self.confidence), segment=self.segment))
            except ValueError as e:
                notes.append(f"{sym}: invalid signal ({e})")
        return out, notes


# ============================================================================================== research agent
SYSTEM = """You are the research analyst of a small Indian equity trading desk (NSE). You study the market snapshot and
propose trades for the risk manager. You cannot place orders; a deterministic risk manager and a human may reject
anything you propose.

How to work:
- Call get_market_snapshot first, and get_account to see open positions and limits.
- Propose a trade only when the snapshot gives a clear, specific reason (trend + momentum agreement, a pullback in a
  trend, an oversold bounce in an uptrend, and so on). Proposing nothing is a perfectly good outcome.
- Every proposal needs a stop_loss on the correct side of the entry and a target at least 1.5x the risk away.
- Confidence is your honest probability-like score from 0 to 1. Keep 0.8+ for setups you would bet on.
- Never propose a symbol that already has an open position. At most {max_props} proposals per run.
- After submitting, reply with a one-paragraph summary of your view."""

TOOLS = [
    {"name": "get_market_snapshot",
     "description": "Latest closed-bar indicators for every watched symbol: price, % change over 1/5/20 bars, RSI(14), "
                    "EMA(20)/EMA(50), ATR(14), recent high/low.",
     "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "get_account", "description": "Equity, today's P&L, open positions and the risk limits.",
     "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "submit_proposal", "description": "Submit one trade proposal to the risk manager. Quantity is in shares.",
     "strict": True,
     "input_schema": {"type": "object", "additionalProperties": False,
                      "required": ["symbol", "side", "qty", "stop_loss", "target", "rationale", "confidence"],
                      "properties": {"symbol": {"type": "string"}, "side": {"type": "string", "enum": ["BUY", "SELL"]},
                                     "qty": {"type": "integer"}, "stop_loss": {"type": "number"}, "target": {"type": "number"},
                                     "rationale": {"type": "string"}, "confidence": {"type": "number"}}}},
]
FALLBACK_MODELS = {"claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1"}


def snapshot(view: MarketView, symbols: list[str]) -> list[dict[str, Any]]:
    rows = []
    for s in symbols:
        df = view.history(s, 120)
        if len(df) < 55:
            continue
        c, h, lo = (df[k].to_numpy(float) for k in ("close", "high", "low"))

        def chg(n: int, c: np.ndarray = c) -> float:
            return round((c[-1] / c[-1 - n] - 1) * 100, 2) if len(c) > n else 0.0
        rows.append({"symbol": s, "time": str(df.index[-1]), "close": round(c[-1], 2), "chg_1": chg(1), "chg_5": chg(5),
                     "chg_20": chg(20), "rsi14": _r(rsi(c, 14)[-1]), "ema20": _r(ema(c, 20)[-1]), "ema50": _r(ema(c, 50)[-1]),
                     "atr14": _r(atr(h, lo, c, 14)[-1]), "high_20": round(h[-20:].max(), 2), "low_20": round(lo[-20:].min(), 2)})
    return rows


def _r(x: float) -> float | None:
    return None if x is None or math.isnan(x) else round(float(x), 2)


class ResearchAgent:
    def __init__(self, spec: AgentSpec, client: Any = None, model: str = "claude-sonnet-5-5", api_key: str = ""):
        self.spec, self.api_key = spec, api_key
        c = spec.config
        self.symbols = [s.upper() for s in c.get("symbols", [])]
        self.segment = Segment(c.get("segment", "EQ_INTRADAY"))
        self.max_props = int(c.get("max_proposals", 2))
        self.every = int(c.get("every_n_bars", 10))
        self.model = c.get("model") or model
        self.client = client
        self.ticks = 0
        self.last_summary = ""
        self.usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0}

    def due(self) -> bool:
        self.ticks += 1
        return self.ticks % self.every == 1 or self.every == 1

    def _client(self):
        if self.client is None:
            import anthropic
            self.client = anthropic.Anthropic(api_key=self.api_key) if self.api_key else anthropic.Anthropic()
        return self.client

    def propose(self, view: MarketView, account: dict[str, Any]) -> tuple[list[TradeProposal], list[str]]:
        snap = snapshot(view, self.symbols or view.symbols())
        held = set(account.get("positions", {}))
        props: list[TradeProposal] = []
        notes: list[str] = []
        prices = {r["symbol"]: r["close"] for r in snap}

        def run_tool(name: str, inp: dict[str, Any]) -> tuple[str, bool]:
            if name == "get_market_snapshot":
                return json.dumps(snap), False
            if name == "get_account":
                return json.dumps(account, default=str), False
            if name == "submit_proposal":
                if len(props) >= self.max_props:
                    return f"limit of {self.max_props} proposals reached", True
                sym = str(inp["symbol"]).upper()
                if sym not in prices:
                    return f"{sym} is not in the snapshot", True
                if sym in held:
                    return f"{sym} already has an open position", True
                try:
                    p = TradeProposal(symbol=sym, side=Side(inp["side"]), qty=int(inp["qty"]), entry=prices[sym],
                                      order_type=OrderType.MARKET, stop_loss=float(inp["stop_loss"]), target=float(inp["target"]),
                                      rationale=str(inp["rationale"])[:1000], confidence=min(1.0, max(0.0, float(inp["confidence"]))),
                                      agent_id=self.spec.id, segment=self.segment)
                except (ValueError, KeyError) as e:
                    return f"invalid proposal: {e}", True
                props.append(p)
                return f"proposal #{len(props)} queued for the risk manager", False
            return f"unknown tool {name}", True

        ask = "New bar closed. Review the market and propose trades if any are worth it."
        messages: list[dict[str, Any]] = [{"role": "user", "content": ask}]
        kw: dict[str, Any] = {}
        if self.model in FALLBACK_MODELS:
            kw = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        client = self._client()
        for _ in range(8):
            resp = client.beta.messages.create(model=self.model, max_tokens=16000, system=SYSTEM.format(max_props=self.max_props),
                                               tools=TOOLS, messages=messages, output_config={"effort": "low"}, **kw)
            self.usage["calls"] += 1
            u = getattr(resp, "usage", None)
            if u is not None:
                self.usage["input_tokens"] += getattr(u, "input_tokens", 0) or 0
                self.usage["output_tokens"] += getattr(u, "output_tokens", 0) or 0
            if resp.stop_reason == "refusal":
                notes.append("model declined this request")
                break
            if resp.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": resp.content})
                continue
            if resp.stop_reason != "tool_use":
                self.last_summary = " ".join(b.text for b in resp.content if b.type == "text").strip()[:2000]
                break
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for b in resp.content:
                if b.type == "tool_use":
                    text, err = run_tool(b.name, b.input if isinstance(b.input, dict) else {})
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": text, **({"is_error": True} if err else {})})
            messages.append({"role": "user", "content": results})
        else:
            notes.append("stopped after 8 model turns")
        return props, notes
