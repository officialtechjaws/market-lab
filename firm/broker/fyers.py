"""FYERS API v3 order adapter (REST). Used only in LIVE mode, which needs MODE=live in .env AND a typed confirmation
in the dashboard (and, per strategy, a saved backtest).

Checked against the official fyers-apiv3 3.3.0 SDK source: base URL, endpoints, the `Authorization: app_id:token`
header, order `type` codes (1 limit, 2 market, 3 SL-M, 4 SL-L), `side` (1 / -1), `productType` names, the exit-all
payload, and the login flow (generate-authcode -> validate-authcode with appIdHash = sha256(app_id:secret)).
Order-book `status` codes (1 cancelled, 2 traded, 4 transit, 5 rejected, 6 pending, 7 expired) follow the FYERS API
docs; the SDK does not list them.

SEBI retail-algo rules (in force since 1 Apr 2026, see docs/DEPLOY.md): orders are accepted only from the static IP
registered for the app, the access token needs a daily 2FA login (no refresh-token sessions), at most 10 orders per
second, and the exchange converts MARKET orders to market-price-protection orders."""
from __future__ import annotations

import hashlib
import os
import time
import urllib.parse
from datetime import UTC, datetime
from typing import Any

from firm.core.models import OrderType, Segment, Side
from firm.data.providers import FyersProvider

from .base import Broker, BrokerError, BrokerOrder, BrokerPosition, OrderRequest, OrderStatus, TransientBrokerError
from .ratelimit import RateLimiter

BASE = "https://api-t1.fyers.in/api/v3"
TYPE = {OrderType.LIMIT: 1, OrderType.MARKET: 2, OrderType.SL_M: 3, OrderType.SL: 4}
PRODUCT = {Segment.EQ_INTRADAY: "INTRADAY", Segment.EQ_DELIVERY: "CNC", Segment.FUT: "MARGIN",
           Segment.OPT: "MARGIN", Segment.COMMODITY_FUT: "MARGIN"}
STATUS = {1: OrderStatus.CANCELLED, 2: OrderStatus.FILLED, 3: OrderStatus.PENDING, 4: OrderStatus.PENDING,
          5: OrderStatus.REJECTED, 6: OrderStatus.PENDING, 7: OrderStatus.CANCELLED}
SEGMENT_OF_PRODUCT = {"INTRADAY": Segment.EQ_INTRADAY, "CNC": Segment.EQ_DELIVERY, "MARGIN": Segment.FUT}


# ---------------------------------------------------------------------------------------------- daily login
def auth_url(app_id: str, redirect_uri: str, state: str) -> str:
    """Step 1: send the owner's browser here; FYERS redirects back to redirect_uri?auth_code=...&state=..."""
    q = urllib.parse.urlencode({"client_id": app_id, "redirect_uri": redirect_uri, "response_type": "code", "state": state})
    return f"{BASE}/generate-authcode?{q}"


def exchange_auth_code(app_id: str, secret: str, auth_code: str, client: Any = None) -> str:
    """Step 2: auth_code -> access token (valid for the trading day)."""
    if client is None:
        import httpx
        client = httpx.Client(timeout=15)
    body = {"grant_type": "authorization_code", "appIdHash": hashlib.sha256(f"{app_id}:{secret}".encode()).hexdigest(),
            "code": auth_code}
    r = client.post(f"{BASE}/validate-authcode", json=body)
    try:
        j = r.json()
    except ValueError as e:
        raise BrokerError(f"FYERS login: HTTP {r.status_code}, not JSON") from e
    if j.get("s") != "ok" or not j.get("access_token"):
        raise BrokerError(f"FYERS login failed: {j.get('message') or j}")
    return str(j["access_token"])


