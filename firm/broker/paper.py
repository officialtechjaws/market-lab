"""Paper broker: the default. Simulates the exchange against the prices the market-data agent feeds in.

* MARKET orders fill at the last price with adverse slippage (or wait for the first price if none is known yet)
* LIMIT orders fill when the price trades through the limit; SL / SL-M trigger when the price crosses the trigger
* optional `max_fill_qty` simulates thin liquidity -> partial fills, so the execution agent's handling is exercised
* Indian charges per fill from firm/core/charges.yaml
* state can be rebuilt from stored fills after a restart (`restore`)
"""
from __future__ import annotations

import itertools
import threading
from datetime import UTC, datetime

from firm.core.charges import ChargesCalculator
from firm.core.models import OrderType, Segment, Side

from .base import Broker, BrokerError, BrokerOrder, BrokerPosition, Fill, OrderRequest, OrderStatus


class _Pos:
    __slots__ = ("avg", "qty", "realized", "segment")

    def __init__(self, segment: Segment):
        self.qty, self.avg, self.realized, self.segment = 0, 0.0, 0.0, segment

    def apply(self, side: Side, qty: int, price: float) -> float:
        """Update with a fill; returns realized P&L from the part that closed an existing position."""
        signed = qty if side is Side.BUY else -qty
        realized = 0.0
        if self.qty == 0 or (self.qty > 0) == (signed > 0):          # open / add
            total = self.qty + signed
            self.avg = (self.avg * abs(self.qty) + price * qty) / abs(total)
            self.qty = total
            return 0.0
        closing = min(abs(signed), abs(self.qty))
        realized = (price - self.avg) * closing * (1 if self.qty > 0 else -1)
        self.qty += signed
        if self.qty == 0:
            self.avg = 0.0
        elif (self.qty > 0) == (signed > 0):                         # flipped through zero
            self.avg = price
        self.realized += realized
        return realized


