"""Application services behind the API: strategy versions, data loading, and the background run queue.
User code never runs in this process: every inspect/backtest/optimize goes through the sandbox."""
from __future__ import annotations

import hashlib
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from firm.backtest.engine import BacktestConfig
from firm.config import settings
from firm.core.charges import load_config
from firm.data import providers as P
from firm.db.models import BacktestRun, BacktestTrade, StrategyRow, StrategyVersion, utcnow
from firm.sandbox import policy
from firm.sandbox.runner import run_job

log = logging.getLogger("firm.service")
STRATEGY_DIR = Path(__file__).resolve().parents[1] / "strategy"
BUILTINS = {
    "EMA crossover": STRATEGY_DIR / "examples" / "ema_crossover.py",
    "RSI mean reversion": STRATEGY_DIR / "examples" / "rsi_mean_reversion.py",
    "Template: close above SMA": STRATEGY_DIR / "template.py",
}
LAB_CODE = '''"""Market Lab's 23 swing rules (lab/swing.py) inside the new engine. Pick the rule in the params, e.g.
{"rule": "Pullback to 20 EMA", "exit": "rr2"}. Use daily bars; add NIFTY to the symbols for market context."""
from firm.strategy.lab_adapter import LabSwingStrategy, STRATEGY_NAMES


class Strategy(LabSwingStrategy):
    name = "Market Lab swing rules"
'''


