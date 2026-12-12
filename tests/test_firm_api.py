"""Phase 3 routes through the real app (SQLite, paper broker, sample data, real sandbox)."""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("firmapi")
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", f"sqlite:///{tmp / 'firm.db'}")
    mp.setenv("REDIS_URL", "")
    mp.setenv("TELEGRAM_BOT_TOKEN", "")
    from firm import config
    from firm.data import providers as P
    config.settings.cache_clear()
    mp.setattr(P, "DATA_DIR", tmp)
    mp.setattr(P, "PARQUET", tmp / "parquet")
    from firm.api.main import app
    with TestClient(app) as c:
        yield c
    mp.undo()
    config.settings.cache_clear()


def test_firm_flow(client):
    st = client.get("/api/firm/status").json()
    assert st["mode"] == "paper" and not st["running"] and not st["halted"]
    vid = next(s for s in client.get("/api/strategies").json() if s["name"] == "EMA crossover")["latest"]["id"]
    r = client.post("/api/agents", json={"kind": "strategy", "name": "EMA bot", "strategy_version_id": vid,
                                         "symbols": ["sbin", "TCS"], "params": {"fast": 3, "slow": 8}})
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    assert r.json()["config"]["symbols"] == ["SBIN", "TCS"]
    assert client.post("/api/firm/start", json={}).status_code == 400            # no agent enabled
    assert client.post(f"/api/agents/{aid}/enable").json()["enabled"]

    cfg = client.get("/api/risk/config").json()
    assert cfg["daily_loss_limit_pct"] == 10 and cfg["profit_target_pct"] == 30
    cfg["approve_all"] = True
    cfg["enforce_market_hours"] = False
    assert client.put("/api/risk/config", json=cfg).json()["approve_all"]

    firm = client.app.state.firm
    firm.start("sample", "5m", days=10, step_seconds=0, background=False)
    for _ in range(15):
        firm.step()
        if client.get("/api/approvals", params={"status": "pending"}).json():
            break
    pending = client.get("/api/approvals", params={"status": "pending"}).json()
    assert pending, "expected an approval request"
    ap = pending[0]
    assert ap["proposal"]["agent_id"] == aid
    out = client.post(f"/api/approvals/{ap['id']}/approve", json={"note": "looks fine"}).json()
    assert out["status"] == "APPROVED"
    assert client.post(f"/api/approvals/{ap['id']}/reject", json={}).status_code == 400

    orders = client.get("/api/orders").json()
    assert orders and orders[-1]["tag"] == aid
    assert client.get("/api/fills").json()
    assert any(p["qty"] for p in client.get("/api/positions").json())
    props = client.get("/api/proposals").json()
    detail = client.get(f"/api/proposals/{props[-1]['id']}").json()
    assert detail["decision"]["verdict"] in ("NEEDS_HUMAN", "AUTO_APPROVE", "REJECT")
    agents = client.get("/api/agents").json()
    assert agents[0]["stats"]["orders"] >= 1 and agents[0]["stats"]["fills"] >= 1
    assert client.get("/api/activity").json()
    assert client.get("/api/events", params={"after": 0}).json()
    assert client.post("/api/firm/reconcile").json()["ok"]

    assert client.post("/api/killswitch", json={"confirm": "nope"}).status_code == 400
    ks = client.post("/api/killswitch", json={"confirm": "KILL", "reason": "test"}).json()
    assert ks["positions_left"] == []
    st = client.get("/api/firm/status").json()
    assert st["halted"] and not st["running"]
    assert client.post(f"/api/agents/{aid}/enable").status_code == 400
    assert client.post("/api/killswitch/reset", json={"confirm": "RESET"}).json()["halted"] is False
    assert [e["action"] for e in client.get("/api/killswitch/events").json()] == ["RESET", "ACTIVATE"]
    assert client.get("/api/audit/verify").json()["ok"]
    assert client.get("/api/audit", params={"action": "killswitch"}).json()
    assert client.post("/api/firm/stop").json()["running"] is False
    assert client.get("/api/proposals/99999").status_code == 404


def test_websocket_streams_events(client):
    client.app.state.firm.bus.publish("hello", {"message": "hi"}, agent_id="TEST")
    with client.websocket_connect("/api/ws") as ws:
        first = ws.receive_json()
        assert "kind" in first and "id" in first


def test_phase4_routes(client):
    assert client.get("/api/telegram").json()["enabled"] is False
    assert client.post("/api/telegram/test").status_code == 400
    assert client.get("/api/firm/status").json()["housekeeper"] is True
    assert client.get("/api/health").json()["version"] == "0.5.0"
