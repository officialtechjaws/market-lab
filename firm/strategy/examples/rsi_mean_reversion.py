"""RSI mean reversion: buy a short-term washout (RSI below `entry`) while price is above its long trend average,
exit when RSI recovers above `exit`, or after `max_bars`, or at the ATR stop."""
from firm.strategy.base import Action, BaseStrategy, Signal
from firm.strategy.indicators import atr, rsi, sma


class Strategy(BaseStrategy):
    name = "RSI mean reversion"
    description = "Buy RSI dips inside an uptrend (close > SMA), exit on RSI recovery, time stop or ATR stop."
    params = {"rsi_period": 2, "entry": 10.0, "exit": 70.0, "trend_sma": 200, "atr_stop": 3.0, "max_bars": 10}
    param_grid = {"rsi_period": [2, 3, 5], "entry": [5.0, 10.0, 20.0], "exit": [60.0, 70.0, 80.0]}

    def __init__(self, params=None):
        super().__init__(params)
        self.held = {}                        # symbol -> bars in the trade

    def on_bar(self, bar, ctx):
        p = self.params
        s = bar.symbol
        c = ctx.closes(s)
        if len(c) < max(p["trend_sma"], p["rsi_period"]) + 2:
            return []
        r = rsi(c, p["rsi_period"])[-1]
        pos = ctx.position(s)
        if pos.is_long:
            self.held[s] = self.held.get(s, 0) + 1
            if r > p["exit"]:
                return [Signal(symbol=s, action=Action.EXIT, reason=f"RSI {r:.0f} > {p['exit']}")]
            if self.held[s] >= p["max_bars"]:
                return [Signal(symbol=s, action=Action.EXIT, reason="time stop")]
            return []
        self.held[s] = 0
        trend = sma(c, p["trend_sma"])[-1]
        if r < p["entry"] and bar.close > trend:
            a = atr(ctx.highs(s), ctx.lows(s), c, 14)[-1]
            return [Signal(symbol=s, action=Action.BUY, stop_loss=round(bar.close - p["atr_stop"] * a, 2),
                           reason=f"RSI({p['rsi_period']}) {r:.0f} < {p['entry']} above SMA{p['trend_sma']}")]
        return []
