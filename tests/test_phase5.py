"""Phase 5: owner login (password + TOTP), the LIVE gate, polled fills from a live-style broker, FYERS daily login."""
from __future__ import annotations

import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_firm import add_version, buy_runner, sf  # noqa: F401 - fixture
from test_live_feed import FakeSource

from firm import audit
from firm.agents.firm import LIVE_CONFIRM, Firm, now_utc
from firm.agents.live_feed import bucket_start
from firm.auth import Auth, hash_password, new_totp_secret, totp, totp_uri, verify_password
from firm.broker.paper import PaperBroker
from firm.core.models import Timeframe
from firm.db.models import AuditLog, FillRow, OrderRow


# ---------------------------------------------------------------------------------------------- auth
def test_password_and_totp():
    h = hash_password("correct horse battery", n=2**12)
    assert h.startswith("scrypt:") and "$" not in h
    assert verify_password("correct horse battery", h) and not verify_password("wrong", h)
    assert not verify_password("x", "garbage") and not verify_password("x", "md5:1:1:1:AA==:AA==")
    with pytest.raises(ValueError):
        hash_password("short")
    # RFC 6238 test vector (SHA1, secret "12345678901234567890", T=59s -> 94287082, last 6 digits)
    assert totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 59 // 30, digits=8) == "94287082"
    assert totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 1) == "287082"
    sec = new_totp_secret()
    assert len(sec) == 32 and totp_uri(sec).startswith("otpauth://totp/AI%20Firm%3Aowner?secret=" + sec)


