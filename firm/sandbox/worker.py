"""Sandbox worker: runs ONE job (validate / backtest / grid / walk-forward) on uploaded strategy code.

Started by sandbox/runner.py as `python -I worker.py` with an empty environment (no secrets), job on stdin
(pickle, written by the trusted parent), result on stdout (JSON, so the parent never unpickles anything that came
from user code). Order matters:
  1. import everything the engine needs and warm it up (lazy imports / timezone files happen now)
  2. read the job
  3. harden: new network namespace if the OS allows it, resource limits, a runtime audit hook that blocks file,
     process, network and non-allowed imports, and a guarded __import__
  4. compile and run the user's code"""
from __future__ import annotations

import io
import json
import os
import pickle
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import builtins  # noqa: E402
import contextlib  # noqa: E402

import numpy as np  # noqa: E402,F401
import pandas as pd  # noqa: E402

from firm.backtest import metrics as M  # noqa: E402
from firm.backtest import optimize as O  # noqa: E402
from firm.backtest.engine import BacktestConfig, run_backtest  # noqa: E402
from firm.sandbox import policy  # noqa: E402
from firm.strategy import base, indicators, lab_adapter  # noqa: E402,F401
from firm.strategy.base import BaseStrategy  # noqa: E402
from firm.strategy.examples.ema_crossover import Strategy as _Warm  # noqa: E402

for _m in ("math", "statistics", "datetime", "collections", "itertools", "functools", "dataclasses", "typing",
           "enum", "decimal", "fractions", "json"):
    __import__(_m)

OUT = sys.stdout.buffer
BLOCKED_PREFIXES = ("os.", "subprocess.", "socket.", "ctypes.", "shutil.", "urllib.", "http.", "ftplib.", "smtplib.",
                    "telnetlib.", "webbrowser.", "winreg.", "msvcrt.", "_winapi.", "pty.", "fcntl.", "resource.",
                    "sys.addaudithook", "marshal.", "pickle.", "sqlite3.", "glob.", "tempfile.", "mmap.", "syslog.")
BLOCKED_EXACT = {"open", "io.open", "builtins.input", "sys.unraisablehook", "sys.settrace", "sys.setprofile",
                 "gc.get_referrers", "gc.get_objects", "gc.get_referents"}
STATE = {"hardened": False, "user_compiled": False}


def _dry_data() -> dict:
    rng = np.random.default_rng(7)
    idx = pd.date_range("2023-01-02 09:15", periods=300, freq="B", tz="Asia/Kolkata")
    c = 1000 * np.exp(np.cumsum(rng.normal(0.0003, 0.015, 300)))
    o = np.concatenate([[1000.0], c[:-1]])
    df = pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.005, "low": np.minimum(o, c) * 0.995, "close": c, "volume": 1e5}, index=idx)
    return {"DRYRUN": df}


def _warm() -> None:
    idx = pd.date_range("2024-01-01 09:15", periods=80, freq="D", tz="Asia/Kolkata")
    c = 100 + np.cumsum(np.sin(np.arange(80) / 5))
    df = pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1.0}, index=idx)
    r = run_backtest(_Warm({"fast": 3, "slow": 8}), {"W": df}, BacktestConfig(symbols=["W"]))
    M.compute(r.equity, r.trades, 1e6, r.exposure_bars, r.total_bars)
    M.monthly_returns(r.equity, 1e6)
    json.dumps({"x": pd.Timestamp.now(tz="Asia/Kolkata").isoformat()})


def _audit(event: str, args: tuple) -> None:
    if not STATE["hardened"]:
        return
    if event in BLOCKED_EXACT or event.startswith(BLOCKED_PREFIXES):
        raise PermissionError(f"sandbox: '{event}' is not allowed in strategies")
    if event == "import":
        name = args[0]
        if not (policy.import_allowed(name) or name in sys.modules):
            raise PermissionError(f"sandbox: import of '{name}' is not allowed")
    if event in ("compile", "exec") and STATE["user_compiled"]:
        raise PermissionError("sandbox: dynamic code execution is not allowed")


_real_import = builtins.__import__


def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level or not policy.import_allowed(name):
        raise ImportError(f"sandbox: import of '{name}' is not allowed")
    return _real_import(name, globals, locals, fromlist, level)


def _harden(cpu_seconds: int, mem_mb: int) -> dict:
    info = {"network_namespace": False, "rlimits": False}
    try:                                                   # Linux: a fresh network namespace = no network at all
        os.unshare(os.CLONE_NEWNET)                        # type: ignore[attr-defined]
        info["network_namespace"] = True
    except (AttributeError, OSError):
        pass
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
        resource.setrlimit(resource.RLIMIT_AS, (mem_mb * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))   # cannot write files (pipes are unaffected)
        resource.setrlimit(resource.RLIMIT_NOFILE, (16, 16))
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))
        info["rlimits"] = True
    except (ImportError, ValueError, OSError):
        pass
    sys.addaudithook(_audit)
    STATE["hardened"] = True
    return info


