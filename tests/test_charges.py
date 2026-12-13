import pytest

from firm.core.charges import ChargeBreakdown, ChargesCalculator, default_config, load_config
from firm.core.models import Segment, Side


@pytest.fixture
def calc():
    return ChargesCalculator()


def test_intraday_buy_matches_hand_calculation(calc):
    c = calc.order(Segment.EQ_INTRADAY, Side.BUY, 100, 1000.0)        # turnover 1,00,000
    assert c.brokerage == pytest.approx(20.0)                         # min(0.03% = 30, cap 20)
    assert c.stt == 0.0                                               # STT on the sell side only
    assert c.exchange_txn == pytest.approx(2.97)
    assert c.sebi == pytest.approx(0.10)
    assert c.stamp == pytest.approx(3.0)
    assert c.dp == 0.0
    assert c.gst == pytest.approx(0.18 * (20 + 2.97 + 0.10))
    assert c.total == pytest.approx(20 + 2.97 + 0.10 + 3.0 + 0.18 * 23.07)


def test_intraday_sell_has_stt_no_stamp(calc):
    c = calc.order(Segment.EQ_INTRADAY, Side.SELL, 100, 1000.0)
    assert c.stt == pytest.approx(25.0)
    assert c.stamp == 0.0


def test_small_order_brokerage_below_cap(calc):
    c = calc.order(Segment.EQ_INTRADAY, Side.BUY, 10, 100.0)          # turnover 1000 -> 0.03% = 0.30
    assert c.brokerage == pytest.approx(0.30)


def test_delivery_both_sides_stt_and_dp_on_sell(calc):
    b = calc.order(Segment.EQ_DELIVERY, Side.BUY, 10, 1000.0)
    s = calc.order(Segment.EQ_DELIVERY, Side.SELL, 10, 1000.0)
    assert b.stt == pytest.approx(10.0) and s.stt == pytest.approx(10.0)
    assert b.stamp == pytest.approx(1.5) and s.stamp == 0.0
    assert b.dp == 0.0 and s.dp == pytest.approx(15.93)
    assert s.gst == pytest.approx(0.18 * (s.brokerage + s.exchange_txn + s.sebi + s.dp))


def test_options_flat_brokerage_on_premium(calc):
    c = calc.order(Segment.OPT, Side.SELL, 75, 120.0)                 # premium turnover 9000
    assert c.brokerage == pytest.approx(20.0)
    assert c.stt == pytest.approx(9000 * 0.0015)


def test_futures_and_commodity(calc):
    f = calc.order(Segment.FUT, Side.SELL, 75, 24000.0)
    assert f.stt == pytest.approx(75 * 24000 * 0.0005)
    m = calc.order(Segment.COMMODITY_FUT, Side.BUY, 100, 6000.0)
    assert m.stt == 0.0 and m.stamp == pytest.approx(600000 * 0.00002)


def test_zero_or_negative_is_free(calc):
    assert calc.order(Segment.FUT, Side.BUY, 0, 100).total == 0
    assert calc.order(Segment.FUT, Side.BUY, 10, 0).total == 0


def test_round_trip_long_and_short(calc):
    long = calc.round_trip(Segment.EQ_INTRADAY, 100, 1000, 1010, long=True)
    short = calc.round_trip(Segment.EQ_INTRADAY, 100, 1000, 1010, long=False)
    assert long.stt == pytest.approx(1010 * 100 * 0.00025)            # sold at exit
    assert short.stt == pytest.approx(1000 * 100 * 0.00025)           # sold at entry
    assert isinstance(long + short, ChargeBreakdown)


def test_override_is_deep_merged():
    cfg = load_config({"gst_pct": 0, "segments": {"EQ_INTRADAY": {"brokerage_max_rs": 0}}})
    c = ChargesCalculator(cfg).order(Segment.EQ_INTRADAY, Side.BUY, 100, 1000.0)
    assert c.brokerage == 0 and c.gst == 0
    assert cfg.segments[Segment.EQ_INTRADAY].stt.sell == default_config().segments[Segment.EQ_INTRADAY].stt.sell


def test_override_rejects_negative_rates():
    with pytest.raises(ValueError):
        load_config({"gst_pct": -1})


def test_defaults_have_every_segment_and_a_version():
    cfg = default_config()
    assert set(cfg.segments) == set(Segment)
    assert cfg.version and cfg.effective_from
