from __future__ import annotations

import pytest

from firm.agents.execution import ExecutionAgent
from firm.broker.base import BrokerError, OrderRequest, OrderStatus, TransientBrokerError, clean_tag
from firm.broker.fyers import FyersBroker, _plain
from firm.broker.paper import PaperBroker
from firm.broker.ratelimit import RateLimiter
from firm.core.models import OrderType, Segment, Side


def req(**kw) -> OrderRequest:
    return OrderRequest(**({"symbol": "SBIN", "side": Side.BUY, "qty": 10, "tag": "ST001"} | kw))


# ------------------------------------------------------------------ order request / tags
def test_order_request_validation():
    with pytest.raises(ValueError):
        req(qty=0)
    with pytest.raises(ValueError):
        req(tag="bad tag!")
    with pytest.raises(ValueError):
        req(order_type=OrderType.LIMIT)
    with pytest.raises(ValueError):
        req(order_type=OrderType.SL_M)
    assert clean_tag("st-001_x") == "st001x"
    with pytest.raises(ValueError):
        clean_tag("--")


# ------------------------------------------------------------------ paper broker
def test_market_order_waits_for_price_then_fills_with_slippage_and_charges():
    b = PaperBroker(capital=100_000, slippage_pct=0.1)
    o = b.place_order(req())
    assert o.status is OrderStatus.PENDING
    fills = b.on_price("SBIN", 500.0)
    assert len(fills) == 1 and o.status is OrderStatus.FILLED
    assert fills[0].price == 500.5 and fills[0].charges > 0
    (p,) = b.positions()
    assert p.qty == 10 and p.avg_price == 500.5
    f = b.funds()
    assert f["equity"] == pytest.approx(100_000 + (500 - 500.5) * 10 - f["charges"], abs=0.01)


def test_round_trip_realized_and_flip():
    b = PaperBroker(slippage_pct=0)
    b.on_price("SBIN", 100.0)
    b.place_order(req(qty=10))
    b.on_price("SBIN", 110.0)
    b.place_order(req(side=Side.SELL, qty=15))                  # close 10 (+100) and go short 5 @110
    (p,) = b.positions()
    assert p.realized == 100 and p.qty == -5 and p.avg_price == 110
    b.on_price("SBIN", 100.0)
    (p,) = b.positions()
    assert p.unrealized == 50


def test_limit_and_stop_orders():
    b = PaperBroker(slippage_pct=0)
    b.on_price("SBIN", 100.0)
    lim = b.place_order(req(order_type=OrderType.LIMIT, limit_price=95.0))
    stop = b.place_order(req(side=Side.SELL, order_type=OrderType.SL_M, trigger_price=90.0, qty=10))
    assert lim.status is OrderStatus.PENDING and stop.status is OrderStatus.PENDING
    b.on_price("SBIN", 96.0)
    assert lim.status is OrderStatus.PENDING
    b.on_price("SBIN", 94.0)
    assert lim.status is OrderStatus.FILLED and lim.avg_price == 94.0
    b.on_price("SBIN", 89.0)
    assert stop.status is OrderStatus.FILLED and stop.avg_price == 89.0      # SL-M fills at market after the trigger
    assert b.positions()[0].qty == 0


def test_stop_limit_needs_limit_after_trigger():
    b = PaperBroker(slippage_pct=0)
    b.on_price("SBIN", 100.0)
    o = b.place_order(req(order_type=OrderType.SL, trigger_price=105.0, limit_price=106.0))
    b.on_price("SBIN", 107.0)                                   # triggered but above the limit
    assert o.status is OrderStatus.PENDING
    b.on_price("SBIN", 105.5)
    assert o.status is OrderStatus.FILLED


