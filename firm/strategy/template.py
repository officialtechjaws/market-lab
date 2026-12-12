"""TEMPLATE: copy this file, rename it, and fill in on_bar. Upload it on the Backtest page.

Allowed imports: math, statistics, datetime, collections, itertools, functools, dataclasses, typing, enum,
decimal, numpy, pandas, and firm.strategy.* (base, indicators, lab_adapter). No files, network or processes:
uploaded code runs in a sandbox and is rejected if it tries.

What you get in on_bar(bar, ctx):
  bar                        the bar that just CLOSED: bar.symbol, bar.ts, bar.open/high/low/close/volume
  ctx.closes(sym, n=None)    numpy array of closes up to and including `bar` (also opens/highs/lows/volumes/times)
  ctx.position(sym)          .qty (>0 long, <0 short, 0 flat), .avg_price, .stop_loss, .target, .is_flat/.is_long/.is_short
  ctx.cash(), ctx.equity()   account state; ctx.symbols(); ctx.now; ctx.segment
  ctx.log("text")            shows up under "Strategy log" on the results page

Return a list of Signal(symbol, action=BUY|SELL|EXIT, stop_loss=None, target=None, qty=None, reason="").
Signals fill at the NEXT bar's open. Leave qty empty to use the sizing chosen in the UI."""
from firm.strategy.base import Action, BaseStrategy, Signal
from firm.strategy.indicators import sma


class Strategy(BaseStrategy):
    name = "My strategy"
    description = "Close above its 50-bar average -> buy; below -> exit."
    params = {"period": 50, "stop_pct": 3.0}
    param_grid = {"period": [20, 50, 100], "stop_pct": [2.0, 3.0, 5.0]}   # optional, for grid search

    def on_bar(self, bar, ctx):
        c = ctx.closes(bar.symbol)
        if len(c) < self.params["period"]:
            return []
        avg = sma(c, self.params["period"])[-1]
        pos = ctx.position(bar.symbol)
        if pos.is_flat and bar.close > avg:
            stop = bar.close * (1 - self.params["stop_pct"] / 100)
            return [Signal(symbol=bar.symbol, action=Action.BUY, stop_loss=round(stop, 2), reason="close > SMA")]
        if pos.is_long and bar.close < avg:
            return [Signal(symbol=bar.symbol, action=Action.EXIT, reason="close < SMA")]
        return []
