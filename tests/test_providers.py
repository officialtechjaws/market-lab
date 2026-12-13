from datetime import date

import pandas as pd
import pytest

from firm.core.models import Timeframe
from firm.data import providers as P


def test_sample_is_deterministic_and_valid():
    a = P.SampleProvider().history("ABC", Timeframe.D1, date(2024, 1, 1), date(2024, 3, 31))
    b = P.SampleProvider().history("ABC", Timeframe.D1, date(2024, 1, 1), date(2024, 3, 31))
    pd.testing.assert_frame_equal(a, b)
    assert (a.high >= a[["open", "close"]].max(axis=1)).all() and (a.low <= a[["open", "close"]].min(axis=1)).all()
    intra = P.SampleProvider().history("ABC", Timeframe.M5, date(2024, 1, 1), date(2024, 1, 2))
    assert len(intra) == 2 * 75 and str(intra.index.tz) == "Asia/Kolkata"


def test_normalize_from_csv_like_frame():
    df = pd.DataFrame({"Date": ["2024-01-02", "2024-01-01", "2024-01-01"], "Open": [2, 1, 1], "High": [3, 2, 2],
                       "Low": [1, 0.5, 0.5], "Close": [2.5, 1.5, 1.5]})
    n = P.normalize(df)
    assert list(n.columns) == P.COLS and len(n) == 2 and n.index.is_monotonic_increasing and (n.volume == 0).all()
    with pytest.raises(ValueError, match="missing"):
        P.normalize(pd.DataFrame({"date": ["2024-01-01"], "close": [1]}))
    with pytest.raises(ValueError, match="datetime"):
        P.normalize(pd.DataFrame({"close": [1]}))


def test_normalize_drops_broken_bars():
    df = pd.DataFrame({"date": ["2024-01-01", "2024-01-02"], "open": [10, 10], "high": [9, 11], "low": [8, 9], "close": [9, 10]})
    assert len(P.normalize(df)) == 1


def test_cache_roundtrip_and_merge(tmp_data):
    s = P.SampleProvider()
    P.cache_write("sample", "abc", Timeframe.D1, s.history("ABC", Timeframe.D1, date(2024, 1, 1), date(2024, 1, 31)))
    P.cache_write("sample", "abc", Timeframe.D1, s.history("ABC", Timeframe.D1, date(2024, 1, 15), date(2024, 2, 29)))
    d = P.cache_read("sample", "ABC", Timeframe.D1)
    assert d.index[0].date() == date(2024, 1, 1) and d.index[-1].date() == date(2024, 2, 29) and d.index.is_unique
    assert {"source": "sample", "timeframe": "1d", "symbol": "ABC"} in P.cached_symbols()
    assert P.cached_symbols("csv") == []


def test_load_uses_cache_then_provider(tmp_data):
    calls = []

    class Fake:
        source = "fake"

        def history(self, symbol, tf, start, end):
            calls.append((start, end))
            return P.SampleProvider().history(symbol, tf, start, end)

    df = P.load(Fake(), "XYZ", Timeframe.D1, date(2024, 1, 1), date(2024, 1, 31))
    assert len(calls) == 1 and df.index[-1].date() <= date(2024, 1, 31)
    P.load(Fake(), "XYZ", Timeframe.D1, date(2024, 1, 5), date(2024, 1, 20))
    assert len(calls) == 1                                             # served from cache


def test_csv_ingest_and_load(tmp_data):
    csv = b"datetime,open,high,low,close,volume\n2024-01-01 09:15,1,2,0.5,1.5,10\n2024-01-01 09:20,1.5,2,1,1.8,5\n"
    df = P.CsvProvider.ingest("MINE", Timeframe.M5, csv)
    assert len(df) == 2
    got = P.load(P.CsvProvider(), "MINE", Timeframe.M5, date(2024, 1, 1), date(2024, 1, 1))
    assert len(got) == 2
    with pytest.raises(ValueError, match="upload a CSV"):
        P.load(P.CsvProvider(), "NONE", Timeframe.D1, date(2024, 1, 1), date(2024, 1, 2))
    with pytest.raises(ValueError):
        P.CsvProvider.ingest("BAD", Timeframe.D1, b"date,open,high,low,close\n2024-01-01,1,1,1,1\n")


def test_load_many_collects_errors(tmp_data):
    data, errors = P.load_many("csv", ["NOPE"], Timeframe.D1, date(2024, 1, 1), date(2024, 1, 2))
    assert data == {} and "NOPE" in errors[0]
    with pytest.raises(ValueError):
        P.get_provider("bloomberg")


class _Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class _Client:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, params=None, headers=None):
        self.calls.append((params, headers))
        return self.responses.pop(0)


def test_fyers_chunks_parses_and_authenticates():
    t0 = int(pd.Timestamp("2024-01-01 09:15", tz="Asia/Kolkata").timestamp())
    ok = _Resp({"s": "ok", "candles": [[t0, 1, 2, 0.5, 1.5, 100]]})
    ok2 = _Resp({"s": "ok", "candles": [[t0 + 86400, 1.5, 2.5, 1, 2, 200]]})
    c = _Client([_Resp({}, 429), ok, ok2])
    f = P.FyersProvider("APP-100", "TOKEN", client=c, pause=0)
    df = f.history("SBIN", Timeframe.D1, date(2023, 1, 1), date(2024, 6, 30))
    assert len(df) == 2 and str(df.index.tz) == "Asia/Kolkata"
    params, headers = c.calls[-1]
    assert params["symbol"] == "NSE:SBIN-EQ" and params["resolution"] == "D" and headers["Authorization"] == "APP-100:TOKEN"
    assert len(f._chunks(Timeframe.M5, date(2024, 1, 1), date(2024, 12, 31))) == 4


def test_fyers_errors_and_symbols():
    with pytest.raises(ValueError, match="not configured"):
        P.FyersProvider("", "", pause=0).history("SBIN", Timeframe.D1, date(2024, 1, 1), date(2024, 1, 2))
    bad = P.FyersProvider("A", "B", client=_Client([_Resp({"s": "error", "message": "invalid token"})]), pause=0)
    with pytest.raises(ValueError, match="invalid token"):
        bad.history("SBIN", Timeframe.D1, date(2024, 1, 1), date(2024, 1, 2))
    assert P.FyersProvider.broker_symbol("nifty") == "NSE:NIFTY50-INDEX"
    assert P.FyersProvider.broker_symbol("MCX:CRUDEOIL25DECFUT") == "MCX:CRUDEOIL25DECFUT"
    empty = P.FyersProvider("A", "B", client=_Client([_Resp({"s": "no_data"})]), pause=0)
    assert empty.history("SBIN", Timeframe.D1, date(2024, 1, 1), date(2024, 1, 2)).empty


def test_default_range():
    s, e = P.default_range(Timeframe.M5)
    assert (e - s).days == 59 and e.weekday() < 5
