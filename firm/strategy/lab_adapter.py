"""Run Market Lab's existing swing strategies (lab/swing.py STRATS, 23 daily rules) inside the new engine.

The original code computes signals over a whole array. Here it is recomputed every bar on a trailing window of
closed bars only, so it cannot see the future even if a rule were written carelessly (warm-up of very long
averages is shortened to the window, so numbers can differ slightly from the Swing Lab page).
Use on DAILY bars. Add NIFTY to the symbols for the market-regime / relative-strength rules; without it the
symbol's own trend stands in for the market."""
from __future__ import annotations

import numpy as np
import pandas as pd

from firm.strategy.base import Action, BaseStrategy, Signal
from lab import swing as _swing

STRATEGY_NAMES = list(_swing.STRATS)
WINDOW = 300


def _market_table(c: np.ndarray, dates: np.ndarray) -> pd.DataFrame:
    s = pd.Series(c, index=dates)
    return pd.DataFrame({"c": s, "sma200": s.rolling(200).mean(), "roc63": s.pct_change(63) * 100})


class LabSwingStrategy(BaseStrategy):
    name = "Market Lab swing rule"
    description = "Any of Market Lab's 23 swing rules, with its own stop; exit by R-multiple target, time, or 20 EMA."
    params = {"rule": "20-day breakout", "exit": "rr2", "max_bars": 20, "market_symbol": "NIFTY"}
    param_grid = {"rule": STRATEGY_NAMES[:6], "exit": ["rr2", "rr3", "ema20", "time10"]}

    def __init__(self, params=None):
        super().__init__(params)
        if self.params["rule"] not in _swing.STRATS:
            raise ValueError(f"unknown rule {self.params['rule']!r}; choose one of: {', '.join(STRATEGY_NAMES)}")
        if self.params["exit"] not in ("rr2", "rr3", "ema20", "time5", "time10", "none"):
            raise ValueError("exit must be rr2, rr3, ema20, time5, time10 or none")
        self.fn = _swing.STRATS[self.params["rule"]][0]
        self.held: dict[str, int] = {}

    def _features(self, sym, ctx):
        n = WINDOW
        o, h, l, c, v, t = (ctx.opens(sym, n), ctx.highs(sym, n), ctx.lows(sym, n), ctx.closes(sym, n),
                            ctx.volumes(sym, n), ctx.times(sym, n))
        idx = pd.DatetimeIndex(t)
        d = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": v}, index=idx)
        dates = np.array([x.date() for x in idx])
        mkt = self.params["market_symbol"]
        if mkt in ctx.symbols() and mkt != sym and ctx.bars_seen(mkt) > 0:
            mt = ctx.times(mkt, n)
            nifty = _market_table(ctx.closes(mkt, n), np.array([x.date() for x in pd.DatetimeIndex(mt)]))
        else:
            nifty = _market_table(c, dates)
        with np.errstate(all="ignore"):
            return _swing.features(d, nifty)

    def on_bar(self, bar, ctx):
        s, p = bar.symbol, self.params
        if s == p["market_symbol"] and len(ctx.symbols()) > 1:
            return []                                             # the index is context, not traded
        if ctx.bars_seen(s) < 260:
            return []
        pos = ctx.position(s)
        if pos.is_long:
            self.held[s] = self.held.get(s, 0) + 1
            ex = p["exit"]
            if ex.startswith("time") and self.held[s] >= int(ex[4:]):
                return [Signal(symbol=s, action=Action.EXIT, reason=f"time exit {ex[4:]} bars")]
            if self.held[s] >= p["max_bars"] and ex not in ("ema20", "none"):
                return [Signal(symbol=s, action=Action.EXIT, reason=f"max {p['max_bars']} bars")]
            if ex == "ema20":
                f = self._features(s, ctx)
                if f["c"][-1] < f["ema20"][-1]:
                    return [Signal(symbol=s, action=Action.EXIT, reason="close < 20 EMA")]
            return []
        self.held[s] = 0
        f = self._features(s, ctx)
        with np.errstate(all="ignore"):
            sig, stop = self.fn(f)
        if not bool(np.asarray(sig)[-1]):
            return []
        st = float(np.asarray(stop, float)[-1])
        if not np.isfinite(st) or st >= bar.close:
            return []
        rr = {"rr2": 2.0, "rr3": 3.0}.get(p["exit"])
        tgt = round(bar.close + rr * (bar.close - st), 2) if rr else None
        return [Signal(symbol=s, action=Action.BUY, stop_loss=round(st, 2), target=tgt, reason=p["rule"])]
