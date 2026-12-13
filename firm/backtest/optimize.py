"""Parameter grid search and walk-forward testing.

Walk-forward: the history is split into consecutive windows of `is_months` in-sample + `oos_months` out-of-sample.
For each window the grid is run on the in-sample part, the best parameters (by `objective`, with at least
`min_trades` trades) are then run UNCHANGED on the following out-of-sample part. The out-of-sample pieces are
chained into one equity curve: that curve, not the in-sample optimum, is the honest estimate.
`anchored=True` keeps the in-sample start fixed (expanding window)."""
from __future__ import annotations

import itertools
import math
from datetime import date
from typing import Any

import pandas as pd

from firm.backtest import metrics as M
from firm.backtest.engine import BacktestConfig, run_backtest
from firm.strategy.base import BaseStrategy

OBJECTIVES = ("sharpe", "sortino", "net_pnl", "cagr_pct", "profit_factor", "calmar", "expectancy")
SUMMARY_KEYS = ("net_pnl", "total_return_pct", "cagr_pct", "sharpe", "sortino", "max_drawdown_pct", "num_trades",
                "win_rate_pct", "profit_factor", "expectancy", "calmar")


def combos(grid: dict[str, list[Any]], max_combos: int = 200) -> list[dict[str, Any]]:
    if not grid:
        return [{}]
    keys = list(grid)
    for k in keys:
        if not isinstance(grid[k], list) or not grid[k]:
            raise ValueError(f"grid values for '{k}' must be a non-empty list")
    total = math.prod(len(grid[k]) for k in keys)
    if total > max_combos:
        raise ValueError(f"{total} combinations; the limit is {max_combos}. Use fewer values.")
    return [dict(zip(keys, v, strict=True)) for v in itertools.product(*(grid[k] for k in keys))]


def score(m: dict[str, Any], objective: str, min_trades: int) -> float:
    if objective not in OBJECTIVES:
        raise ValueError(f"objective must be one of {', '.join(OBJECTIVES)}")
    v = m.get(objective)
    if v is None or (m.get("num_trades") or 0) < min_trades:
        return -math.inf
    return float(v)


def _run(cls: type[BaseStrategy], data, cfg: BacktestConfig, params: dict[str, Any]):
    c = cfg.model_copy(update={"params": {**cfg.params, **params}})
    r = run_backtest(cls(c.params), data, c)
    return r, M.compute(r.equity, r.trades, c.capital, r.exposure_bars, r.total_bars, c.risk_free_pct)


def grid_search(cls: type[BaseStrategy], data, cfg: BacktestConfig, grid: dict[str, list[Any]],
                objective: str = "sharpe", max_combos: int = 200, min_trades: int = 1) -> list[dict[str, Any]]:
    rows = []
    for p in combos(grid, max_combos):
        try:
            _, m = _run(cls, data, cfg, p)
            rows.append({"params": p, "metrics": {k: m.get(k) for k in SUMMARY_KEYS}, "score": score(m, objective, min_trades)})
        except ValueError as e:                     # e.g. a parameter combination the strategy rejects
            rows.append({"params": p, "metrics": {}, "score": -math.inf, "error": str(e)})
    rows.sort(key=lambda r: r["score"], reverse=True)
    for r in rows:
        r["score"] = None if math.isinf(r["score"]) else round(r["score"], 4)
    return rows


def windows(start: date, end: date, is_months: int, oos_months: int, anchored: bool) -> list[dict[str, date]]:
    if is_months < 1 or oos_months < 1:
        raise ValueError("is_months and oos_months must be >= 1")
    out, k = [], 0
    s0 = pd.Timestamp(start)
    while True:
        is_start = s0 if anchored else s0 + pd.DateOffset(months=k * oos_months)
        is_end = s0 + pd.DateOffset(months=is_months + k * oos_months) - pd.Timedelta(days=1)
        oos_end = is_end + pd.DateOffset(months=oos_months)
        if is_end.date() >= end:
            break
        out.append({"is_start": is_start.date(), "is_end": is_end.date(), "oos_start": (is_end + pd.Timedelta(days=1)).date(),
                    "oos_end": min(oos_end.date(), end)})
        k += 1
    if not out:
        raise ValueError("date range too short for one in-sample + out-of-sample window")
    return out


def walk_forward(cls: type[BaseStrategy], data, cfg: BacktestConfig, grid: dict[str, list[Any]],
                 objective: str, wf: dict[str, Any]) -> dict[str, Any]:
    first = min(df.index[0] for df in data.values()).date()
    last = max(df.index[-1] for df in data.values()).date()
    start, end = max(cfg.start or first, first), min(cfg.end or last, last)
    min_trades = int(wf.get("min_trades", 3))
    rows, pieces, all_trades = [], [], []
    equity_level = cfg.capital
    for w in windows(start, end, int(wf.get("is_months", 12)), int(wf.get("oos_months", 3)), bool(wf.get("anchored", False))):
        is_cfg = cfg.model_copy(update={"start": w["is_start"], "end": w["is_end"], "trade_start": None})
        best = grid_search(cls, data, is_cfg, grid, objective, int(wf.get("max_combos", 200)), min_trades)
        top = next((b for b in best if b["score"] is not None), None)
        row: dict[str, Any] = {k: v.isoformat() for k, v in w.items()}
        if top is None:
            row.update({"best_params": None, "is_score": None, "oos": None, "note": f"no combination with >= {min_trades} trades"})
            rows.append(row)
            continue
        # out-of-sample: the strategy warms up on the in-sample bars, trades only from oos_start
        oos_cfg = cfg.model_copy(update={"start": w["is_start"], "end": w["oos_end"], "trade_start": w["oos_start"]})
        try:
            r, m = _run(cls, data, oos_cfg, top["params"])
        except ValueError as e:
            row.update({"best_params": top["params"], "is_score": top["score"], "oos": None, "note": str(e)})
            rows.append(row)
            continue
        scaled = r.equity / cfg.capital * equity_level
        equity_level = float(scaled.iloc[-1])
        pieces.append(scaled)
        all_trades.extend(r.trades)
        row.update({"best_params": top["params"], "is_score": top["score"], "oos": {k: m.get(k) for k in SUMMARY_KEYS}})
        rows.append(row)
    if not pieces:
        return {"windows": rows, "equity": [], "metrics": None, "trades": []}
    eq = pd.concat(pieces)
    eq = eq[~eq.index.duplicated(keep="last")]
    m = M.compute(eq, all_trades, cfg.capital, 0, 0, cfg.risk_free_pct)
    m.pop("exposure_pct", None)
    return {"windows": rows, "equity": [[pd.Timestamp(t).isoformat(), round(float(v), 2)] for t, v in eq.items()],
            "drawdown": [[pd.Timestamp(t).isoformat(), round(float(v), 2)] for t, v in M.drawdown(eq).items()],
            "metrics": m, "trades": all_trades}