class Services:
    def __init__(self, session_factory: sessionmaker[Session]):
        self.sf = session_factory
        self.pool = ThreadPoolExecutor(max_workers=settings().max_parallel_runs, thread_name_prefix="run")

    # ------------------------------------------------------------------ strategies
    def inspect(self, code: str) -> dict[str, Any]:
        issues = policy.check(code)
        if issues:
            return {"ok": False, "issues": [{"line": i.line, "message": i.message} for i in issues]}
        r = run_job({"mode": "inspect", "code": code}, timeout=30)
        if not r.get("ok"):
            return {"ok": False, "issues": [{"line": 0, "message": r.get("error", "failed")}], "detail": r.get("detail")}
        return {"ok": True, "meta": r["meta"], "dry_run": r.get("dry_run"), "sandbox": r.get("sandbox")}

    def save_strategy(self, name: str, code: str, kind: str = "upload") -> dict[str, Any]:
        name = name.strip()[:120]
        if not name:
            raise ValueError("strategy name is required")
        res = self.inspect(code)
        if not res["ok"]:
            return res
        sha = hashlib.sha256(code.encode()).hexdigest()
        with self.sf.begin() as s:
            row = s.scalar(select(StrategyRow).where(StrategyRow.name == name))
            if row is None:
                row = StrategyRow(name=name, kind=kind, description=res["meta"].get("description", ""))
                s.add(row)
                s.flush()
            elif row.kind == "builtin" and kind != "builtin":
                raise ValueError(f"'{name}' is a built-in strategy; save your copy under another name")
            same = s.scalar(select(StrategyVersion).where(StrategyVersion.strategy_id == row.id, StrategyVersion.code_sha256 == sha))
            if same:
                return {"ok": True, "strategy_id": row.id, "version_id": same.id, "version": same.version, "unchanged": True}
            n = len(row.versions) + 1
            v = StrategyVersion(strategy_id=row.id, version=n, code_sha256=sha, code_text=code, params=res["meta"]["params"],
                                param_grid=res["meta"]["param_grid"], validated_at=utcnow())
            s.add(v)
            row.description = res["meta"].get("description", "") or row.description
            s.flush()
            return {"ok": True, "strategy_id": row.id, "version_id": v.id, "version": n, "meta": res["meta"]}

    def seed_builtins(self) -> None:
        items = {k: p.read_text() for k, p in BUILTINS.items()} | {"Market Lab swing rules": LAB_CODE}
        for name, code in items.items():
            try:
                r = self.save_strategy(name, code, kind="builtin")
                if not r.get("ok"):
                    log.error("builtin %s failed validation: %s", name, r)
            except Exception:
                log.exception("seeding %s", name)

    def list_strategies(self) -> list[dict[str, Any]]:
        with self.sf() as s:
            out = []
            for row in s.scalars(select(StrategyRow).order_by(StrategyRow.kind, StrategyRow.name)):
                v = row.versions[-1] if row.versions else None
                runs = s.query(BacktestRun).join(StrategyVersion).filter(StrategyVersion.strategy_id == row.id).count()
                out.append({"id": row.id, "name": row.name, "kind": row.kind, "description": row.description,
                            "latest": _ver(v) if v else None, "versions": len(row.versions), "runs": runs})
            return out

    def get_strategy(self, sid: int) -> dict[str, Any]:
        with self.sf() as s:
            row = s.get(StrategyRow, sid)
            if not row:
                raise KeyError("strategy not found")
            return {"id": row.id, "name": row.name, "kind": row.kind, "description": row.description,
                    "versions": [{**_ver(v), "code": v.code_text} for v in row.versions]}

    # ------------------------------------------------------------------ runs
    def submit(self, version_id: int, source: str, cfg: BacktestConfig, kind: str = "single",
               request: dict[str, Any] | None = None, label: str = "") -> int:
        P.get_provider(source)
        with self.sf.begin() as s:
            v = s.get(StrategyVersion, version_id)
            if not v:
                raise KeyError("strategy version not found")
            unknown = set(cfg.params) - set(v.params)
            if unknown:
                raise ValueError(f"unknown parameter(s) for this strategy: {', '.join(sorted(unknown))}")
            ch = load_config(cfg.charges)
            run = BacktestRun(strategy_version_id=v.id, kind=kind, status="queued", data_source=source,
                              config=cfg.model_dump(mode="json"), request=request or {}, label=label[:200],
                              charges_version=ch.version)
            s.add(run)
            s.flush()
            rid = run.id
        self.pool.submit(self._execute, rid)
        return rid

    def _execute(self, rid: int) -> None:
        t0 = time.time()
        try:
            with self.sf.begin() as s:
                run = s.get(BacktestRun, rid)
                run.status = "running"
                code, cfg_d, kind, req, source = run.version.code_text, run.config, run.kind, run.request, run.data_source
            cfg = BacktestConfig.model_validate(cfg_d)
            start, end = cfg.start or P.default_range(cfg.timeframe)[0], cfg.end or P.default_range(cfg.timeframe)[1]
            data, errors = _load(source, cfg.symbols, cfg.timeframe, start, end)
            if not data:
                raise ValueError("no data: " + "; ".join(errors))
            job: dict[str, Any] = {"mode": "backtest" if kind == "single" else kind, "code": code, "config": cfg_d, "data": data}
            if kind in ("grid", "walkforward"):
                job.update(grid=req.get("grid") or {}, objective=req.get("objective", "sharpe"), wf=req.get("walkforward") or {},
                           max_combos=int(req.get("max_combos", 200)))
            st = settings()
            out = run_job(job, timeout=st.sandbox_timeout_s if kind == "single" else st.optimize_timeout_s, mem_mb=st.sandbox_mem_mb)
            if not out.get("ok"):
                raise _RunError(out.get("error") or "failed")
            out.setdefault("warnings", [])
            out["warnings"] = errors + out["warnings"]
            trades = out.pop("trades", []) or []
            with self.sf.begin() as s:
                run = s.get(BacktestRun, rid)
                run.metrics = out.pop("metrics", None)
                if kind == "grid" and out.get("grid"):
                    run.metrics = {**(out["grid"][0].get("metrics") or {}), "best_params": out["grid"][0]["params"]}
                run.result = out
                run.status = "done"
                run.duration_s = round(time.time() - t0, 2)
                s.add_all(BacktestTrade(run_id=rid, **{k: t.get(k) for k in _TRADE_COLS}) for t in trades)
        except Exception as e:                                         # noqa: BLE001 - every failure is recorded on the run
            if not isinstance(e, (_RunError, ValueError)):
                log.exception("run %s", rid)
            with self.sf.begin() as s:
                run = s.get(BacktestRun, rid)
                run.status, run.error, run.duration_s = "failed", str(e)[:4000], round(time.time() - t0, 2)

    def list_runs(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.sf() as s:
            rows = s.scalars(select(BacktestRun).order_by(BacktestRun.id.desc()).limit(limit))
            return [_run_summary(r) for r in rows]

    def get_run(self, rid: int) -> dict[str, Any]:
        with self.sf() as s:
            r = s.get(BacktestRun, rid)
            if not r:
                raise KeyError("run not found")
            return {**_run_summary(r), "result": r.result, "request": r.request, "code": r.version.code_text}

    def trades(self, rid: int) -> list[dict[str, Any]]:
        with self.sf() as s:
            rows = s.scalars(select(BacktestTrade).where(BacktestTrade.run_id == rid).order_by(BacktestTrade.entry_ts))
            return [{k: getattr(t, k) for k in ("id", *_TRADE_COLS)} for t in rows]

    def candles(self, rid: int, symbol: str) -> dict[str, Any]:
        run = self.get_run(rid)
        cfg = BacktestConfig.model_validate(run["config"])
        sym = symbol.upper()
        if sym not in cfg.symbols:
            raise KeyError("symbol not in this run")
        start, end = cfg.start or P.default_range(cfg.timeframe)[0], cfg.end or P.default_range(cfg.timeframe)[1]
        df = P.load(P.get_provider(run["data_source"]) if run["data_source"] != "fyers" else _fyers(), sym, cfg.timeframe, start, end)
        if len(df) > 20000:
            df = df.iloc[-20000:]
        candles = [{"time": int(t.timestamp()), "open": r.open, "high": r.high, "low": r.low, "close": r.close, "volume": r.volume}
                   for t, r in df.iterrows()]
        trades = [t for t in self.trades(rid) if t["symbol"] == sym]
        return {"symbol": sym, "timeframe": cfg.timeframe.value, "candles": candles, "trades": trades}


class _RunError(Exception):
    pass


_TRADE_COLS = ("symbol", "side", "qty", "entry_ts", "entry_px", "exit_ts", "exit_px", "exit_reason", "entry_reason",
               "stop_loss", "target", "bars_held", "gross_pnl", "charges", "net_pnl", "return_pct", "mae_pct", "mfe_pct")


def _fyers() -> P.FyersProvider:
    st = settings()
    return P.FyersProvider(st.fyers_app_id, st.fyers_access_token)


def _load(source: str, symbols: list[str], tf, start: date, end: date):
    if source == "fyers":
        prov, data, errors = _fyers(), {}, []
        for s in symbols:
            try:
                data[s] = P.load(prov, s, tf, start, end)
            except Exception as e:                                    # noqa: BLE001
                errors.append(f"{s}: {e}")
        return data, errors
    return P.load_many(source, symbols, tf, start, end)


def _ver(v: StrategyVersion) -> dict[str, Any]:
    return {"id": v.id, "version": v.version, "sha": v.code_sha256[:12], "params": v.params, "param_grid": v.param_grid,
            "created_at": v.created_at.isoformat() if v.created_at else None}


def _run_summary(r: BacktestRun) -> dict[str, Any]:
    v = r.version
    return {"id": r.id, "kind": r.kind, "label": r.label, "status": r.status, "error": r.error, "data_source": r.data_source,
            "strategy": {"id": v.strategy.id, "name": v.strategy.name, "version": v.version, "version_id": v.id},
            "config": r.config, "metrics": r.metrics, "charges_version": r.charges_version, "duration_s": r.duration_s,
            "created_at": r.created_at.isoformat() if r.created_at else None}