def test_sell_limit():
    b = PaperBroker(slippage_pct=0)
    b.on_price("SBIN", 100.0)
    o = b.place_order(req(side=Side.SELL, order_type=OrderType.LIMIT, limit_price=105.0))
    b.on_price("SBIN", 104.0)
    assert o.status is OrderStatus.PENDING
    b.on_price("SBIN", 106.0)
    assert o.status is OrderStatus.FILLED and o.avg_price == 106.0


def test_partial_fills_and_cancel():
    b = PaperBroker(slippage_pct=0, max_fill_qty=4)
    b.on_price("SBIN", 100.0)
    o = b.place_order(req(qty=10))
    assert o.status is OrderStatus.PARTIAL and o.filled_qty == 4
    b.on_price("SBIN", 101.0)
    assert o.filled_qty == 8 and o.avg_price == pytest.approx(100.5)
    b.cancel_order(o.order_id)
    assert o.status is OrderStatus.CANCELLED and "after 8 filled" in o.message
    assert len(o.fills) == 2
    with pytest.raises(BrokerError):
        b.cancel_order("nope")


def test_idempotent_client_id_and_delivery_short_rejected():
    b = PaperBroker()
    b.on_price("SBIN", 100.0)
    a = b.place_order(req(client_id="p1"))
    again = b.place_order(req(client_id="p1"))
    assert a is again and len(b.orders()) == 1
    r = b.place_order(req(side=Side.SELL, qty=20, segment=Segment.EQ_DELIVERY))   # holds only 10
    assert r.status is OrderStatus.REJECTED


def test_cancel_all_and_square_off_all():
    b = PaperBroker(slippage_pct=0)
    b.on_price("SBIN", 100.0)
    b.on_price("TCS", 3000.0)
    b.place_order(req(qty=5))
    b.place_order(req(symbol="TCS", side=Side.SELL, qty=2))
    b.place_order(req(order_type=OrderType.LIMIT, limit_price=50.0))
    assert len(b.cancel_all()) == 1
    b.square_off_all()
    assert all(p.qty == 0 for p in b.positions())


def test_listener_and_restore():
    b = PaperBroker(slippage_pct=0)
    seen = []
    b.listeners.append(lambda o, f: seen.append(f))
    b.on_price("SBIN", 100.0)
    b.place_order(req(qty=3))
    b2 = PaperBroker(slippage_pct=0)
    b2.restore(seen, {"SBIN": Segment.EQ_INTRADAY})
    assert b2.positions()[0].qty == 3 and b2.ltp("SBIN") == 100.0
    assert b2.on_price("SBIN", -1) == []


# ------------------------------------------------------------------ rate limiter
class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_rate_limiter_windows():
    c = Clock()
    rl = RateLimiter([(2, 1.0), (3, 10.0)], clock=c, sleep=c.sleep)
    assert rl.try_acquire() and rl.try_acquire()
    assert not rl.try_acquire()                                 # 2 per second
    rl.acquire()                                                # waits ~1s
    assert c.t == pytest.approx(1.0)
    assert not rl.try_acquire()                                 # 3 per 10s
    with pytest.raises(TimeoutError):
        rl.acquire(timeout=2)
    with pytest.raises(ValueError):
        RateLimiter([])


# ------------------------------------------------------------------ execution agent
class Flaky(PaperBroker):
    def __init__(self, fails, exc=TransientBrokerError):
        super().__init__()
        self.fails, self.exc, self.calls = fails, exc, 0

    def place_order(self, r):
        self.calls += 1
        if self.calls <= self.fails:
            raise self.exc("boom")
        return super().place_order(r)

    def cancel_order(self, oid):
        self.calls += 1
        if self.calls <= self.fails:
            raise self.exc("boom")
        return super().cancel_order(oid)


def test_execution_retries_transient_errors():
    slept = []
    b = Flaky(2)
    ex = ExecutionAgent(b, retries=3, backoff=0.1, sleep=slept.append)
    o, attempts, err = ex.submit(req())
    assert o is not None and attempts == 3 and err == ""
    assert slept == [0.1, 0.2]


