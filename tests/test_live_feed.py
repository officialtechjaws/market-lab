"""Real-time feed: tick -> bar aggregation (no look-ahead), the firm running on live ticks, FYERS socket adapter
(with a fake socket), and the wall-clock housekeeper."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update
from test_firm import add_version, buy_runner, make_firm, sf  # noqa: F401 - fixture

from firm.agents.firm import Firm, now_utc
from firm.agents.live_feed import FyersTickSource, LiveFeed, bucket_start
from firm.core.models import Timeframe
from firm.db.models import ApprovalRow, OrderRow

IST = ZoneInfo("Asia/Kolkata")


def ist(h, m, s=0):
    return datetime(2026, 12, 14, h, m, s, tzinfo=IST)            # a Monday


def test_bucket_alignment():
    assert bucket_start(ist(9, 17, 30), Timeframe.M5) == ist(9, 15)
    assert bucket_start(ist(9, 20), Timeframe.M5) == ist(9, 20)
    assert bucket_start(ist(10, 14, 59), Timeframe.M15) == ist(10, 0)
    assert bucket_start(ist(10, 16), Timeframe.H1) == ist(10, 15)
    with pytest.raises(ValueError):
        LiveFeed(Timeframe.D1)


def test_ticks_build_bars_without_lookahead():
    now = [ist(9, 16)]
    feed = LiveFeed(Timeframe.M5, clock=lambda: now[0])
    feed.on_tick("SBIN", 100, ist(9, 15, 5), 1000)
    feed.on_tick("SBIN", 103, ist(9, 16), 1500)
    feed.on_tick("SBIN", 99, ist(9, 18), 1800)
    feed.on_tick("SBIN", 0, ist(9, 18))                           # junk tick ignored
    assert feed.next() is None                                    # 09:15 bar still forming: strategies see nothing
    assert feed.history("SBIN", 5).empty
    feed.on_tick("SBIN", 101, ist(9, 20, 1), 2000)                # first tick of the next bar closes 09:15
    t = feed.next()
    assert t.ts == ist(9, 15)
    assert t.bars["SBIN"] == {"open": 100, "high": 103, "low": 99, "close": 99, "volume": 800}
    h = feed.history("SBIN", 5)
    assert len(h) == 1 and h.iloc[-1]["close"] == 99
    feed.on_tick("SBIN", 50, ist(9, 19))                          # late tick for a closed bar: price only
    assert feed.history("SBIN", 5).iloc[-1]["close"] == 99
    assert [p[1] for p in feed.drain_prices()] == [100, 103, 99, 101, 50]
    assert feed.drain_prices() == []
    now[0] = ist(9, 25, 1)                                        # quiet symbol: the clock closes the bar
    feed.on_tick("TCS", 3000, ist(9, 24))
    t = feed.next()
    assert t.ts == ist(9, 20) and set(t.bars) == {"SBIN", "TCS"} and t.bars["TCS"]["close"] == 3000
    assert feed.symbols() == ["SBIN", "TCS"] and feed.info()["ticks"] == 6


class FakeSource:
    def __init__(self):
        self.cb = None
        self.stopped = False

    def start(self, symbols, on_tick):
        self.symbols, self.cb = symbols, on_tick

    def stop(self):
        self.stopped = True


def test_firm_on_live_ticks(sf):  # noqa: F811
    f = Firm(sf, runner=buy_runner)
    f.set_risk_config(f.risk_cfg.model_copy(update={"enforce_market_hours": False}))
    a = f.create_agent("strategy", "bot", {"symbols": ["SBIN"], "timeframe": "5m", "sizing": {"mode": "fixed_qty", "qty": 10}},
                       add_version(sf))
    f.set_agent_enabled(a["id"], True)
    src = FakeSource()
    f.start("sample", "5m", days=10, step_seconds=0, background=False, feed="live", tick_source=src)
    assert src.symbols == ["SBIN"] and f.status()["feed"]["kind"] == "live"
    t0 = bucket_start(now_utc(), Timeframe.M5) - timedelta(minutes=10)
    f.feed.clock = lambda: t0 + timedelta(minutes=2)              # freeze the feed clock inside the first bar
    src.cb("SBIN", 500.0, t0 + timedelta(seconds=5), None)
    out = f.step()                                               # prices only: no bar closed yet -> no proposal
    assert out.get("idle") and f.tick_no == 1
    src.cb("SBIN", 505.0, t0 + timedelta(minutes=5, seconds=1), None)   # closes the bar
    f.step()
    with sf() as s:
        entry = s.scalar(select(OrderRow).where(OrderRow.purpose == "entry"))
    assert entry is not None and entry.status == "FILLED"        # MARKET fills at the last tick price (+ slippage)
    assert entry.avg_price == pytest.approx(505.1, abs=0.05)               # tick-rounded
    src.cb("SBIN", 506.0, t0 + timedelta(minutes=5, seconds=2), None)
    f.step()                                                     # bar still forming: prices only
    with sf() as s:
        assert [o.purpose for o in s.scalars(select(OrderRow).order_by(OrderRow.id))] == ["entry", "stop", "target"]
    st = f.status()
    assert st["live"]["ticks"] == 3 and st["replay_progress"] is None
    f.stop()
    assert src.stopped and not f.running and f.node_market() == {"done": True}


def test_fyers_tick_source_with_fake_socket():
    made = {}

    class Sock:
        def __init__(self, **kw):
            made.update(kw)
            self.subs = None

        def connect(self):
            made["on_connect"]()

        def subscribe(self, symbols, data_type):
            self.subs = (symbols, data_type)

        def unsubscribe(self, symbols):
            made["unsub"] = symbols

        def close_connection(self):
            raise RuntimeError("already closed")

    got = []
    src = FyersTickSource("APP-100", "tok", socket_factory=Sock)
    src.start(["SBIN", "NIFTY"], lambda *a: got.append(a))
    assert made["access_token"] == "APP-100:tok" and src.ws.subs == (["NSE:SBIN-EQ", "NSE:NIFTY50-INDEX"], "SymbolUpdate")
    made["on_message"]({"symbol": "NSE:SBIN-EQ", "ltp": 812.5, "exch_feed_time": 1765700000, "vol_traded_today": 12345})
    made["on_message"]([{"type": "cn", "message": "connected"}, {"symbol": "NSE:NIFTY50-INDEX", "ltp": 26000}])
    assert got[0][0] == "SBIN" and got[0][1] == 812.5 and got[0][2] == datetime.fromtimestamp(1765700000, UTC)
    assert got[1][:2] == ("NIFTY", 26000.0) and got[1][2] is None
    src.stop()                                                    # errors on close are swallowed
    assert made["unsub"] == ["NSE:SBIN-EQ", "NSE:NIFTY50-INDEX"]
    with pytest.raises(ValueError):
        FyersTickSource("", "")


def test_fyers_sdk_missing_or_real(monkeypatch, tmp_path):
    import sys
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "fyers_apiv3.FyersWebsocket", None)
        with pytest.raises(ValueError, match="requirements-fyers"):
            FyersTickSource("a", "b").start(["SBIN"], lambda *a: None)
    data_ws = pytest.importorskip("fyers_apiv3.FyersWebsocket.data_ws")
    calls = []
    monkeypatch.setattr(data_ws.FyersDataSocket, "connect", lambda self: calls.append(self))   # no network
    src = FyersTickSource("APP-100", "tok", log_dir=str(tmp_path))
    src.start(["SBIN"], lambda *a: None)                         # the real SDK accepts our constructor arguments
    assert calls and isinstance(src.ws, data_ws.FyersDataSocket)
    assert (tmp_path / "fyersDataSocket.log").exists()


def test_housekeeper_expires_and_reconciles_while_paused(sf):  # noqa: F811
    f, _ = make_firm(sf, approve_all=True)
    f.step()
    f.stop()                                                      # agents paused: the loop no longer runs
    with sf.begin() as s:
        s.execute(update(ApprovalRow).values(expires_at=now_utc() - timedelta(seconds=1)))
    seen = []
    f.bus.listeners.append(seen.append)
    f.housekeep_once(reconcile_every_s=0)
    with sf() as s:
        assert s.scalar(select(ApprovalRow)).status == "EXPIRED"
    assert f.last_reconcile["ok"]
    assert any(e["kind"] == "status" and e["data"]["reconcile_ok"] for e in seen)
    assert any(e["kind"] == "approval" and e["data"].get("status") == "EXPIRED" for e in seen)
    f.start_housekeeper(interval_s=0.01, reconcile_every_s=3600)
    f.start_housekeeper()                                          # second call is a no-op
    assert f.status()["housekeeper"]
    f.stop_housekeeper()
    f.housekeeper.join(1)
    assert not f.housekeeper.is_alive()


def test_bad_feed_kind(sf):  # noqa: F811
    f = Firm(sf, runner=buy_runner)
    a = f.create_agent("strategy", "bot", {"symbols": ["SBIN"]}, add_version(sf))
    f.set_agent_enabled(a["id"], True)
    with pytest.raises(ValueError, match="replay or live"):
        f.start(feed="satellite", background=False)
