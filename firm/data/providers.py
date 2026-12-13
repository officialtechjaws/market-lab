"""Historical OHLCV providers + a Parquet cache.

Every provider returns a DataFrame indexed by tz-aware (Asia/Kolkata) bar OPEN time with columns
open, high, low, close, volume. Bars are cached in data/parquet/<source>/<timeframe>/<SYMBOL>.parquet and merged
on every fetch, so history keeps growing."""
from __future__ import annotations

import hashlib
import io
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol

import numpy as np
import pandas as pd

from firm.core.models import Timeframe

IST = "Asia/Kolkata"
DATA_DIR = Path(os.environ.get("FIRM_DATA_DIR", Path(__file__).resolve().parents[2] / "data"))
PARQUET = DATA_DIR / "parquet"
COLS = ["open", "high", "low", "close", "volume"]


class DataProvider(Protocol):
    source: str

    def history(self, symbol: str, tf: Timeframe, start: date, end: date) -> pd.DataFrame: ...


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    """Lower-case columns, tz-aware IST index, sorted, de-duplicated, sane OHLC."""
    d = df.copy()
    d.columns = [str(c).strip().lower() for c in d.columns]
    if not isinstance(d.index, pd.DatetimeIndex):
        for k in ("datetime", "timestamp", "date", "time"):
            if k in d.columns:
                d.index = pd.to_datetime(d.pop(k))
                break
        else:
            raise ValueError("need a datetime/date/timestamp column")
    idx = pd.DatetimeIndex(d.index)
    d.index = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
    missing = {"open", "high", "low", "close"} - set(d.columns)
    if missing:
        raise ValueError(f"missing column(s): {', '.join(sorted(missing))}")
    if "volume" not in d:
        d["volume"] = 0.0
    d = d[COLS].apply(pd.to_numeric, errors="coerce").dropna(subset=["open", "high", "low", "close"])
    d = d[~d.index.duplicated(keep="last")].sort_index()
    bad = (d.high < d[["open", "close", "low"]].max(axis=1)) | (d.low > d[["open", "close", "high"]].min(axis=1)) | (d.close <= 0)
    if bad.any():
        d = d[~bad]
    d["volume"] = d["volume"].fillna(0.0)
    return d


# ------------------------------------------------------------------------------------------------ cache
def cache_path(source: str, symbol: str, tf: Timeframe) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_&" else "_" for ch in symbol.upper())
    return PARQUET / source / tf.value / f"{safe}.parquet"


def cache_read(source: str, symbol: str, tf: Timeframe) -> pd.DataFrame | None:
    p = cache_path(source, symbol, tf)
    return pd.read_parquet(p) if p.exists() else None


def cache_write(source: str, symbol: str, tf: Timeframe, df: pd.DataFrame) -> pd.DataFrame:
    p = cache_path(source, symbol, tf)
    p.parent.mkdir(parents=True, exist_ok=True)
    old = cache_read(source, symbol, tf)
    if old is not None and not old.empty:
        df = pd.concat([old, df])
    df = normalize(df)
    tmp = p.with_suffix(".tmp")
    df.to_parquet(tmp)
    tmp.replace(p)
    return df


def cached_symbols(source: str | None = None) -> list[dict[str, str]]:
    out = []
    if PARQUET.exists():
        for p in sorted(PARQUET.glob("*/*/*.parquet")):
            if source and p.parts[-3] != source:
                continue
            out.append({"source": p.parts[-3], "timeframe": p.parts[-2], "symbol": p.stem})
    return out


def load(provider: DataProvider, symbol: str, tf: Timeframe, start: date, end: date, refresh: bool = False) -> pd.DataFrame:
    """Cache first; ask the provider only when the cache does not cover [start, end]."""
    df = cache_read(provider.source, symbol, tf)
    covered = df is not None and not df.empty and df.index[0].date() <= start and df.index[-1].date() >= min(end, _last_session())
    if refresh or not covered:
        if provider.source == "csv":
            if df is None:
                raise ValueError(f"no uploaded data for {symbol} {tf.value}; upload a CSV first")
        else:
            fresh = provider.history(symbol, tf, start, end)
            if fresh is not None and not fresh.empty:
                df = cache_write(provider.source, symbol, tf, fresh)
    if df is None or df.empty:
        raise ValueError(f"no data for {symbol} {tf.value} from {provider.source}")
    return df[(df.index.date >= start) & (df.index.date <= end)]


