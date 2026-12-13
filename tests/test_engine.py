from datetime import date, time

import numpy as np
import pandas as pd
import pytest
from conftest import bars, walk
from hypothesis import given, settings
from hypothesis import strategies as st

from firm.backtest.engine import BacktestConfig, run_backtest
from firm.core.models import Action, Segment, Signal, Sizing
from firm.strategy.base import BaseStrategy
from firm.strategy.examples.ema_crossover import Strategy as EMA
from firm.strategy.examples.rsi_mean_reversion import Strategy as RSI

FREE = {"gst_pct": 0, "sebi_fee": 0, "segments": {s.value: {"brokerage_pct": 0, "brokerage_max_rs": 0, "stt": {"buy": 0, "sell": 0},
        "exchange_txn": 0, "stamp": {"buy": 0, "sell": 0}, "dp_charge_rs": 0} for s in Segment}}


class Script(BaseStrategy):
    """Emits pre-planned signals at given bar numbers (per symbol)."""
    params = {"plan": {}}

    def __init__(self, params=None):
        super().__init__(params)
        self.n = {}

    def on_bar(self, bar, ctx):
        i = self.n.get(bar.symbol, 0)
        self.n[bar.symbol] = i + 1
        return [Signal(symbol=bar.symbol, **kw) for kw in self.params["plan"].get(i, [])]


def cfg(**kw):
    base = {"symbols": ["X"], "capital": 100_000, "slippage_pct": 0, "charges": FREE, "sizing": Sizing(mode="fixed_qty", qty=10)}
    base.update(kw)
    return BacktestConfig(**base)


def run(plan, df, **kw):
    return run_backtest(Script({"plan": plan}), {kw.pop("sym", "X"): df}, cfg(**kw))


# ------------------------------------------------------------------ fills and look-ahead
def test_signal_fills_at_next_bar_open():
    df = bars([(100, 101, 99, 100), (105, 106, 104, 105), (110, 111, 109, 110)])
    r = run({0: [{"action": Action.BUY}], 1: [{"action": Action.EXIT}]}, df)
    t = r.trades[0]
    assert t["entry_ts"] == df.index[1].isoformat() and t["entry_px"] == 105
    assert t["exit_ts"] == df.index[2].isoformat() and t["exit_px"] == 110
    assert t["gross_pnl"] == 50 and t["exit_reason"] == "signal"


def test_slippage_is_adverse_on_both_sides():
    df = bars([100, 100, 100])
    r = run({0: [{"action": Action.BUY}], 1: [{"action": Action.EXIT}]}, df, slippage_pct=1.0)
    t = r.trades[0]
    assert t["entry_px"] == pytest.approx(101) and t["exit_px"] == pytest.approx(99)


class Probe(BaseStrategy):
    seen: list = []

    def on_bar(self, bar, ctx):
        c = ctx.closes(bar.symbol)
        assert c[-1] == bar.close and len(c) == ctx.bars_seen(bar.symbol)
        assert pd.Timestamp(ctx.times(bar.symbol)[-1]) == pd.Timestamp(bar.ts)
        assert len(ctx.closes(bar.symbol, 3)) == min(3, len(c))
        with pytest.raises(ValueError):
            c[0] = 0                                              # history is read-only
        Probe.seen.append(len(c))
        return []


def test_strategy_only_sees_closed_bars():
    Probe.seen = []
    run_backtest(Probe(), {"X": walk(50)}, cfg())
    assert Probe.seen == list(range(1, 51))


@settings(max_examples=25, deadline=None)
@given(cut=st.integers(min_value=60, max_value=240), seed=st.integers(0, 10_000))
def test_future_data_cannot_change_past_decisions(cut, seed):
    """Changing every bar after `cut` must not change any trade that closed before `cut`."""
    df = walk(260, seed=seed % 7)
    noisy = df.copy()
    rng = np.random.default_rng(seed)
    noisy.iloc[cut:, :4] = noisy.iloc[cut:, :4].to_numpy() * rng.uniform(0.5, 1.5, size=(260 - cut, 1))
    noisy["high"] = noisy[["open", "high", "low", "close"]].max(axis=1)
    noisy["low"] = noisy[["open", "high", "low", "close"]].min(axis=1)
    c = cfg(sizing=Sizing(mode="pct_equity", pct=50))
    a = run_backtest(EMA({"fast": 5, "slow": 13}), {"X": df}, c)
    b = run_backtest(EMA({"fast": 5, "slow": 13}), {"X": noisy}, c)
    before = df.index[cut]
    done_a = [t for t in a.trades if pd.Timestamp(t["exit_ts"]) < before]
    done_b = [t for t in b.trades if pd.Timestamp(t["exit_ts"]) < before]
    assert done_a == done_b
    pd.testing.assert_series_equal(a.equity[a.equity.index < before], b.equity[b.equity.index < before])


# ------------------------------------------------------------------ stops and targets
def test_gap_through_stop_fills_at_open():
    df = bars([(100, 100, 100, 100), (100, 101, 99, 100), (90, 92, 88, 91)])
    r = run({0: [{"action": Action.BUY, "stop_loss": 95}]}, df)
    t = r.trades[0]
    assert t["exit_reason"] == "stop_gap" and t["exit_px"] == 90


