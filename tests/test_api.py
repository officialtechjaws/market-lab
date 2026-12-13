import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("api")
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", f"sqlite:///{tmp / 'firm.db'}")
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


def wait(client, rid, timeout=90):
    t = time.time()
    while time.time() - t < timeout:
        r = client.get(f"/api/backtests/{rid}").json()
        if r["status"] in ("done", "failed"):
            return r
        time.sleep(0.3)
    raise AssertionError("run did not finish")


def vid(client, name):
    return next(s for s in client.get("/api/strategies").json() if s["name"] == name)["latest"]["id"]


def test_health_and_meta(client):
    assert client.get("/api/health").json()["mode"] == "paper"
    assert "EQ_INTRADAY" in client.get("/api/charges/defaults").json()["segments"]
    assert {s["id"] for s in client.get("/api/data/sources").json()} == {"sample", "csv", "yahoo", "fyers"}
    assert "class Strategy" in client.get("/api/strategies/template").json()["code"]


def test_builtins_seeded(client):
    names = {s["name"] for s in client.get("/api/strategies").json()}
    assert {"EMA crossover", "RSI mean reversion", "Market Lab swing rules", "Template: close above SMA"} <= names


def test_upload_validate_and_versioning(client):
    code = client.get("/api/strategies/template").json()["code"]
    r = client.post("/api/strategies", json={"name": "Mine", "code": code}).json()
    assert r["ok"] and r["version"] == 1
    assert client.post("/api/strategies", json={"name": "Mine", "code": code}).json()["unchanged"]
    r2 = client.post("/api/strategies/upload", data={"name": "Mine"}, files={"file": ("s.py", code.replace("50", "60"))}).json()
    assert r2["version"] == 2
    s = client.get(f"/api/strategies/{r['strategy_id']}").json()
    assert len(s["versions"]) == 2 and s["versions"][1]["params"]["period"] == 60
    bad = client.post("/api/strategies", json={"name": "Bad", "code": "import os\nclass Strategy: pass"})
    assert bad.status_code == 422 and "os" in bad.json()["issues"][0]["message"]
    assert client.post("/api/strategies", json={"name": "EMA crossover", "code": code}).status_code == 400
    assert client.post("/api/strategies/validate", json={"code": code}).json()["ok"]
    assert client.get("/api/strategies/9999").status_code == 404


def test_backtest_flow_and_exports(client):
    v = vid(client, "EMA crossover")
    body = {"strategy_version_id": v, "source": "sample", "label": "t",
            "config": {"symbols": ["AAA", "BBB"], "start": "2022-01-01", "end": "2024-12-31"}}
    rid = client.post("/api/backtests", json=body).json()["id"]
    r = wait(client, rid)
    assert r["status"] == "done", r["error"]
    assert r["metrics"]["num_trades"] > 0 and r["result"]["equity"] and r["result"]["monthly"]
    trades = client.get(f"/api/backtests/{rid}/trades").json()
    assert len(trades) == r["metrics"]["num_trades"]
    csv = client.get(f"/api/backtests/{rid}/trades.csv")
    assert csv.headers["content-type"].startswith("text/csv") and csv.text.startswith("id,symbol")
    c = client.get(f"/api/backtests/{rid}/candles", params={"symbol": "AAA"}).json()
    assert c["candles"] and all(t["symbol"] == "AAA" for t in c["trades"])
    assert client.get(f"/api/backtests/{rid}/candles", params={"symbol": "ZZZ"}).status_code == 404
    cmp = client.get("/api/compare", params={"ids": f"{rid},{rid}"}).json()
    assert len(cmp) == 2 and cmp[0]["equity"]
    assert client.get("/api/compare", params={"ids": "x"}).status_code == 400
    assert any(x["id"] == rid for x in client.get("/api/backtests").json())


def test_run_validation_errors(client):
    v = vid(client, "EMA crossover")
    r = client.post("/api/backtests", json={"strategy_version_id": v, "config": {"symbols": ["A"], "params": {"zzz": 1}}})
    assert r.status_code == 400 and "zzz" in r.json()["detail"]
    r = client.post("/api/backtests", json={"strategy_version_id": 999, "config": {"symbols": ["A"]}})
    assert r.status_code == 404
    r = client.post("/api/backtests", json={"strategy_version_id": v, "config": {"symbols": []}})
    assert r.status_code == 422


def test_failed_run_records_error(client):
    v = vid(client, "EMA crossover")
    rid = client.post("/api/backtests", json={"strategy_version_id": v, "source": "csv", "config": {"symbols": ["NOCSV"]}}).json()["id"]
    r = wait(client, rid)
    assert r["status"] == "failed" and "NOCSV" in r["error"]


def test_csv_upload_and_grid(client):
    rows = "\n".join(f"2023-{m:02d}-{d:02d},{100 + d},{102 + d},{99 + d},{101 + d},1000" for m in range(1, 13) for d in range(1, 28))
    r = client.post("/api/data/csv", data={"symbol": "mine", "timeframe": "1d"}, files={"file": ("x.csv", "date,open,high,low,close,volume\n" + rows)})
    assert r.json()["rows"] > 300
    v = vid(client, "EMA crossover")
    out = client.post("/api/optimize", json={"strategy_version_id": v, "source": "csv", "config": {"symbols": ["MINE"]},
                                             "grid": {"fast": [5, 9], "slow": [21]}, "objective": "net_pnl"}).json()
    assert out["combinations"] == 2
    r = wait(client, out["id"])
    assert r["status"] == "done" and len(r["result"]["grid"]) == 2 and "best_params" in r["metrics"]
    too_many = client.post("/api/optimize", json={"strategy_version_id": v, "config": {"symbols": ["A"]},
                                                  "grid": {"fast": list(range(50)), "slow": list(range(50))}})
    assert too_many.status_code == 400