def _last_session() -> date:
    d = date.today() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


# ------------------------------------------------------------------------------------------------ sample
class SampleProvider:
    """DETERMINISTIC SYNTHETIC prices (geometric random walk with regimes) for demos and tests when no broker
    or internet is available. Not real market data: never draw trading conclusions from it."""
    source = "sample"

    def history(self, symbol: str, tf: Timeframe, start: date, end: date) -> pd.DataFrame:
        seed = int(hashlib.sha256(f"{symbol.upper()}|{tf.value}".encode()).hexdigest()[:8], 16)
        rng = np.random.default_rng(seed)
        days = pd.bdate_range(start, end)
        if tf is Timeframe.D1:
            idx = pd.DatetimeIndex([pd.Timestamp(d).replace(hour=9, minute=15) for d in days]).tz_localize(IST)
            vol_scale = 1.0
        else:
            step = {Timeframe.M1: 1, Timeframe.M5: 5, Timeframe.M15: 15, Timeframe.H1: 60}[tf]
            mins = list(range(0, 375, step))
            idx = pd.DatetimeIndex([pd.Timestamp(d) + pd.Timedelta(hours=9, minutes=15 + m) for d in days for m in mins]).tz_localize(IST)
            vol_scale = (step / 375) ** 0.5
        n = len(idx)
        if n == 0:
            return pd.DataFrame(columns=COLS)
        base = 100 + seed % 2900
        regime = np.repeat(rng.choice([-1, 0, 1], size=n // 60 + 1, p=[0.3, 0.3, 0.4]), 60)[:n]
        drift = regime * 0.0009 * vol_scale
        sigma = 0.016 * vol_scale * (1 + 0.5 * (regime == -1))
        r = drift + sigma * rng.standard_t(5, n) / np.sqrt(5 / 3)
        close = base * np.exp(np.cumsum(r))
        open_ = np.concatenate([[base], close[:-1]]) * np.exp(rng.normal(0, sigma / 3, n))
        span = np.abs(rng.normal(0, sigma, n)) * close
        high = np.maximum(open_, close) + span * rng.uniform(0.2, 1, n)
        low = np.minimum(open_, close) - span * rng.uniform(0.2, 1, n)
        vol = rng.lognormal(12, 0.6, n) * (1 + 3 * np.abs(r) / sigma.mean())
        return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol.round()}, index=idx).round(2)


# ------------------------------------------------------------------------------------------------ csv
class CsvProvider:
    """Your own data: upload a CSV (datetime/date, open, high, low, close[, volume]); it is stored in the cache."""
    source = "csv"

    def history(self, symbol: str, tf: Timeframe, start: date, end: date) -> pd.DataFrame:
        raise ValueError("CSV data comes from uploads only")

    @staticmethod
    def ingest(symbol: str, tf: Timeframe, content: bytes) -> pd.DataFrame:
        df = pd.read_csv(io.BytesIO(content))
        df = normalize(df)
        if len(df) < 2:
            raise ValueError("the CSV has fewer than 2 valid rows")
        return cache_write("csv", symbol, tf, df)


# ------------------------------------------------------------------------------------------------ yahoo
class YahooProvider:
    """Free, delayed Yahoo Finance history, reusing Market Lab's downloader (lab/bars.py).
    Yahoo serves 5m for ~60 days, 60m for ~2 years, daily for ~5 years from today."""
    source = "yahoo"

    def history(self, symbol: str, tf: Timeframe, start: date, end: date) -> pd.DataFrame:
        if tf not in (Timeframe.M5, Timeframe.H1, Timeframe.D1):
            raise ValueError("Yahoo supports 5m, 60m and 1d here")
        from lab import bars as B
        return normalize(B.download(symbol.upper(), tf.value))


