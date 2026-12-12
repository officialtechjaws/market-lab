import math
from datetime import date

import pandas as pd
import pytest
from conftest import walk

from firm.backtest import metrics as M
from firm.backtest import optimize as O
from firm.backtest.engine import BacktestConfig
from firm.core.models import Sizing
from firm.strategy.examples.ema_crossover import Strategy as EMA


def eq(values, start="2024-01-01", freq="D"):
    return pd.Series(values, index=pd.date_range(start, periods=len(values), freq=freq, tz="Asia/Kolkata"), dtype=float)


def trade(pnl, charges=1.0, side="LONG", bars=2):
    return {"net_pnl": pnl, "charges": charges, "side": side, "bars_held": bars}


def test_drawdown_and_duration():
    e = eq([100, 120, 90, 95, 130, 100])
    dd = M.drawdown(e)
    assert dd.min() == pytest.approx(-25.0)
    assert M.max_dd_duration_days(e) == 2


def test_trade_statistics():
    t = [trade(100), trade(-50), trade(200), trade(-50)]
    m = M.compute(eq([1000, 1100, 1050, 1250, 1200]), t, 1000)
    assert m["num_trades"] == 4 and m["win_rate_pct"] == 50
    assert m["profit_factor"] == pytest.approx(3.0)
    assert m["avg_win"] == 150 and m["avg_loss"] == -50 and m["payoff_ratio"] == 3
    assert m["expectancy"] == 50 and m["net_pnl"] == 200 and m["total_return_pct"] == 20
    assert m["largest_win"] == 200 and m["largest_loss"] == -50 and m["total_charges"] == 4


def test_no_losers_profit_factor_none_and_no_trades():
    m = M.compute(eq([100, 110]), [trade(10)], 100)
    assert m["profit_factor"] is None
    m = M.compute(eq([100, 100, 100]), [], 100)
    assert m["num_trades"] == 0 and m["win_rate_pct"] is None and m["sharpe"] is None and m["expectancy"] is None


def test_cagr_one_year_doubling():
    e = eq([100.0, 200.0], start="2023-01-01", freq="365D")
    e = pd.concat([e.iloc[:1], pd.Series([200.0], index=[e.index[0] + pd.Timedelta(days=365.25)])])
    m = M.compute(e, [], 100)
    assert m["cagr_pct"] == pytest.approx(100.0, abs=0.1)


def test_sharpe_sortino_sign_and_risk_free():
    up = eq([100 * 1.001 ** i * (1 + 0.002 * (-1) ** i) for i in range(300)])
    m = M.compute(up, [], 100)
    assert m["sharpe"] > 0 and m["sortino"] > m["sharpe"] and m["volatility_pct"] > 0
    m2 = M.compute(up, [], 100, risk_free_pct=10)
    assert m2["sharpe"] < m["sharpe"]


def test_intraday_equity_is_resampled_daily():
    idx = pd.date_range("2024-01-01 09:15", periods=300, freq="5min", tz="Asia/Kolkata")
    e = pd.Series([100 + i * 0.01 for i in range(300)], index=idx)
    assert len(M.daily_equity(e)) == 2


def test_monthly_returns():
    e = eq([100, 110, 121], start="2024-01-31", freq="ME")
    m = M.monthly_returns(e, 100)
    assert [x["ret_pct"] for x in m] == [0.0, 10.0, 10.0]
    assert m[0]["year"] == 2024 and m[0]["month"] == 1
    assert M.monthly_returns(pd.Series(dtype=float), 100) == []


def test_exposure():
    m = M.compute(eq([1, 1, 1, 1]), [], 1, exposure_bars=1, total_bars=4)
    assert m["exposure_pct"] == 25


# ------------------------------------------------------------------ optimisation
def test_combos_and_limit():
    assert O.combos({}) == [{}]
    assert len(O.combos({"a": [1, 2], "b": [3, 4, 5]})) == 6
    with pytest.raises(ValueError, match="limit"):
        O.combos({"a": list(range(30)), "b": list(range(30))}, max_combos=100)
    with pytest.raises(ValueError):
        O.combos({"a": []})


def test_score_rules():
    assert O.score({"sharpe": 1.2, "num_trades": 10}, "sharpe", 5) == 1.2
    assert O.score({"sharpe": 1.2, "num_trades": 2}, "sharpe", 5) == -math.inf
    assert O.score({"sharpe": None, "num_trades": 10}, "sharpe", 1) == -math.inf
    with pytest.raises(ValueError):
        O.score({}, "nope", 1)


def test_windows_rolling_and_anchored():
    w = O.windows(date(2020, 1, 1), date(2022, 12, 31), 12, 6, anchored=False)
    assert w[0]["is_start"] == date(2020, 1, 1) and w[0]["oos_start"] == date(2021, 1, 1)
    assert w[1]["is_start"] == date(2020, 7, 1) and w[-1]["oos_end"] <= date(2022, 12, 31)
    a = O.windows(date(2020, 1, 1), date(2022, 12, 31), 12, 6, anchored=True)
    assert all(x["is_start"] == date(2020, 1, 1) for x in a)
    with pytest.raises(ValueError):
        O.windows(date(2020, 1, 1), date(2020, 6, 1), 12, 3, False)
    with pytest.raises(ValueError):
        O.windows(date(2020, 1, 1), date(2022, 6, 1), 0, 3, False)


@pytest.fixture
def data():
    return {"X": walk(800, seed=11, start="2021-01-01 09:15")}


def test_grid_search_sorted_by_objective(data):
    cfg = BacktestConfig(symbols=["X"], sizing=Sizing(mode="pct_equity", pct=50))
    rows = O.grid_search(EMA, data, cfg, {"fast": [5, 9], "slow": [21, 34]}, "net_pnl")
    assert len(rows) == 4
    scores = [r["score"] for r in rows if r["score"] is not None]
    assert scores == sorted(scores, reverse=True)
    assert rows[0]["metrics"]["net_pnl"] == rows[0]["score"]


def test_grid_bad_param_recorded(data):
    rows = O.grid_search(EMA, data, BacktestConfig(symbols=["X"]), {"zzz": [1]}, "sharpe")
    assert rows[0]["error"] and rows[0]["score"] is None


def test_walk_forward_stitches_out_of_sample(data):
    cfg = BacktestConfig(symbols=["X"], sizing=Sizing(mode="pct_equity", pct=50))
    wf = O.walk_forward(EMA, data, cfg, {"fast": [5, 9], "slow": [21, 34]}, "net_pnl",
                        {"is_months": 12, "oos_months": 6, "min_trades": 1})
    assert len(wf["windows"]) >= 2
    first_oos = pd.Timestamp(wf["windows"][0]["oos_start"]).date()
    assert pd.Timestamp(wf["equity"][0][0]).date() >= first_oos          # nothing from the first in-sample period
    assert all(pd.Timestamp(t["entry_ts"]).date() >= first_oos for t in wf["trades"])
    assert wf["metrics"]["num_trades"] == len(wf["trades"])


def test_walk_forward_no_qualifying_combo(data):
    cfg = BacktestConfig(symbols=["X"])
    wf = O.walk_forward(EMA, data, cfg, {"fast": [5]}, "sharpe", {"is_months": 12, "oos_months": 6, "min_trades": 10_000})
    assert wf["equity"] == [] and wf["windows"][0]["note"]
