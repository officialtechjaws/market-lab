"""Shared domain models (Pydantic v2). Used by the backtester now and by the agents in Phase 3."""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class Segment(StrEnum):
    EQ_INTRADAY = "EQ_INTRADAY"      # NSE cash, MIS (squared off same day)
    EQ_DELIVERY = "EQ_DELIVERY"      # NSE cash, CNC (long only)
    FUT = "FUT"                      # NSE index / stock futures
    OPT = "OPT"                      # NSE options (charges on premium)
    COMMODITY_FUT = "COMMODITY_FUT"  # MCX futures


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class Action(StrEnum):
    BUY = "BUY"        # open/add long (or cover a short)
    SELL = "SELL"      # open/add short (or reduce a long)
    EXIT = "EXIT"      # flatten the position in this symbol


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    SL = "SL"
    SL_M = "SL-M"


class Bar(BaseModel):
    """One closed OHLCV bar. `ts` is the bar's OPEN time (exchange time, tz-aware)."""
    model_config = {"frozen": True}
    symbol: str
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class Signal(BaseModel):
    """What a strategy wants, emitted at a bar's close and acted on at the NEXT bar's open."""
    symbol: str
    action: Action
    qty: int | None = Field(default=None, ge=1, description="Override the sizing rule (shares or lots x lot size)")
    stop_loss: float | None = Field(default=None, gt=0)
    target: float | None = Field(default=None, gt=0)
    reason: str = ""
    confidence: float | None = Field(default=None, ge=0, le=1, description="Optional; used by the live risk rules")


class TradeProposal(BaseModel):
    """Phase 3: what strategy/research agents output. They can never call the broker."""
    symbol: str
    side: Side
    qty: int = Field(ge=1)
    order_type: OrderType = OrderType.MARKET
    entry: float | None = Field(default=None, gt=0)
    stop_loss: float | None = Field(default=None, gt=0)
    target: float | None = Field(default=None, gt=0)
    rationale: str
    confidence: float = Field(ge=0, le=1)
    agent_id: str
    segment: Segment = Segment.EQ_INTRADAY

    @model_validator(mode="after")
    def _stop_on_correct_side(self) -> TradeProposal:
        if self.entry is not None and self.stop_loss is not None:
            if self.side is Side.BUY and self.stop_loss >= self.entry:
                raise ValueError("stop_loss must be below entry for a BUY")
            if self.side is Side.SELL and self.stop_loss <= self.entry:
                raise ValueError("stop_loss must be above entry for a SELL")
        return self


class Timeframe(StrEnum):
    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    H1 = "60m"
    D1 = "1d"


SizingMode = Literal["fixed_qty", "pct_equity", "fixed_risk", "lots"]


class Sizing(BaseModel):
    mode: SizingMode = "pct_equity"
    qty: int = Field(default=1, ge=1, description="fixed_qty: shares; lots: number of lots")
    pct: float = Field(default=10.0, gt=0, le=100, description="pct_equity: % of equity per position")
    risk_pct: float = Field(default=1.0, gt=0, le=10, description="fixed_risk: % of equity lost if the stop is hit")
    lot_size: int = Field(default=1, ge=1)