def test_intrabar_stop_fills_at_stop():
    df = bars([(100, 100, 100, 100), (100, 101, 99, 100), (99, 100, 94, 98)])
    r = run({0: [{"action": Action.BUY, "stop_loss": 95}]}, df)
    assert r.trades[0]["exit_reason"] == "stop" and r.trades[0]["exit_px"] == 95


def test_stop_and_target_same_bar_stop_first_by_default():
    df = bars([(100, 100, 100, 100), (100, 100, 100, 100), (100, 112, 90, 100)])
    plan = {0: [{"action": Action.BUY, "stop_loss": 95, "target": 110}]}
    assert run(plan, df).trades[0]["exit_reason"] == "stop"
    r = run(plan, df, stop_first=False)
    assert r.trades[0]["exit_reason"] == "target" and r.trades[0]["exit_px"] == 110


def test_target_gap_fills_at_better_open():
    df = bars([(100, 100, 100, 100), (100, 100, 100, 100), (115, 116, 114, 115)])
    r = run({0: [{"action": Action.BUY, "stop_loss": 95, "target": 110}]}, df)
    assert r.trades[0]["exit_reason"] == "target_gap" and r.trades[0]["exit_px"] == 115


def test_short_stop_and_pnl():
    df = bars([(100, 100, 100, 100), (100, 100, 100, 100), (100, 106, 99, 104)])
    r = run({0: [{"action": Action.SELL, "stop_loss": 105}]}, df, segment=Segment.FUT)
    t = r.trades[0]
    assert t["side"] == "SHORT" and t["exit_px"] == 105 and t["gross_pnl"] == -50


def test_stop_can_trigger_on_entry_bar():
    df = bars([(100, 100, 100, 100), (100, 101, 94, 96)])
    r = run({0: [{"action": Action.BUY, "stop_loss": 95}]}, df)
    assert r.trades[0]["exit_reason"] == "stop" and r.trades[0]["bars_held"] == 1


# ------------------------------------------------------------------ segments and rules
def test_delivery_cannot_short():
    df = bars([100, 100, 100])
    r = run({0: [{"action": Action.SELL}]}, df)
    assert r.trades == [] and r.counters["ignored_signals"] == 1
    assert any("does not allow shorts" in w for w in r.warnings)
    with pytest.raises(ValueError):
        cfg(segment=Segment.EQ_DELIVERY, allow_short=True)


def test_intraday_squareoff_and_no_entries_after_cutoff():
    df = bars([100.0] * 80, start="2024-01-01 09:15", freq="5min")      # 09:15 .. 15:50, one day
    df = df[df.index.time < time(15, 30)]
    n = len(df)
    plan = {0: [{"action": Action.BUY}], n - 2: [{"action": Action.BUY}]}
    r = run(plan, df, segment=Segment.EQ_INTRADAY, timeframe="5m")
    assert len(r.trades) == 1
    t = r.trades[0]
    assert t["exit_reason"] == "squareoff" and pd.Timestamp(t["exit_ts"]).time() == time(15, 10)


def test_intraday_on_daily_bars_exits_same_day():
    df = bars([(100, 105, 99, 104), (104, 108, 103, 107), (107, 109, 100, 101)])
    r = run({0: [{"action": Action.BUY}]}, df, segment=Segment.EQ_INTRADAY)
    t = r.trades[0]
    assert t["entry_px"] == 104 and t["exit_px"] == 107 and t["exit_reason"] == "squareoff"


def test_no_pyramiding_and_opposite_signal_closes():
    df = bars([100, 101, 102, 103, 104])
    r = run({0: [{"action": Action.BUY}], 1: [{"action": Action.BUY}], 2: [{"action": Action.SELL}]}, df, segment=Segment.FUT)
    assert len(r.trades) == 1 and r.trades[0]["exit_px"] == 103
    assert r.counters["ignored_signals"] == 1


def test_open_positions_closed_at_end():
    r = run({0: [{"action": Action.BUY}]}, bars([100, 101, 102]))
    assert r.trades[0]["exit_reason"] == "end_of_data" and r.trades[0]["exit_px"] == 102


def test_max_positions():
    df = bars([100, 100, 100])
    c = cfg(symbols=["A", "B"], max_positions=1)
    r = run_backtest(Script({"plan": {0: [{"action": Action.BUY}]}}), {"A": df, "B": df}, c)
    assert len(r.trades) == 1


def test_signal_for_unknown_symbol_is_an_error():
    with pytest.raises(ValueError, match="not in this backtest"):
        run_backtest(type("S", (BaseStrategy,), {"on_bar": lambda self, b, c: [Signal(symbol="ZZZ", action=Action.BUY)]})(),
                     {"X": bars([1, 2])}, cfg())


