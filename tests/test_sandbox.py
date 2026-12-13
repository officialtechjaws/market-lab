from pathlib import Path

import pytest
from conftest import walk

from firm.sandbox import policy
from firm.sandbox.runner import run_job

ROOT = Path(__file__).resolve().parents[1]
EMA_CODE = (ROOT / "firm/strategy/examples/ema_crossover.py").read_text()
HEAD = "from firm.strategy.base import BaseStrategy, Signal, Action\n"
CFG = {"symbols": ["X"], "capital": 100000}


def body(line: str) -> str:
    return HEAD + f"class Strategy(BaseStrategy):\n    def on_bar(self, bar, ctx):\n        {line}\n        return []\n"


@pytest.mark.parametrize("code,needle", [
    ("import os\n" + body("pass"), "import of 'os'"),
    ("from subprocess import run\n" + body("pass"), "subprocess"),
    ("from . import x\n" + body("pass"), "import from"),
    (body("open('/etc/passwd')"), "'open'"),
    (body("eval('1')"), "'eval'"),
    (body("getattr(ctx, 'x')"), "'getattr'"),
    (body("().__class__.__bases__"), "__class__"),
    (body("ctx._e.cash = 1e12"), "private attribute"),
    (body("global X"), "global"),
    ("x = 1\n", "class named Strategy"),
    ("def (:\n", "syntax error"),
])
def test_policy_rejects(code, needle):
    issues = policy.check(code)
    assert issues and needle in " ".join(map(str, issues))


def test_policy_accepts_examples_and_self_private():
    assert policy.check(EMA_CODE) == []
    assert policy.check(body("self._x = 1; super().__init__")) == []
    assert policy.check("x" * (policy.MAX_CODE_BYTES + 1))[0].message.startswith("file is larger")


@pytest.fixture(scope="module")
def data():
    return {"X": walk(200, seed=5)}


def test_backtest_in_sandbox(data):
    r = run_job({"mode": "backtest", "code": EMA_CODE, "config": CFG, "data": data})
    assert r["ok"], r
    assert r["metrics"]["num_trades"] >= 0 and r["equity"] and r["sandbox"]["rlimits"]
    assert r["meta"]["name"] == "EMA crossover" and "fast" in r["meta"]["params"]


def test_inspect(data):
    r = run_job({"mode": "inspect", "code": EMA_CODE})
    assert r["ok"] and r["meta"]["param_grid"]["fast"] == [5, 9, 13]


@pytest.mark.parametrize("line,needle", [
    ("import pandas as pd; pd.read_csv('/etc/hostname')", "'open' is not allowed"),
    ("import numpy as np; np.loadtxt('/etc/hostname')", "'open' is not allowed"),
    ("import pandas as pd; pd.DataFrame({'a':[1]}).to_csv('/tmp/x.csv')", "not allowed"),
    ("raise RuntimeError('boom')", "RuntimeError: boom"),
])
def test_runtime_blocks_and_errors_have_line_numbers(data, line, needle):
    r = run_job({"mode": "backtest", "code": body(line), "config": CFG, "data": data})
    assert not r["ok"] and needle in r["error"]
    assert "line 4" in r["error"]


def test_environment_has_no_secrets(data, monkeypatch):
    monkeypatch.setenv("FYERS_ACCESS_TOKEN", "super-secret")
    code = HEAD + "class Strategy(BaseStrategy):\n    def on_bar(self, bar, ctx):\n        print(len(str(bar)))\n        return []\n"
    r = run_job({"mode": "backtest", "code": code, "config": CFG, "data": data})
    assert r["ok"] and "super-secret" not in str(r)


def test_timeout(data):
    r = run_job({"mode": "backtest", "code": body("while True: pass"), "config": CFG, "data": data}, timeout=3)
    assert not r["ok"] and ("time" in r["error"])


def test_not_a_strategy_subclass(data):
    r = run_job({"mode": "inspect", "code": "class Strategy:\n    params = {}\n"})
    assert not r["ok"] and "subclasses BaseStrategy" in r["error"]


def test_grid_and_walkforward_modes():
    d = {"X": walk(700, seed=2, start="2021-01-01 09:15")}
    r = run_job({"mode": "grid", "code": EMA_CODE, "config": CFG, "data": d, "grid": {"fast": [5, 9]}})
    assert r["ok"] and len(r["grid"]) == 2
    r = run_job({"mode": "walkforward", "code": EMA_CODE, "config": CFG, "data": d, "grid": {"fast": [5, 9]},
                 "wf": {"is_months": 12, "oos_months": 6, "min_trades": 1}})
    assert r["ok"] and r["windows"]


def test_sandbox_service_over_unix_socket(tmp_path, monkeypatch, data):
    import threading

    from firm.sandbox import server
    sock = tmp_path / "s.sock"
    srv = server.Server(str(sock), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("SANDBOX_SOCKET", str(sock))
        r = run_job({"mode": "backtest", "code": EMA_CODE, "config": CFG, "data": data})
        assert r["ok"] and r["equity"]
        monkeypatch.setenv("SANDBOX_SOCKET", str(tmp_path / "missing.sock"))
        assert "not reachable" in run_job({"mode": "inspect", "code": EMA_CODE})["error"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_inspect_dry_run_catches_runtime_errors():
    code = HEAD + "import pandas as pd\nclass Strategy(BaseStrategy):\n    def on_bar(self, bar, ctx):\n        pd.read_csv('https://example.com/x.csv')\n        return []\n"
    r = run_job({"mode": "inspect", "code": code})
    assert not r["ok"] and "not allowed" in r["error"] and "line 5" in r["error"]
    ok = run_job({"mode": "inspect", "code": EMA_CODE})
    assert ok["ok"] and ok["dry_run"]["bars"] == 300