def _load_strategy(code: str) -> type[BaseStrategy]:
    issues = policy.check(code)
    if issues:
        raise _UserError("\n".join(map(str, issues)))
    safe_builtins = {k: v for k, v in vars(builtins).items() if k not in policy.BANNED_NAMES}
    safe_builtins["__import__"] = _guarded_import
    safe_builtins["__build_class__"] = builtins.__build_class__
    g: dict = {"__builtins__": safe_builtins, "__name__": "user_strategy"}
    code_obj = compile(code, "<strategy>", "exec")
    exec(code_obj, g)                                       # noqa: S102 - this IS the sandbox
    STATE["user_compiled"] = True
    cls = g.get("Strategy")
    if not (isinstance(cls, type) and issubclass(cls, BaseStrategy)):
        raise _UserError("Strategy must be a class that subclasses BaseStrategy")
    if not isinstance(cls.params, dict):
        raise _UserError("Strategy.params must be a dict")
    return cls


class _UserError(Exception):
    pass


def _user_tb(exc: BaseException) -> str:
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == "<strategy>"]
    where = "".join(f"  line {f.lineno}, in {f.name}\n" for f in frames[-5:])
    return f"{type(exc).__name__}: {exc}\n{where}".strip()


def _series(s: pd.Series) -> list[list]:
    return [[pd.Timestamp(t).isoformat(), round(float(v), 2)] for t, v in s.items()]


def _summarize(res, cfg: BacktestConfig) -> dict:
    eq = res.equity
    m = M.compute(eq, res.trades, cfg.capital, res.exposure_bars, res.total_bars, cfg.risk_free_pct)
    return {"metrics": m, "equity": _series(eq), "drawdown": _series(M.drawdown(eq)),
            "benchmark": _series(res.benchmark) if res.benchmark is not None else [],
            "monthly": M.monthly_returns(eq, cfg.capital), "trades": res.trades, "warnings": res.warnings,
            "logs": res.logs, "counters": res.counters}


def run(job: dict) -> dict:
    mode = job["mode"]
    cls = _load_strategy(job["code"])
    meta = {"name": getattr(cls, "name", "") or "Strategy", "description": getattr(cls, "description", ""),
            "params": dict(cls.params), "param_grid": dict(getattr(cls, "param_grid", {}) or {})}
    if mode == "inspect":                                  # instantiate + a dry run on 300 synthetic bars
        dry = _dry_data()
        res = run_backtest(cls(None), dry, BacktestConfig(symbols=list(dry), capital=1_000_000))
        return {"ok": True, "meta": meta, "dry_run": {"bars": res.total_bars, "trades": len(res.trades), **res.counters}}
    cfg = BacktestConfig.model_validate(job["config"])
    data = job["data"]
    if mode == "backtest":
        res = run_backtest(cls(cfg.params), data, cfg)
        return {"ok": True, "meta": meta, **_summarize(res, cfg)}
    if mode == "grid":
        rows = O.grid_search(cls, data, cfg, job["grid"], job.get("objective", "sharpe"), job.get("max_combos", 200))
        return {"ok": True, "meta": meta, "grid": rows}
    if mode == "signals":                                  # live agents: what does the strategy say on the LAST bar?
        inst = cls(cfg.params)
        last = max(df.index[-1] for df in data.values() if len(df))
        seen: list = []
        orig = inst.on_bar

        def spy(bar, ctx):
            out = orig(bar, ctx) or []
            if bar.ts == last:
                seen.extend(s.model_dump(mode="json") for s in out)
            return out
        inst.on_bar = spy                                   # type: ignore[method-assign]
        res = run_backtest(inst, data, cfg)
        return {"ok": True, "meta": meta, "signals": seen, "last_ts": str(last), "logs": res.logs[-50:]}
    if mode == "walkforward":
        wf = O.walk_forward(cls, data, cfg, job["grid"], job.get("objective", "sharpe"), job["wf"])
        return {"ok": True, "meta": meta, **wf}
    raise _UserError(f"unknown mode {mode}")


def main() -> None:
    _warm()
    job = pickle.loads(sys.stdin.buffer.read())
    sec = _harden(int(job.get("cpu_seconds", 120)), int(job.get("mem_mb", 2048)))
    user_out = io.StringIO()
    try:
        with contextlib.redirect_stdout(user_out):
            out = run(job)
    except _UserError as e:
        out = {"ok": False, "error": str(e)}
    except Exception as e:                                 # noqa: BLE001 - report anything the strategy raised
        out = {"ok": False, "error": _user_tb(e)}
    out["sandbox"] = sec
    out["stdout"] = user_out.getvalue()[-10_000:]
    OUT.write(json.dumps(out, default=str).encode())       # NaN/inf are cleaned up by the parent
    OUT.flush()


if __name__ == "__main__":
    main()