def test_on_bar_must_return_signals():
    bad = type("S", (BaseStrategy,), {"on_bar": lambda self, b, c: ["buy"]})()
    with pytest.raises(TypeError):
        run_backtest(bad, {"X": bars([1, 2])}, cfg())
    worse = type("S", (BaseStrategy,), {"on_bar": lambda self, b, c: "buy"})()
    with pytest.raises(TypeError):
        run_backtest(worse, {"X": bars([1, 2])}, cfg())


# ------------------------------------------------------------------ sizing and money
@pytest.mark.parametrize("sizing,expected", [
    (Sizing(mode="fixed_qty", qty=7), 7),
    (Sizing(mode="lots", qty=2, lot_size=25), 50),
    (Sizing(mode="pct_equity", pct=10), 100),                 # 10% of 1,00,000 at 100
    (Sizing(mode="fixed_risk", risk_pct=1), 200),             # risk 1,000 / (100 - 95)
])
def test_sizing_modes(sizing, expected):
    r = run({0: [{"action": Action.BUY, "stop_loss": 95}]}, bars([100, 100, 100]), sizing=sizing)
    assert r.trades[0]["qty"] == expected


def test_fixed_risk_without_stop_is_ignored_with_warning():
    r = run({0: [{"action": Action.BUY}]}, bars([100, 100, 100]), sizing=Sizing(mode="fixed_risk"))
    assert r.trades == [] and any("fixed_risk" in w for w in r.warnings)


def test_signal_qty_overrides_sizing():
    r = run({0: [{"action": Action.BUY, "qty": 3}]}, bars([100, 100, 100]))
    assert r.trades[0]["qty"] == 3


def test_cannot_buy_more_than_cash():
    r = run({0: [{"action": Action.BUY}]}, bars([100, 100, 100]), sizing=Sizing(mode="fixed_qty", qty=5000))
    assert 0 < r.trades[0]["qty"] < 1000


def test_charges_reduce_pnl_and_equity():
    df = bars([100, 100, 110, 110])
    r = run_backtest(Script({"plan": {0: [{"action": Action.BUY}], 2: [{"action": Action.EXIT}]}}), {"X": df},
                     cfg(charges=None, segment=Segment.EQ_DELIVERY, sizing=Sizing(mode="fixed_qty", qty=100)))
    t = r.trades[0]
    assert t["charges"] > 0 and t["net_pnl"] == pytest.approx(t["gross_pnl"] - t["charges"], abs=0.01)
    assert r.equity.iloc[-1] == pytest.approx(100_000 + t["net_pnl"], abs=0.05)


def test_no_trades_keeps_capital():
    r = run({}, walk(30))
    assert (r.equity == 100_000).all()


def test_trade_start_is_warmup_only():
    df = walk(100)
    r = run({5: [{"action": Action.BUY}], 60: [{"action": Action.BUY}]}, df, trade_start=df.index[50].date())
    assert len(r.trades) == 1 and pd.Timestamp(r.trades[0]["entry_ts"]) > df.index[50]
    assert r.equity.index[0] >= df.index[50]


def test_date_range_and_config_validation():
    df = walk(100)
    r = run({}, df, start=df.index[10].date(), end=df.index[20].date())
    assert len(r.equity) == 11
    with pytest.raises(ValueError):
        cfg(start=date(2024, 2, 1), end=date(2024, 1, 1))
    with pytest.raises(ValueError):
        run({}, df, start=date(2030, 1, 1))
    assert cfg(symbols=[" x ", "X", "y"]).symbols == ["X", "Y"]


def test_missing_symbol_is_a_warning():
    r = run_backtest(Script(), {"X": bars([1, 2])}, cfg(symbols=["X", "NODATA"]))
    assert any("NODATA" in w for w in r.warnings)


def test_bad_columns_rejected():
    with pytest.raises(ValueError, match="columns"):
        run_backtest(Script(), {"X": pd.DataFrame({"close": [1.0]}, index=pd.DatetimeIndex(["2024-01-01"]))}, cfg())


def test_unknown_param_rejected():
    with pytest.raises(ValueError, match="unknown parameter"):
        EMA({"nope": 1})


def test_examples_run_and_trade():
    df = walk(400, seed=3)
    for S in (EMA, RSI):
        r = run_backtest(S(), {"X": df}, cfg(charges=None, sizing=Sizing(mode="pct_equity", pct=50)))
        assert r.total_bars == 400 and r.counters["signals"] >= 0
    r = run_backtest(EMA({"allow_short": True}), {"X": df}, cfg(segment=Segment.FUT))
    assert any(t["side"] == "SHORT" for t in r.trades)


def test_ctx_account_and_log():
    class S(BaseStrategy):
        def on_bar(self, bar, ctx):
            assert ctx.cash() == 100_000 and ctx.equity() == 100_000 and ctx.symbols() == ["X"]
            assert ctx.position("x").is_flat and ctx.segment is Segment.EQ_DELIVERY
            ctx.log("hello")
            with pytest.raises(KeyError):
                ctx.closes("NOPE")
            return []
    r = run_backtest(S(), {"X": bars([1, 2])}, cfg())
    assert r.logs and "hello" in r.logs[0]