def test_login_replay_lockout_and_expiry():
    now = [1_000_000.0]
    sec = new_totp_secret()
    a = Auth(hash_password("correct horse battery", n=2**12), sec, session_hours=1, clock=lambda: now[0])
    code = totp(sec, int(now[0] // 30))
    tok = a.login("correct horse battery", code, "1.2.3.4")
    assert a.check(tok) and not a.check("nope") and not a.check(None)
    with pytest.raises(PermissionError, match="wrong"):
        a.login("correct horse battery", code, "1.2.3.4")          # the same code cannot be used twice
    for _ in range(4):
        with pytest.raises(PermissionError):
            a.login("bad password!", "000000", "1.2.3.4")
    with pytest.raises(PermissionError, match="too many"):
        a.login("correct horse battery", totp(sec, int(now[0] // 30) + 1), "1.2.3.4")
    now[0] += 301                                                     # window passed
    tok2 = a.login("correct horse battery", totp(sec, int(now[0] // 30)), "1.2.3.4")
    a.logout(tok2)
    assert not a.check(tok2)
    now[0] += 3601
    assert not a.check(tok)                                           # session expired
    assert Auth().check(None)                                         # login not configured: open (dev only)
    with pytest.raises(PermissionError, match="not configured"):
        Auth().login("x", "y")


# ---------------------------------------------------------------------------------------------- the LIVE gate
class PolledBroker:
    """A live-style broker: no push callbacks (fills are seen by polling the order book), live=True."""
    name = "fyers"
    live = True

    def __init__(self):
        self.inner = PaperBroker(capital=1_000_000)
        self.exit_all_calls = 0

    def __getattr__(self, k):
        if k == "listeners":
            raise AttributeError(k)
        return getattr(self.inner, k)

    def square_off_all(self, tag="KILLSWITCH"):
        self.exit_all_calls += 1
        return []

    def profile(self):
        return {"name": "OWNER"}


def live_firm(sf, allow=True):  # noqa: F811
    f = Firm(sf, runner=buy_runner, allow_live=allow)
    f.set_risk_config(f.risk_cfg.model_copy(update={"enforce_market_hours": False}))
    a = f.create_agent("strategy", "bot", {"symbols": ["SBIN"], "timeframe": "5m", "sizing": {"mode": "fixed_qty", "qty": 10}},
                       add_version(sf))
    f.set_agent_enabled(a["id"], True)
    return f, a["id"]


def test_arm_refusals(sf):  # noqa: F811
    f, aid = live_firm(sf, allow=False)
    with pytest.raises(ValueError) as e:
        f.arm_live(PolledBroker(), "yes please")
    assert "MODE=live" in str(e.value) and LIVE_CONFIRM in str(e.value)
    f.allow_live = True
    nobt = f.create_agent("strategy", "nobt", {"symbols": ["TCS"]}, add_version(sf, backtest=False))
    f.set_agent_enabled(nobt["id"], True)                              # fine on paper
    with pytest.raises(ValueError, match="without a saved backtest"):
        f.arm_live(PolledBroker(), LIVE_CONFIRM)
    f.set_agent_enabled(nobt["id"], False)
    with pytest.raises(ValueError, match="not a live broker"):
        f.arm_live(PaperBroker(), LIVE_CONFIRM)
    f.kill(reason="drill")
    with pytest.raises(ValueError, match="kill switch"):
        f.arm_live(PolledBroker(), LIVE_CONFIRM)
    assert f.mode == "paper"
    with sf() as s:
        assert len(s.scalars(select(AuditLog).where(AuditLog.action == "live.arm_refused")).all()) == 4
    with pytest.raises(ValueError, match="not armed"):
        f.disarm_live()


def test_live_trading_with_polled_fills_kill_and_disarm(sf):  # noqa: F811
    f, aid = live_firm(sf)
    b = PolledBroker()
    st = f.arm_live(b, LIVE_CONFIRM, by="owner")
    assert st["mode"] == "live" and st["broker"] == "fyers" and st["live_since"]
    with pytest.raises(ValueError, match="already"):
        f.arm_live(b, LIVE_CONFIRM)
    with pytest.raises(ValueError, match="without a saved backtest"):
        f.set_agent_enabled(f.create_agent("strategy", "x", {"symbols": ["TCS"]}, add_version(sf, backtest=False))["id"], True)
    with pytest.raises(ValueError, match="real-time"):
        f.start("sample", "5m", days=10, step_seconds=0, background=False)          # no replay in live mode
    src = FakeSource()
    f.start("sample", "5m", days=10, step_seconds=0, background=False, feed="live", tick_source=src)
    t0 = bucket_start(now_utc(), Timeframe.M5) - timedelta(minutes=10)
    f.feed.clock = lambda: t0 + timedelta(minutes=2)
    src.cb("SBIN", 500.0, t0 + timedelta(seconds=5), None)
    f.step()
    src.cb("SBIN", 505.0, t0 + timedelta(minutes=5, seconds=1), None)
    f.step()                                                          # bar closed -> BUY -> filled at the broker
    with sf() as s:
        fills = s.scalars(select(FillRow)).all()
        entry = s.scalar(select(OrderRow).where(OrderRow.purpose == "entry"))
        purposes = [o.purpose for o in s.scalars(select(OrderRow).order_by(OrderRow.id))]
    assert entry.broker == "fyers" and entry.status == "FILLED" and entry.tag == aid
    assert len(fills) == 1 and fills[0].qty == 10 and fills[0].price == pytest.approx(505.1, abs=0.05)
    assert fills[0].charges > 0                                       # estimated from the charges table
    assert purposes == ["entry", "stop", "target"]
    assert f.reconcile()["ok"]
    with pytest.raises(ValueError, match="pause"):
        f.disarm_live()
    f.stop()
    with pytest.raises(ValueError, match="not flat"):
        f.disarm_live()
    b.inner.max_fill_qty = None
    out = f.kill(by="owner", reason="end of test")
    assert out["squared_off"] == 1 and b.positions()[0].qty == 0 and b.exit_all_calls == 0
    st = f.disarm_live(by="owner", reason="done")
    assert st["mode"] == "paper" and st["broker"] == "paper"
    with sf() as s:
        acts = [a.action for a in s.scalars(select(AuditLog))]
        assert "live.arm" in acts and "live.disarm" in acts and audit.verify(s)["ok"]


def test_kill_switch_uses_exit_all_when_not_flat(sf):  # noqa: F811
    f, _ = live_firm(sf)
    b = PolledBroker()
    f.arm_live(b, LIVE_CONFIRM)
    b.inner.on_price("SBIN", 500.0)
    from firm.broker.base import OrderRequest
    from firm.core.models import Side
    b.inner.place_order(OrderRequest(symbol="SBIN", side=Side.BUY, qty=5, tag="MANUAL", client_id="m1"))
    b.inner.on_price("SBIN", 500.0)
    b.inner.place_order = lambda req: (_ for _ in ()).throw(RuntimeError("exchange down"))   # flatten orders fail
    out = f.kill(reason="drill")
    assert b.exit_all_calls == 1 and out["positions_left"] == ["SBIN"]


# ---------------------------------------------------------------------------------------------- API with login on
@pytest.fixture
def secured(tmp_path, monkeypatch):
    sec = new_totp_secret()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'firm.db'}")
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("MODE", "live")
    monkeypatch.setenv("AUTH_PASSWORD_HASH", hash_password("correct horse battery", n=2**12))
    monkeypatch.setenv("AUTH_TOTP_SECRET", sec)
    monkeypatch.setenv("FYERS_APP_ID", "APP-100")
    monkeypatch.setenv("FYERS_SECRET_KEY", "SECRET")
    monkeypatch.setenv("FYERS_ACCESS_TOKEN", "")
    from firm import config
    from firm.data import providers as P
    config.settings.cache_clear()
    monkeypatch.setattr(P, "DATA_DIR", tmp_path)
    monkeypatch.setattr(P, "PARQUET", tmp_path / "parquet")
    from firm.api.main import app
    with TestClient(app) as c:
        yield c, sec
    config.settings.cache_clear()


def test_api_requires_login_then_fyers_login_then_arm(secured):
    c, sec = secured
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/firm/status").status_code == 401
    assert c.get("/api/auth/status").json() == {"enabled": True, "logged_in": False}
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect), c.websocket_connect("/api/ws") as ws:   # refused without a session
        ws.receive_json()
    assert c.post("/api/auth/login", json={"password": "nope", "code": "1"}).status_code == 401
    code = totp(sec, int(time.time() // 30))
    r = c.post("/api/auth/login", json={"password": "correct horse battery", "code": code})
    assert r.status_code == 200 and "firm_session" in r.cookies
    assert c.get("/api/firm/status").status_code == 200
    with c.websocket_connect("/api/ws") as ws:
        assert "kind" in ws.receive_json()

    st = c.get("/api/live/status").json()
    assert st["mode"] == "paper" and st["allow_live"] and "FYERS is not logged in today" in st["blockers"]
    assert c.post("/api/live/arm", json={"confirm": LIVE_CONFIRM}).status_code == 400

    url = c.get("/api/fyers/login").json()["url"]
    state = url.split("state=")[1]

    class Http:
        def post(self, url, json):
            assert json["code"] == "AUTHCODE"
            return type("R", (), {"status_code": 200, "json": lambda self: {"s": "ok", "access_token": "TOKEN"}})()
    c.app.state.fyers_http = Http()
    r = c.get("/api/fyers/callback?auth_code=AUTHCODE&state=bad", follow_redirects=False)
    assert r.status_code == 303 and "error" in r.headers["location"]
    r = c.get(f"/api/fyers/callback?auth_code=AUTHCODE&state={state}", follow_redirects=False)
    assert r.headers["location"] == "/live?fyers=ok" and c.get("/api/fyers/status").json()["logged_in"]
    assert c.get(f"/api/fyers/callback?auth_code=AUTHCODE&state={state}", follow_redirects=False).headers["location"].startswith("/live?fyers=error")

    made = []

    def factory(app_id, token):
        made.append((app_id, token))
        return PolledBroker()
    c.app.state.fyers_broker_factory = factory
    assert c.post("/api/fyers/check").json() == {"ok": True, "name": "OWNER"}
    r = c.post("/api/live/arm", json={"confirm": "trade real money"})
    assert r.status_code == 400 and LIVE_CONFIRM in r.json()["detail"]
    r = c.post("/api/live/arm", json={"confirm": LIVE_CONFIRM})
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "live" and made[-1] == ("APP-100", "TOKEN")
    assert c.get("/api/health").json()["mode"] == "live"
    assert c.post("/api/live/disarm", json={"reason": "test"}).json()["mode"] == "paper"
    c.post("/api/auth/logout")
    assert c.get("/api/firm/status").status_code == 401
