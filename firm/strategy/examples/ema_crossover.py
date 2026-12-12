"""EMA crossover: go long when the fast EMA crosses above the slow EMA, exit when it crosses back below.
Optional shorts on the opposite cross (ignored automatically in delivery/CNC). Stop = N x ATR from the close."""
from firm.strategy.base import Action, BaseStrategy, Signal
from firm.strategy.indicators import atr, crossed_above, crossed_below, ema


class Strategy(BaseStrategy):
    name = "EMA crossover"
    description = "Fast/slow EMA cross with an ATR stop and an optional reward:risk target."
    params = {"fast": 9, "slow": 21, "atr_period": 14, "atr_stop": 2.0, "rr_target": 0.0, "allow_short": False}
    param_grid = {"fast": [5, 9, 13], "slow": [21, 34, 50], "atr_stop": [1.5, 2.0, 3.0]}

    def on_bar(self, bar, ctx):
        p = self.params
        c = ctx.closes(bar.symbol)
        if len(c) < p["slow"] + 2:
            return []
        fast, slow = ema(c, p["fast"]), ema(c, p["slow"])
        a = atr(ctx.highs(bar.symbol), ctx.lows(bar.symbol), c, p["atr_period"])[-1]
        pos = ctx.position(bar.symbol)

        if crossed_above(fast, slow):
            if pos.is_short:
                return [Signal(symbol=bar.symbol, action=Action.EXIT, reason="EMA cross up: cover")]
            if pos.is_flat:
                stop = bar.close - p["atr_stop"] * a
                tgt = bar.close + p["rr_target"] * (bar.close - stop) if p["rr_target"] > 0 else None
                return [Signal(symbol=bar.symbol, action=Action.BUY, stop_loss=round(stop, 2),
                               target=round(tgt, 2) if tgt else None, reason=f"EMA{p['fast']} > EMA{p['slow']}")]
        if crossed_below(fast, slow):
            if pos.is_long:
                return [Signal(symbol=bar.symbol, action=Action.EXIT, reason="EMA cross down: exit")]
            if pos.is_flat and p["allow_short"]:
                stop = bar.close + p["atr_stop"] * a
                return [Signal(symbol=bar.symbol, action=Action.SELL, stop_loss=round(stop, 2),
                               reason=f"EMA{p['fast']} < EMA{p['slow']}")]
        return []