# ------------------------------------------------------------------------------------------------ fyers
class FyersProvider:
    """FYERS API v3 historical candles. Needs FYERS_APP_ID and FYERS_ACCESS_TOKEN (a day's token; the login flow
    arrives with the broker adapter in Phase 3). Requests are chunked to FYERS's per-request range limits
    (verify against current docs: ~100 days for intraday resolutions, ~366 days for daily) and spaced to stay
    under the API rate limit."""
    source = "fyers"
    URL = "https://api-t1.fyers.in/data/history"
    RES = {Timeframe.M1: "1", Timeframe.M5: "5", Timeframe.M15: "15", Timeframe.H1: "60", Timeframe.D1: "D"}

    def __init__(self, app_id: str | None = None, token: str | None = None, client=None, pause: float = 0.25):
        self.app_id = app_id or os.environ.get("FYERS_APP_ID", "")
        self.token = token or os.environ.get("FYERS_ACCESS_TOKEN", "")
        self.client = client
        self.pause = pause

    @staticmethod
    def broker_symbol(symbol: str) -> str:
        s = symbol.upper()
        if ":" in s:
            return s                                        # already NSE:XYZ-EQ / NSE:NIFTY25DECFUT / MCX:...
        idx = {"NIFTY": "NSE:NIFTY50-INDEX", "BANKNIFTY": "NSE:NIFTYBANK-INDEX", "FINNIFTY": "NSE:FINNIFTY-INDEX",
               "MIDCPNIFTY": "NSE:MIDCPNIFTY-INDEX", "SENSEX": "BSE:SENSEX-INDEX", "INDIAVIX": "NSE:INDIAVIX-INDEX"}
        return idx.get(s, f"NSE:{s}-EQ")

    def _chunks(self, tf: Timeframe, start: date, end: date) -> list[tuple[date, date]]:
        span = 365 if tf is Timeframe.D1 else 99
        out, a = [], start
        while a <= end:
            b = min(end, a + timedelta(days=span))
            out.append((a, b))
            a = b + timedelta(days=1)
        return out

    def history(self, symbol: str, tf: Timeframe, start: date, end: date) -> pd.DataFrame:
        if not (self.app_id and self.token):
            raise ValueError("FYERS is not configured: set FYERS_APP_ID and FYERS_ACCESS_TOKEN in .env")
        import httpx
        client = self.client or httpx.Client(timeout=30)
        rows: list[list[float]] = []
        try:
            for a, b in self._chunks(tf, start, end):
                params = {"symbol": self.broker_symbol(symbol), "resolution": self.RES[tf], "date_format": "1",
                          "range_from": a.isoformat(), "range_to": b.isoformat(), "cont_flag": "1"}
                for attempt in range(4):
                    r = client.get(self.URL, params=params, headers={"Authorization": f"{self.app_id}:{self.token}"})
                    if r.status_code == 429:
                        time.sleep(2 ** attempt)
                        continue
                    r.raise_for_status()
                    break
                j = r.json()
                if j.get("s") not in ("ok", "no_data"):
                    raise ValueError(f"FYERS history error for {symbol}: {j.get('message') or j}")
                rows.extend(j.get("candles") or [])
                time.sleep(self.pause)
        finally:
            if self.client is None:
                client.close()
        if not rows:
            return pd.DataFrame(columns=COLS)
        df = pd.DataFrame(rows, columns=["ts", *COLS])
        df.index = pd.to_datetime(df.pop("ts"), unit="s", utc=True)
        return normalize(df)


PROVIDERS: dict[str, DataProvider] = {"sample": SampleProvider(), "csv": CsvProvider(), "yahoo": YahooProvider(), "fyers": FyersProvider()}


def get_provider(name: str) -> DataProvider:
    try:
        return PROVIDERS[name]
    except KeyError:
        raise ValueError(f"unknown data source {name!r}; one of {', '.join(PROVIDERS)}") from None


def load_many(source: str, symbols: list[str], tf: Timeframe, start: date, end: date) -> tuple[dict[str, pd.DataFrame], list[str]]:
    prov, data, errors = get_provider(source), {}, []
    for s in symbols:
        try:
            data[s] = load(prov, s, tf, start, end)
        except Exception as e:                                   # one bad symbol must not fail the run
            errors.append(f"{s}: {e}")
    return data, errors


def default_range(tf: Timeframe) -> tuple[date, date]:
    end = _last_session()
    days = {Timeframe.D1: 365 * 5, Timeframe.H1: 365, Timeframe.M15: 60, Timeframe.M5: 59, Timeframe.M1: 20}[tf]
    return end - timedelta(days=days), end


def now_ist() -> datetime:
    return pd.Timestamp.now(tz=IST).to_pydatetime()