class FyersBroker(Broker):
    name = "fyers"
    live = True

    def __init__(self, app_id: str | None = None, token: str | None = None, client: Any = None,
                 limiter: RateLimiter | None = None, order_limiter: RateLimiter | None = None, cache_s: float = 2.0,
                 clock=time.monotonic):
        self.app_id = app_id or os.environ.get("FYERS_APP_ID", "")
        self.token = token or os.environ.get("FYERS_ACCESS_TOKEN", "")
        if not (self.app_id and self.token):
            raise BrokerError("FYERS is not logged in: use the daily login on the Live page (or set FYERS_ACCESS_TOKEN)")
        if client is None:
            import httpx
            client = httpx.Client(timeout=15)
        self.client = client
        # every API call: FYERS 10/s and 200/min. Orders (place / cancel) also: SEBI's 10 orders per second.
        self.limiter = limiter or RateLimiter([(10, 1.0), (200, 60.0)])
        self.order_limiter = order_limiter or RateLimiter([(10, 1.0)])
        self.cache_s, self.clock = cache_s, clock
        self._cache: dict[str, tuple[float, Any]] = {}

    # ------------------------------------------------------------------ http
    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        self.limiter.acquire()
        try:
            r = self.client.request(method, BASE + path, json=body,
                                    headers={"Authorization": f"{self.app_id}:{self.token}", "version": "3"})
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

    def _cached(self, key: str, path: str) -> dict[str, Any]:
        """Reads are cached for a moment so the monitor loop cannot eat the 200/min budget that orders need."""
        hit = self._cache.get(key)
        if hit and self.clock() - hit[0] < self.cache_s:
            return hit[1]
        j = self._call("GET", path)
        self._cache[key] = (self.clock(), j)
        return j

    def invalidate(self) -> None:
        self._cache.clear()

    def profile(self) -> dict[str, Any]:
        """Cheap token check (no order permission needed)."""
        return self._call("GET", "/profile").get("data") or {}

    # ------------------------------------------------------------------ orders
    def place_order(self, req: OrderRequest) -> BrokerOrder:
        body = {"symbol": FyersProvider.broker_symbol(req.symbol), "qty": req.qty, "type": TYPE[req.order_type],
                "side": 1 if req.side is Side.BUY else -1, "productType": PRODUCT[req.segment],
                "limitPrice": req.limit_price or 0, "stopPrice": req.trigger_price or 0, "validity": "DAY",
                "disclosedQty": 0, "offlineOrder": False, "stopLoss": 0, "takeProfit": 0, "orderTag": req.tag}
        self.order_limiter.acquire()
        try:
            j = self._call("POST", "/orders/sync", body)
        finally:
            self.invalidate()
        return BrokerOrder(order_id=str(j.get("id", "")), symbol=req.symbol, side=req.side, qty=req.qty,
                           order_type=req.order_type, status=OrderStatus.PENDING, tag=req.tag, segment=req.segment,
                           limit_price=req.limit_price, trigger_price=req.trigger_price, message=j.get("message", ""),
                           client_id=req.client_id, ts=datetime.now(UTC))

    def cancel_order(self, order_id: str) -> BrokerOrder:
        self.order_limiter.acquire()
        try:
            self._call("DELETE", "/orders/sync", {"id": order_id})
        finally:
            self.invalidate()
        for o in self.orders():
            if o.order_id == order_id:
                return o
        raise BrokerError(f"order {order_id} not in the order book after cancel")

    def orders(self) -> list[BrokerOrder]:
        j = self._cached("orders", "/orders")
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
        j = self._cached("positions", "/positions")
        return [BrokerPosition(symbol=_plain(p.get("symbol", "")), qty=int(p.get("netQty") or 0),
                               avg_price=float(p.get("netAvg") or 0), ltp=float(p.get("ltp") or 0),
                               realized=float(p.get("realized_profit") or 0),
                               segment=SEGMENT_OF_PRODUCT.get(p.get("productType", ""), Segment.EQ_INTRADAY))
                for p in j.get("netPositions") or []]

    def ltp(self, symbol: str) -> float | None:
        for p in self.positions():
            if p.symbol == symbol and p.ltp:
                return p.ltp
        return None

    def funds(self) -> dict[str, float]:
        """Same keys as the paper broker (capital / realized / unrealized / charges / equity / exposure) plus the raw
        FYERS lines, so the risk manager and dashboard work unchanged."""
        j = self._cached("funds", "/funds")
        raw = {str(f.get("title")): float(f.get("equityAmount") or 0) for f in j.get("fund_limit") or []}
        pos = self.positions()
        unreal = sum(p.unrealized for p in pos)
        capital = raw.get("Total Balance", 0.0)
        return {**raw, "capital": capital, "realized": raw.get("Realized Profit and Loss", 0.0),
                "unrealized": round(unreal, 2), "charges": 0.0, "equity": round(capital + unreal, 2),
                "exposure": round(sum(abs(p.qty * (p.ltp or p.avg_price)) for p in pos), 2)}

    def square_off_all(self, tag: str = "KILLSWITCH") -> list[BrokerOrder]:
        """FYERS 'exit all positions' (DELETE /positions {"exit_all": 1}). Last resort of the kill switch."""
        try:
            self._call("DELETE", "/positions", {"exit_all": 1})
        finally:
            self.invalidate()
        return []


def _plain(sym: str) -> str:
    """NSE:SBIN-EQ -> SBIN; derivatives keep the full broker symbol."""
    return sym.split(":", 1)[1][:-3] if sym.endswith("-EQ") and ":" in sym else sym


def _type(code: Any) -> OrderType:
    inv = {v: k for k, v in TYPE.items()}
    return inv.get(int(code or 2), OrderType.MARKET)