def test_execution_gives_up_and_permanent_errors():
    ex = ExecutionAgent(Flaky(10), retries=2, backoff=0, sleep=lambda s: None)
    o, attempts, err = ex.submit(req())
    assert o is None and attempts == 3 and "gave up" in err
    ex = ExecutionAgent(Flaky(1, BrokerError), sleep=lambda s: None)
    o, attempts, err = ex.submit(req())
    assert o is None and attempts == 1 and err == "boom"


def test_execution_cancel():
    b = Flaky(1)
    ex = ExecutionAgent(b, sleep=lambda s: None)
    b.fails = 0
    o, _, _ = ex.submit(req(order_type=OrderType.LIMIT, limit_price=1.0))
    b.calls, b.fails = 0, 1
    bo, err = ex.cancel(o.order_id)
    assert bo.status is OrderStatus.CANCELLED and err == ""
    assert ex.cancel("missing")[1]


# ------------------------------------------------------------------ FYERS adapter (mocked HTTP)
class Resp:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        if self.body is None:
            raise ValueError("no json")
        return self.body


class FakeHttp:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def request(self, method, url, json=None, headers=None):
        self.calls.append((method, url, json, headers))
        r = self.routes[(method, url.rsplit("/api/v3", 1)[1])]
        if isinstance(r, Exception):
            raise r
        return r


def fy(routes):
    http = FakeHttp(routes)
    return FyersBroker("APP-100", "tok", client=http, limiter=RateLimiter([(100, 1.0)])), http


def test_fyers_place_order_body_and_auth():
    b, http = fy({("POST", "/orders/sync"): Resp(200, {"s": "ok", "id": "2512", "message": "placed"})})
    o = b.place_order(req(segment=Segment.EQ_INTRADAY, client_id="p1"))
    method, url, body, headers = http.calls[0]
    assert headers["Authorization"] == "APP-100:tok"
    assert body["symbol"] == "NSE:SBIN-EQ" and body["side"] == 1 and body["type"] == 2
    assert body["productType"] == "INTRADAY" and body["orderTag"] == "ST001"
    assert o.order_id == "2512" and o.status is OrderStatus.PENDING


def test_fyers_errors():
    b, _ = fy({("POST", "/orders/sync"): Resp(429, {})})
    with pytest.raises(TransientBrokerError):
        b.place_order(req())
    b, _ = fy({("POST", "/orders/sync"): Resp(200, {"s": "error", "message": "insufficient funds"})})
    with pytest.raises(BrokerError, match="insufficient"):
        b.place_order(req())
    b, _ = fy({("POST", "/orders/sync"): ConnectionError("down")})
    with pytest.raises(TransientBrokerError):
        b.place_order(req())
    b, _ = fy({("POST", "/orders/sync"): Resp(502, None)})
    with pytest.raises(TransientBrokerError):
        b.place_order(req())
    b, _ = fy({("POST", "/orders/sync"): Resp(400, None)})
    with pytest.raises(BrokerError):
        b.place_order(req())
    with pytest.raises(BrokerError):
        FyersBroker("", "")


