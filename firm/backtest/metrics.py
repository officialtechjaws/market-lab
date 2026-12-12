"""Performance metrics from an equity curve and a trade list.

Return-based ratios use DAILY returns (last equity of each calendar day), annualised with 252 trading days, so
intraday and daily backtests are comparable. Sharpe/Sortino subtract `risk_free_pct` (annual, % ) / 252 per day."""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

TRADING_DAYS = 252


def _r(x: float | None, n: int = 2) -> float | None:
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), n)


def daily_equity(equity: pd.Series) -> pd.Series:
    e = equity.dropna()
    return e.groupby(pd.DatetimeIndex(e.index).date).last()


def drawdown(equity: pd.Series) -> pd.Series:
    return (equity / equity.cummax() - 1) * 100


def max_dd_duration_days(equity: pd.Series) -> int:
    """Longest stretch (calendar days) spent below a previous equity high."""
    d = daily_equity(equity)
    if d.empty:
        return 0
    peak_day, longest, peak = d.index[0], 0, -math.inf
    for day, v in d.items():
        if v >= peak:
            peak, peak_day = v, day
        else:
            longest = max(longest, (day - peak_day).days)
    return longest


def monthly_returns(equity: pd.Series, capital: float) -> list[dict[str, Any]]:
    """[{year, month, ret_pct}] — each month's return from the previous month's closing equity."""
    if equity.empty:
        return []
    e = equity.copy()
    e.index = pd.DatetimeIndex(e.index).tz_localize(None) if pd.DatetimeIndex(e.index).tz is not None else e.index
    m = e.groupby([e.index.year, e.index.month]).last()
    prev, out = capital, []
    for (y, mo), v in m.items():
        out.append({"year": int(y), "month": int(mo), "ret_pct": _r((v / prev - 1) * 100)})
        prev = v
    return out


def compute(equity: pd.Series, trades: list[dict[str, Any]], capital: float, exposure_bars: int = 0,
            total_bars: int = 0, risk_free_pct: float = 0.0) -> dict[str, Any]:
    e = equity.dropna()
    final = float(e.iloc[-1]) if len(e) else capital
    net = final - capital
    span_days = (pd.Timestamp(e.index[-1]) - pd.Timestamp(e.index[0])).days if len(e) > 1 else 0
    years = span_days / 365.25
    cagr = ((final / capital) ** (1 / years) - 1) * 100 if years >= 1 / 52 and final > 0 else None

    d = daily_equity(e)
    r = pd.concat([pd.Series([capital]), pd.Series(d.values)]).pct_change().dropna().to_numpy()
    rf = risk_free_pct / 100 / TRADING_DAYS
    ex = r - rf
    sharpe = sortino = vol = None
    if len(r) > 1 and np.std(r, ddof=1) > 0:
        sharpe = ex.mean() / np.std(r, ddof=1) * math.sqrt(TRADING_DAYS)
        vol = np.std(r, ddof=1) * math.sqrt(TRADING_DAYS) * 100
        downside = np.sqrt(np.mean(np.minimum(ex, 0) ** 2))
        sortino = ex.mean() / downside * math.sqrt(TRADING_DAYS) if downside > 0 else None

    dd = drawdown(e)
    max_dd = float(dd.min()) if len(dd) else 0.0
    pnl = np.array([t["net_pnl"] for t in trades], float)
    wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
    gross_win, gross_loss = wins.sum(), -losses.sum()
    calmar = cagr / abs(max_dd) if cagr is not None and max_dd < 0 else None
    return {
        "initial_capital": _r(capital), "final_equity": _r(final), "net_pnl": _r(net),
        "total_return_pct": _r(net / capital * 100), "cagr_pct": _r(cagr), "volatility_pct": _r(vol),
        "sharpe": _r(sharpe), "sortino": _r(sortino), "calmar": _r(calmar),
        "max_drawdown_pct": _r(max_dd), "max_drawdown_days": max_dd_duration_days(e),
        "num_trades": len(pnl), "win_rate_pct": _r(len(wins) / len(pnl) * 100) if len(pnl) else None,
        "profit_factor": _r(gross_win / gross_loss) if gross_loss > 0 else None,   # None when there are no losing trades
        "avg_win": _r(wins.mean()) if len(wins) else None, "avg_loss": _r(losses.mean()) if len(losses) else None,
        "payoff_ratio": _r(wins.mean() / -losses.mean()) if len(wins) and len(losses) and losses.mean() < 0 else None,
        "expectancy": _r(pnl.mean()) if len(pnl) else None,
        "largest_win": _r(pnl.max()) if len(pnl) else None, "largest_loss": _r(pnl.min()) if len(pnl) else None,
        "total_charges": _r(sum(t["charges"] for t in trades)),
        "avg_bars_held": _r(np.mean([t["bars_held"] for t in trades]), 1) if trades else None,
        "exposure_pct": _r(exposure_bars / total_bars * 100) if total_bars else None,
        "long_trades": sum(t["side"] == "LONG" for t in trades), "short_trades": sum(t["side"] == "SHORT" for t in trades),
        "years": _r(years, 2),
    }