class PaperBroker(Broker):
    name = "paper"
    live = False

    def __init__(self, capital: float = 1_000_000, slippage_pct: float = 0.02, max_fill_qty: int | None = None,
                 charges: ChargesCalculator | None = None):
        self.capital = capital
        self.slippage = slippage_pct / 100
        self.max_fill_qty = max_fill_qty
        self.calc = charges or ChargesCalculator()
        self.lock = threading.RLock()
        self.prices: dict[str, float] = {}
        self.price_ts: dict[str, datetime] = {}
        self._orders: dict[str, BrokerOrder] = {}
        self._pos: dict[str, _Pos] = {}
        self.charges_paid = 0.0
        self._ids = itertools.count(1)
        self.listeners: list = []                                    # callables(order, fill) on every fill

    # ------------------------------------------------------------------ prices
    def on_price(self, symbol: str, price: float, ts: datetime | None = None) -> list[Fill]:
        if price <= 0:
            return []
        with self.lock:
            self.prices[symbol] = price
            self.price_ts[symbol] = ts or datetime.now(UTC)
            fills = []
            for o in list(self._orders.values()):
                if o.symbol == symbol and o.status.is_open:
                    f = self._try_fill(o)
                    if f:
                        fills.append(f)
            return fills

    def ltp(self, symbol: str) -> float | None:
        return self.prices.get(symbol)

    # ------------------------------------------------------------------ orders
    def place_order(self, req: OrderRequest) -> BrokerOrder:
        with self.lock:
            if req.client_id:
                for o in self._orders.values():                      # idempotent on client_id
                    if o.client_id == req.client_id:
                        return o
            if req.segment is Segment.EQ_DELIVERY and req.side is Side.SELL:
                held = self._pos.get(req.symbol)
                if not held or held.qty < req.qty:
                    o = self._new(req, OrderStatus.REJECTED, "short selling is not allowed in delivery (CNC)")
                    return o
            o = self._new(req, OrderStatus.PENDING)
            self._try_fill(o)
            return o

    def _new(self, req: OrderRequest, status: OrderStatus, msg: str = "") -> BrokerOrder:
        oid = f"P{next(self._ids):08d}"
        o = BrokerOrder(order_id=oid, symbol=req.symbol, side=req.side, qty=req.qty, order_type=req.order_type,
                        status=status, tag=req.tag, segment=req.segment, limit_price=req.limit_price,
                        trigger_price=req.trigger_price, message=msg, client_id=req.client_id,
                        ts=self.price_ts.get(req.symbol) or datetime.now(UTC))
        self._orders[oid] = o
        return o

    def _fill_price(self, o: BrokerOrder, px: float) -> float | None:
        buy = o.side is Side.BUY
        slip = px * (1 + self.slippage if buy else 1 - self.slippage)
        if o.order_type is OrderType.MARKET:
            return slip
        if o.order_type is OrderType.LIMIT:
            lim = o.limit_price or 0.0
            return min(px, lim) if buy and px <= lim else (max(px, lim) if not buy and px >= lim else None)
        trig = o.trigger_price or 0.0
        hit = px >= trig if buy else px <= trig
        if not hit:
            return None
        if o.order_type is OrderType.SL and o.limit_price:              # stop-limit: limit after trigger
            lim = o.limit_price
            if (buy and slip > lim) or (not buy and slip < lim):
                return None
        return slip

    def _try_fill(self, o: BrokerOrder) -> Fill | None:
        px = self.prices.get(o.symbol)
        if px is None:
            return None
        fp = self._fill_price(o, px)
        if fp is None:
            return None
        remaining = o.qty - o.filled_qty
        q = min(remaining, self.max_fill_qty) if self.max_fill_qty else remaining
        fp = round(fp, 2)
        ch = self.calc.order(o.segment, o.side, q, fp).total
        pos = self._pos.setdefault(o.symbol, _Pos(o.segment))
        pos.apply(o.side, q, fp)
        self.charges_paid += ch
        o.avg_price = round(((o.avg_price or 0) * o.filled_qty + fp * q) / (o.filled_qty + q), 4)
        o.filled_qty += q
        o.status = OrderStatus.FILLED if o.filled_qty >= o.qty else OrderStatus.PARTIAL
        f = Fill(order_id=o.order_id, symbol=o.symbol, side=o.side, qty=q, price=fp,
                 ts=self.price_ts.get(o.symbol) or datetime.now(UTC), charges=round(ch, 2))
        o.fills.append(f)
        for cb in self.listeners:
            cb(o, f)
        return f

    def cancel_order(self, order_id: str) -> BrokerOrder:
        with self.lock:
            o = self._orders.get(order_id)
            if o is None:
                raise BrokerError(f"unknown order {order_id}")
            if o.status.is_open:
                o.status = OrderStatus.CANCELLED
                o.message = "cancelled" + (f" after {o.filled_qty} filled" if o.filled_qty else "")
            return o

    def orders(self) -> list[BrokerOrder]:
        with self.lock:
            return list(self._orders.values())

    def positions(self) -> list[BrokerPosition]:
        with self.lock:
            return [BrokerPosition(symbol=s, qty=p.qty, avg_price=round(p.avg, 4), ltp=self.prices.get(s, p.avg),
                                   realized=round(p.realized, 2), segment=p.segment)
                    for s, p in self._pos.items() if p.qty or p.realized]

    def funds(self) -> dict[str, float]:
        with self.lock:
            pos = self.positions()
            realized = sum(p.realized for p in pos)
            unreal = sum(p.unrealized for p in pos)
            used = sum(abs(p.qty) * p.ltp for p in pos)
            equity = self.capital + realized + unreal - self.charges_paid
            return {"capital": self.capital, "realized": round(realized, 2), "unrealized": round(unreal, 2),
                    "charges": round(self.charges_paid, 2), "equity": round(equity, 2), "exposure": round(used, 2)}

    def restore(self, fills: list[Fill], segments: dict[str, Segment] | None = None) -> None:
        """Rebuild positions after a restart from fills stored in the database (paper mode)."""
        with self.lock:
            for f in fills:
                seg = (segments or {}).get(f.symbol, Segment.EQ_INTRADAY)
                self._pos.setdefault(f.symbol, _Pos(seg)).apply(f.side, f.qty, f.price)
                self.charges_paid += f.charges
                self.prices.setdefault(f.symbol, f.price)
