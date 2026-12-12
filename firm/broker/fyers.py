"""FYERS API v3 order adapter (REST). Used only in LIVE mode, which needs MODE=live in .env AND a confirmation in the
dashboard (and, per strategy, a saved backtest). Phase 5 adds the login/token refresh flow and static-IP checks.

Field values follow the FYERS v3 docs as understood at the time of writing and are marked VERIFY where the docs
should be re-checked before the first live order: order `type` codes, `productType` names, order-book `status`
codes, and the `orderTag` format."""
from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from firm.core.models import OrderType, Segment, Side
from firm.data.providers import FyersProvider

from .base import Broker, BrokerError, BrokerOrder, BrokerPosition, OrderRequest, OrderStatus, TransientBrokerError
from .ratelimit import RateLimiter

BASE = "https://api-t1.fyers.in/api/v3"
TYPE = {OrderType.LIMIT: 1, OrderType.MARKET: 2, OrderType.SL_M: 3, OrderType.SL: 4}           # VERIFY
PRODUCT = {Segment.EQ_INTRADAY: "INTRADAY", Segment.EQ_DELIVERY: "CNC", Segment.FUT: "MARGIN",  # VERIFY
           Segment.OPT: "MARGIN", Segment.COMMODITY_FUT: "MARGIN"}
STATUS = {1: OrderStatus.CANCELLED, 2: OrderStatus.FILLED, 4: OrderStatus.PENDING, 5: OrderStatus.REJECTED,  # VERIFY
          6: OrderStatus.PENDING, 3: OrderStatus.PENDING}
SEGMENT_OF_PRODUCT = {"INTRADAY": Segment.EQ_INTRADAY, "CNC": Segment.EQ_DELIVERY, "MARGIN": Segment.FUT}


class FyersBroker(Broker):
    name = "fyers"
    live = True

    def __init__(self, app_id: str | None = None, token: str | None = None, client: Any = None,
                 limiter: RateLimiter | None = None):
        self.app_id = app_id or os.environ.get("FYERS_APP_ID", "")
        self.token = token or os.environ.get("FYERS_ACCESS_TOKEN", "")
        if not (self.app_id and self.token):
            raise BrokerError("FYERS is not configured: set FYERS_APP_ID and FYERS_ACCESS_TOKEN in .env")
        if client is None:
            import httpx
            client = httpx.Client(timeout=15)
        self.client = client
        # FYERS API limits (VERIFY): 10/s, 200/min. Keeps us under the SEBI retail order-rate threshold too.
        self.limiter = limiter or RateLimiter([(10, 1.0), (200, 60.0)])

    # ------------------------------------------------------------------ http
    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        self.limiter.acquire()
        try:
            r = self.client.request(method, BASE + path, json=body,
                                    headers={"Authorization": f"{self.app_id}:{self.token}"})
        except Exception as e:                                         # network errors: retryable
            raise TransientBrokerError(f"FYERS {method} {path}: {e}") from e
        if r.status_code == 429 or r.status_code >= 500:
            raise TransientBrokerError(f"FYERS {method} {path}: HTTP {r.status_code}")
        try:
            j = r.json()
        except ValueError as e:
            raise BrokerError(f"FYERS {method} {path}: HTTP {r.status_code}, not JSON") from e
        if r.status_code >= 400 or j.get("s") != "ok":
            raise BrokerError(f"FYERS {method} {path}: {j.get('message') or j}")
        return j

    # ------------------------------------------------------------------ orders
    def place_order(self, req: OrderRequest) -> BrokerOrder:
        body = {"symbol": FyersProvider.broker_symbol(req.symbol), "qty": req.qty, "type": TYPE[req.order_type],
                "side": 1 if req.side is Side.BUY else -1, "productType": PRODUCT[req.segment],
                "limitPrice": req.limit_price or 0, "stopPrice": req.trigger_price or 0, "validity": "DAY",
                "disclosedQty": 0, "offlineOrder": False, "stopLoss": 0, "takeProfit": 0, "orderTag": req.tag}
        j = self._call("POST", "/orders/sync", body)
        return BrokerOrder(order_id=str(j.get("id", "")), symbol=req.symbol, side=req.side, qty=req.qty,
                           order_type=req.order_type, status=OrderStatus.PENDING, tag=req.tag, segment=req.segment,
                           limit_price=req.limit_price, trigger_price=req.trigger_price, message=j.get("message", ""),
                           client_id=req.client_id, ts=datetime.now(UTC))

    def cancel_order(self, order_id: str) -> BrokerOrder:
        self._call("DELETE", "/orders/sync", {"id": order_id})
        for o in self.orders():
            if o.order_id == order_id:
                return o
        raise BrokerError(f"order {order_id} not in the order book after cancel")

    def orders(self) -> list[BrokerOrder]:
        j = self._call("GET", "/orders")
        out = []
        for o in j.get("orderBook") or []:
            status = STATUS.get(int(o.get("status", 0)), OrderStatus.PENDING)
            filled = int(o.get("filledQty") or 0)
            if status is OrderStatus.PENDING and filled:
                status = OrderStatus.PARTIAL
            out.append(BrokerOrder(
                order_id=str(o.get("id")), symbol=_plain(o.get("symbol", "")), side=Side.BUY if o.get("side") == 1 else Side.SELL,
                qty=int(o.get("qty") or 0), order_type=_type(o.get("type")), status=status, tag=o.get("orderTag", "") or "",
                segment=SEGMENT_OF_PRODUCT.get(o.get("productType", ""), Segment.EQ_INTRADAY), filled_qty=filled,
                avg_price=float(o.get("tradedPrice") or 0) or None, limit_price=o.get("limitPrice") or None,
                trigger_price=o.get("stopPrice") or None, message=o.get("message", "") or ""))
        return out

    def positions(self) -> list[BrokerPosition]:
        j = self._call("GET", "/positions")
        return [BrokerPosition(symbol=_plain(p.get("symbol", "")), qty=int(p.get("netQty") or 0),
                               avg_price=float(p.get("netAvg") or 0), ltp=float(p.get("ltp") or 0),
                               realized=float(p.get("realized_profit") or 0),
                               segment=SEGMENT_OF_PRODUCT.get(p.get("productType", ""), Segment.EQ_INTRADAY))
                for p in j.get("netPositions") or []]

    def funds(self) -> dict[str, float]:
        j = self._call("GET", "/funds")
        return {str(f.get("title")): float(f.get("equityAmount") or 0) for f in j.get("fund_limit") or []}

    def square_off_all(self, tag: str = "KILLSWITCH") -> list[BrokerOrder]:
        self._call("DELETE", "/positions", {})                         # FYERS "exit all positions"
        return []


def _plain(sym: str) -> str:
    """NSE:SBIN-EQ -> SBIN; derivatives keep the full broker symbol."""
    return sym.split(":", 1)[1][:-3] if sym.endswith("-EQ") and ":" in sym else sym


def _type(code: Any) -> OrderType:
    inv = {v: k for k, v in TYPE.items()}
    return inv.get(int(code or 2), OrderType.MARKET)
