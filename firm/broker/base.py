"""Broker adapter interface. The execution agent is the ONLY caller (enforced by convention + tests); strategy and
research agents only produce TradeProposals. FYERS v3 now; Zerodha Kite / Dhan plug in by implementing this class."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from firm.core.models import OrderType, Segment, Side


class OrderStatus(StrEnum):
    PENDING = "PENDING"            # accepted, waiting (limit / stop not reached)
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"

    @property
    def is_open(self) -> bool:
        return self in (OrderStatus.PENDING, OrderStatus.PARTIAL)


TAG_RE = re.compile(r"^[A-Za-z0-9]{1,20}$")


def clean_tag(agent_id: str) -> str:
    """Broker order tags (SEBI algo framework: every algo order carries an identifier). FYERS accepts short
    alphanumeric tags; we derive one from the agent id so per-agent stats can be rebuilt from the broker's order book."""
    tag = re.sub(r"[^A-Za-z0-9]", "", agent_id)[:20]
    if not tag:
        raise ValueError("agent_id gives an empty order tag")
    return tag


@dataclass
class OrderRequest:
    symbol: str
    side: Side
    qty: int
    tag: str
    segment: Segment = Segment.EQ_INTRADAY
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = None
    trigger_price: float | None = None
    client_id: str = ""            # our idempotency key (proposal id); never placed twice

    def __post_init__(self) -> None:
        if self.qty < 1:
            raise ValueError("qty must be >= 1")
        if not TAG_RE.match(self.tag):
            raise ValueError(f"invalid order tag {self.tag!r}")
        if self.order_type is OrderType.LIMIT and not self.limit_price:
            raise ValueError("LIMIT order needs limit_price")
        if self.order_type in (OrderType.SL, OrderType.SL_M) and not self.trigger_price:
            raise ValueError("stop order needs trigger_price")


@dataclass
class Fill:
    order_id: str
    symbol: str
    side: Side
    qty: int
    price: float
    ts: datetime
    charges: float = 0.0


@dataclass
class BrokerOrder:
    order_id: str
    symbol: str
    side: Side
    qty: int
    order_type: OrderType
    status: OrderStatus
    tag: str
    segment: Segment
    filled_qty: int = 0
    avg_price: float | None = None
    limit_price: float | None = None
    trigger_price: float | None = None
    message: str = ""
    client_id: str = ""
    ts: datetime | None = None
    fills: list[Fill] = field(default_factory=list)


@dataclass
class BrokerPosition:
    symbol: str
    qty: int                       # signed
    avg_price: float
    ltp: float
    realized: float
    segment: Segment = Segment.EQ_INTRADAY

    @property
    def unrealized(self) -> float:
        return (self.ltp - self.avg_price) * self.qty if self.qty else 0.0


class BrokerError(Exception):
    """Permanent error (rejected, bad request). Not retried."""


class TransientBrokerError(BrokerError):
    """Timeout / 5xx / rate-limit. The execution agent retries these with backoff."""


class Broker(ABC):
    name: str = "broker"
    live: bool = False

    @abstractmethod
    def place_order(self, req: OrderRequest) -> BrokerOrder: ...

    @abstractmethod
    def cancel_order(self, order_id: str) -> BrokerOrder: ...

    @abstractmethod
    def orders(self) -> list[BrokerOrder]: ...

    @abstractmethod
    def positions(self) -> list[BrokerPosition]: ...

    @abstractmethod
    def funds(self) -> dict[str, float]: ...

    def ltp(self, symbol: str) -> float | None:     # optional; the market-data agent normally supplies prices
        return None

    def cancel_all(self) -> list[BrokerOrder]:
        return [self.cancel_order(o.order_id) for o in self.orders() if o.status.is_open]

    def square_off_all(self, tag: str = "KILLSWITCH") -> list[BrokerOrder]:
        out = []
        for p in self.positions():
            if p.qty:
                side = Side.SELL if p.qty > 0 else Side.BUY
                out.append(self.place_order(OrderRequest(symbol=p.symbol, side=side, qty=abs(p.qty), tag=tag, segment=p.segment)))
        return out