def test_fyers_books():
    b, http = fy({
        ("GET", "/orders"): Resp(200, {"s": "ok", "orderBook": [
            {"id": "1", "symbol": "NSE:SBIN-EQ", "side": 1, "qty": 10, "filledQty": 4, "status": 6, "type": 1,
             "orderTag": "ST001", "productType": "INTRADAY", "tradedPrice": 500, "limitPrice": 501},
            {"id": "2", "symbol": "NSE:NIFTY26DECFUT", "side": -1, "qty": 75, "filledQty": 75, "status": 2, "type": 2,
             "productType": "MARGIN"}]}),
        ("GET", "/positions"): Resp(200, {"s": "ok", "netPositions": [
            {"symbol": "NSE:SBIN-EQ", "netQty": 4, "netAvg": 500, "ltp": 505, "realized_profit": 0, "productType": "INTRADAY"}]}),
        ("GET", "/funds"): Resp(200, {"s": "ok", "fund_limit": [{"title": "Total Balance", "equityAmount": 12345.5}]}),
        ("DELETE", "/orders/sync"): Resp(200, {"s": "ok"}),
        ("DELETE", "/positions"): Resp(200, {"s": "ok"}),
    })
    o1, o2 = b.orders()
    assert o1.status is OrderStatus.PARTIAL and o1.symbol == "SBIN" and o1.order_type is OrderType.LIMIT
    assert o2.status is OrderStatus.FILLED and o2.segment is Segment.FUT and o2.side is Side.SELL
    (p,) = b.positions()
    assert p.qty == 4 and p.unrealized == 20
    f = b.funds()
    assert f["Total Balance"] == 12345.5 and f["capital"] == 12345.5 and f["unrealized"] == 20
    assert f["equity"] == 12365.5 and f["exposure"] == 2020
    assert b.ltp("SBIN") == 505 and b.ltp("TCS") is None
    gets = sum(1 for c in http.calls if c[0] == "GET")
    b.orders(), b.positions(), b.funds()                        # served from the short read cache
    assert sum(1 for c in http.calls if c[0] == "GET") == gets
    assert b.cancel_order("1").order_id == "1"                  # cancel invalidates the cache -> fresh order book
    assert sum(1 for c in http.calls if c[0] == "GET") == gets + 1
    with pytest.raises(BrokerError):
        b.cancel_order("99")
    assert b.square_off_all() == []
    assert http.calls[-1][0] == "DELETE" and http.calls[-1][2] == {"exit_all": 1}
    assert http.calls[-1][3]["version"] == "3"
    assert _plain("NSE:SBIN-EQ") == "SBIN" and _plain("NSE:NIFTY26DECFUT") == "NSE:NIFTY26DECFUT"


def test_fyers_login_helpers():
    from firm.broker.fyers import auth_url, exchange_auth_code
    u = auth_url("APP-100", "https://firm.example/api/fyers/callback", "abc")
    assert u.startswith("https://api-t1.fyers.in/api/v3/generate-authcode?") and "client_id=APP-100" in u
    assert "response_type=code" in u and "state=abc" in u and "redirect_uri=https%3A%2F%2Ffirm.example" in u

    class C:
        def __init__(self, resp):
            self.resp, self.sent = resp, None

        def post(self, url, json):
            self.sent = (url, json)
            return self.resp
    import hashlib
    c = C(Resp(200, {"s": "ok", "access_token": "TOKEN"}))
    assert exchange_auth_code("APP-100", "SECRET", "CODE", client=c) == "TOKEN"
    assert c.sent[0].endswith("/validate-authcode")
    assert c.sent[1] == {"grant_type": "authorization_code", "code": "CODE",
                         "appIdHash": hashlib.sha256(b"APP-100:SECRET").hexdigest()}
    with pytest.raises(BrokerError, match="invalid"):
        exchange_auth_code("A", "S", "C", client=C(Resp(200, {"s": "error", "message": "invalid auth code"})))
    with pytest.raises(BrokerError, match="not JSON"):
        exchange_auth_code("A", "S", "C", client=C(Resp(500, None)))


def test_fyers_profile_and_order_limiter():
    b, http = fy({("GET", "/profile"): Resp(200, {"s": "ok", "data": {"name": "OWNER"}}),
                  ("POST", "/orders/sync"): Resp(200, {"s": "ok", "id": "1"})})
    assert b.profile() == {"name": "OWNER"}
    t = [0.0]
    b.order_limiter = RateLimiter([(2, 1.0)], clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    for i in range(3):
        b.place_order(req(client_id=f"x{i}"))
    assert t[0] >= 1.0                                          # third order waited for the 1-second window
