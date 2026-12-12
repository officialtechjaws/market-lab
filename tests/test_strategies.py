import numpy as np
import pytest
from conftest import walk

from firm.backtest.engine import BacktestConfig, run_backtest
from firm.core.models import Sizing
from firm.strategy import indicators as I
from firm.strategy.lab_adapter import STRATEGY_NAMES, LabSwingStrategy
from firm.strategy.template import Strategy as Template


def test_template_runs():
    r = run_backtest(Template(), {"X": walk(300)}, BacktestConfig(symbols=["X"], sizing=Sizing(mode="pct_equity", pct=50)))
    assert r.trades and all(t["side"] == "LONG" for t in r.trades)


@pytest.mark.parametrize("exit_", ["rr2", "ema20", "time5", "none"])
def test_lab_adapter_runs_with_market_context(exit_):
    data = {"X": walk(600, seed=4), "NIFTY": walk(600, seed=9)}
    s = LabSwingStrategy({"rule": "Pullback to 20 EMA", "exit": exit_, "max_bars": 15})
    r = run_backtest(s, data, BacktestConfig(symbols=["X", "NIFTY"]))
    assert all(t["symbol"] == "X" for t in r.trades)                  # the index is context only
    for t in r.trades:
        assert t["stop_loss"] < t["entry_px"] * 1.05


def test_lab_adapter_without_index_and_validation():
    r = run_backtest(LabSwingStrategy({"rule": "20-day breakout"}), {"X": walk(500, seed=8)}, BacktestConfig(symbols=["X"]))
    assert r.total_bars == 500
    assert len(STRATEGY_NAMES) == 23
    with pytest.raises(ValueError, match="unknown rule"):
        LabSwingStrategy({"rule": "nope"})
    with pytest.raises(ValueError, match="exit"):
        LabSwingStrategy({"exit": "never"})


def test_indicators():
    x = np.arange(1, 21, dtype=float)
    assert np.isnan(I.sma(x, 5)[3]) and I.sma(x, 5)[4] == 3
    assert np.isnan(I.sma(x[:2], 5)).all()
    assert I.ema(x, 3)[-1] < x[-1]
    r = I.rsi(x, 14)
    assert np.isnan(r[0]) and r[-1] > 90
    assert I.rsi(np.array([1.0]), 14).size == 1
    a = I.atr(x + 1, x - 1, x, 14)
    assert a[-1] > 0 and I.atr(np.array([]), np.array([]), np.array([])).size == 0
    assert I.crossed_above(np.array([1.0, 3.0]), np.array([2.0, 2.0]))
    assert I.crossed_below(np.array([3.0, 1.0]), 2.0)
    assert not I.crossed_above(np.array([3.0]), 2.0)
