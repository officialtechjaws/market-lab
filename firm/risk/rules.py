"""Deterministic risk manager. Pure Python, no LLM, no I/O: same inputs -> same verdict, so every decision can be
replayed from the audit log.

Verdicts:
  REJECT        the trade is not placed
  AUTO_APPROVE  the execution agent places it
  NEEDS_HUMAN   it waits in the approval queue (dashboard / Telegram); no answer before expiry = REJECT

Owner's rules (Phase 1 answers):
  * daily loss limit 10% of total capital; after it is hit only high-confidence trades are offered to the owner
    (NEEDS_HUMAN), everything else is rejected
  * profit target 30% of total account; after it is reached the same applies
  * no limit on the number of trades
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from firm.core.models import Segment, Side, TradeProposal

IST = ZoneInfo("Asia/Kolkata")


class Verdict(StrEnum):
    REJECT = "REJECT"
    AUTO_APPROVE = "AUTO_APPROVE"
    NEEDS_HUMAN = "NEEDS_HUMAN"


class RiskConfig(BaseModel):
    """Editable from the dashboard (Risk page). Every change is written to the audit log."""
    capital: float = Field(default=1_000_000, gt=0, description="Total trading capital (₹) the % limits refer to")
    daily_loss_limit_pct: float = Field(default=10.0, gt=0, le=100)
    profit_target_pct: float = Field(default=30.0, gt=0, le=1000)
    profit_target_scope: Literal["daily", "total"] = Field(
        default="total", description="total: account P&L since start vs capital; daily: today's P&L vs capital")
    hitl_min_confidence: float = Field(default=0.8, ge=0, le=1,
                                       description="After a loss/profit limit: trades at or above this go to the owner")
    min_confidence: float = Field(default=0.0, ge=0, le=1, description="Below this a proposal is rejected outright")
    max_position_pct: float = Field(default=20.0, gt=0, le=500, description="Max notional of one position, % of capital")
    max_gross_exposure_pct: float = Field(default=200.0, gt=0, le=1000, description="Sum of open notional, % of capital")
    max_risk_per_trade_pct: float = Field(default=2.0, gt=0, le=100, description="(entry - stop) x qty, % of capital")
    max_open_positions: int = Field(default=10, ge=1)
    max_trades_per_day: int | None = Field(default=None, ge=1, description="None = unlimited (owner's choice)")
    require_stop_loss: bool = True
    human_above_notional: float | None = Field(default=None, gt=0, description="Bigger orders always need the owner")
    approve_all: bool = Field(default=False, description="Send every trade to the owner (training wheels)")
    allowed_segments: list[Segment] = Field(default_factory=lambda: [Segment.EQ_INTRADAY, Segment.EQ_DELIVERY, Segment.FUT])
    blocked_symbols: list[str] = Field(default_factory=list)
    allowed_symbols: list[str] = Field(default_factory=list, description="Empty = any symbol")
    market_open: time = time(9, 15)
    last_entry: time = time(15, 0)
    enforce_market_hours: bool = True
    approval_ttl_s: int = Field(default=120, ge=10, le=3600)


@dataclass
class PositionView:
    symbol: str
    qty: int                     # signed: + long, - short
    avg_price: float
    ltp: float

    @property
    def notional(self) -> float:
        return abs(self.qty) * self.ltp


@dataclass
class AccountState:
    """What the risk manager knows about the account at decision time (from the broker + today's fills)."""
    now: datetime
    realized_today: float = 0.0
    unrealized: float = 0.0
    total_pnl: float = 0.0                 # since the account started (realized + unrealized); for scope="total"
    positions: dict[str, PositionView] = field(default_factory=dict)
    trades_today: int = 0
    halted: bool = False                   # kill switch
    live: bool = False
    has_backtest: bool = True              # the proposing strategy has a saved, finished backtest
    ltp: float | None = None               # last price of the proposal's symbol

    @property
    def day_pnl(self) -> float:
        return self.realized_today + self.unrealized

    @property
    def gross_exposure(self) -> float:
        return sum(p.notional for p in self.positions.values())


class Check(BaseModel):
    name: str
    ok: bool
    detail: str = ""


class RiskDecision(BaseModel):
    verdict: Verdict
    reasons: list[str]
    checks: list[Check]
    closing: bool = False                  # the proposal reduces/closes an existing position
    notional: float = 0.0
    risk_amount: float | None = None


def evaluate(p: TradeProposal, st: AccountState, cfg: RiskConfig) -> RiskDecision:
    checks: list[Check] = []
    reject: list[str] = []
    human: list[str] = []

    def chk(name: str, ok: bool, detail: str, *, hard: bool = True) -> None:
        checks.append(Check(name=name, ok=ok, detail=detail))
        if not ok:
            (reject if hard else human).append(detail)

    price = p.entry or st.ltp
    notional = (price or 0.0) * p.qty
    pos = st.positions.get(p.symbol)
    closing = bool(pos and pos.qty and ((pos.qty > 0 and p.side is Side.SELL) or (pos.qty < 0 and p.side is Side.BUY))
                   and p.qty <= abs(pos.qty))

    # --- always on, even for closing trades
    chk("kill_switch", not st.halted, "kill switch is active: trading halted")
    chk("price_known", price is not None and price > 0, "no price for the symbol (no entry and no last price)")
    chk("live_needs_backtest", not st.live or st.has_backtest, "live trading needs a saved backtest for this strategy")

    if closing:                                             # reducing risk is always allowed (unless halted)
        return _decide(checks, reject, [], closing=True, notional=notional)

    # --- static rules
    sym = p.symbol.upper()
    chk("segment", p.segment in cfg.allowed_segments, f"segment {p.segment} is not enabled")
    chk("symbol_blocked", sym not in {s.upper() for s in cfg.blocked_symbols}, f"{sym} is on the block list")
    if cfg.allowed_symbols:
        chk("symbol_allowed", sym in {s.upper() for s in cfg.allowed_symbols}, f"{sym} is not on the allow list")
    chk("delivery_long_only", not (p.segment is Segment.EQ_DELIVERY and p.side is Side.SELL),
        "cannot short in delivery (CNC)")
    if cfg.enforce_market_hours:
        t = st.now.astimezone(IST)
        open_ = t.weekday() < 5 and cfg.market_open <= t.time() <= cfg.last_entry
        chk("market_hours", open_, f"outside entry hours ({cfg.market_open:%H:%M}-{cfg.last_entry:%H:%M} IST, Mon-Fri)")
    chk("confidence_floor", p.confidence >= cfg.min_confidence,
        f"confidence {p.confidence:.2f} below the minimum {cfg.min_confidence:.2f}")
    chk("no_pyramiding", not (pos and pos.qty), f"already holding {sym}; adding to positions is not allowed")

    # --- sizing / exposure
    stop_ok = p.stop_loss is not None
    chk("stop_loss", stop_ok or not cfg.require_stop_loss, "a stop-loss is required")
    risk_amt = None
    if stop_ok and price:
        risk_amt = abs(price - p.stop_loss) * p.qty         # type: ignore[operator]
        wrong_side = (p.side is Side.BUY and p.stop_loss >= price) or (p.side is Side.SELL and p.stop_loss <= price)  # type: ignore[operator]
        chk("stop_side", not wrong_side, "stop-loss is on the wrong side of the price")
        lim = cfg.capital * cfg.max_risk_per_trade_pct / 100
        chk("risk_per_trade", risk_amt <= lim, f"risk ₹{risk_amt:,.0f} exceeds {cfg.max_risk_per_trade_pct}% of capital (₹{lim:,.0f})")
    pos_lim = cfg.capital * cfg.max_position_pct / 100
    chk("position_size", notional <= pos_lim, f"position ₹{notional:,.0f} exceeds {cfg.max_position_pct}% of capital (₹{pos_lim:,.0f})")
    gross_lim = cfg.capital * cfg.max_gross_exposure_pct / 100
    chk("gross_exposure", st.gross_exposure + notional <= gross_lim,
        f"total exposure would be ₹{st.gross_exposure + notional:,.0f}, above {cfg.max_gross_exposure_pct}% of capital")
    n_open = sum(1 for x in st.positions.values() if x.qty)
    chk("open_positions", n_open < cfg.max_open_positions, f"{n_open} positions open (max {cfg.max_open_positions})")
    if cfg.max_trades_per_day is not None:
        chk("trades_per_day", st.trades_today < cfg.max_trades_per_day, f"{st.trades_today} trades today (max {cfg.max_trades_per_day})")

    # --- owner's daily loss / profit target: past the line, only "sure" trades reach the owner
    loss_lim = cfg.capital * cfg.daily_loss_limit_pct / 100
    profit_base = st.total_pnl if cfg.profit_target_scope == "total" else st.day_pnl
    profit_lim = cfg.capital * cfg.profit_target_pct / 100
    for name, hit, msg in (
        ("daily_loss_limit", st.day_pnl <= -loss_lim,
         f"daily loss ₹{-st.day_pnl:,.0f} reached the {cfg.daily_loss_limit_pct}% limit (₹{loss_lim:,.0f})"),
        ("profit_target", profit_base >= profit_lim,
         f"{'total' if cfg.profit_target_scope == 'total' else 'today'} profit ₹{profit_base:,.0f} reached the "
         f"{cfg.profit_target_pct}% target (₹{profit_lim:,.0f})"),
    ):
        if not hit:
            checks.append(Check(name=name, ok=True, detail="within limit"))
        elif p.confidence >= cfg.hitl_min_confidence:
            chk(name, False, f"{msg}; high-confidence trade ({p.confidence:.2f}) needs your approval", hard=False)
        else:
            chk(name, False, f"{msg}; confidence {p.confidence:.2f} < {cfg.hitl_min_confidence:.2f}, rejected")

    # --- soft rules: always ask
    if cfg.human_above_notional is not None:
        chk("big_order", notional <= cfg.human_above_notional, f"order ₹{notional:,.0f} is above ₹{cfg.human_above_notional:,.0f}", hard=False)
    if cfg.approve_all:
        chk("approve_all", False, "every trade needs approval (setting)", hard=False)
    return _decide(checks, reject, human, notional=notional, risk_amount=risk_amt)


def _decide(checks: list[Check], reject: list[str], human: list[str], **kw) -> RiskDecision:
    if reject:
        return RiskDecision(verdict=Verdict.REJECT, reasons=reject, checks=checks, **kw)
    if human:
        return RiskDecision(verdict=Verdict.NEEDS_HUMAN, reasons=human, checks=checks, **kw)
    return RiskDecision(verdict=Verdict.AUTO_APPROVE, reasons=["all checks passed"], checks=checks, **kw)
