"""Real-time market data for paper trading during market hours.

    FYERS data WebSocket ──ticks──> LiveFeed.on_tick (socket thread: only queues)
                                         │
    firm loop (one thread, under the firm lock):
        LiveFeed.drain_prices()  -> every tick price goes to the paper broker (stops/targets/limits fill realistically)
        LiveFeed.next()          -> bars that have CLOSED (bucket end <= now) -> strategies, exactly like the replay feed

LiveFeed has the same interface as ReplayFeed (next / history / symbols / done / now), so the agents do not know which
feed they run on. Bars are stamped with their START time (09:15 = the 09:15-09:20 bar), like the stored data, and a
bar only reaches a strategy after it has closed: no look-ahead.

The tick source is pluggable. FyersTickSource wraps the official `fyers-apiv3` SDK (optional dependency, imported
lazily). Constructor arguments and message keys were checked against the fyers-apiv3 3.3.0 source; a connection to
a real FYERS session could not be tested from the build environment."""
from __future__ import annotations

import logging
import os
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import pandas as pd

from firm.core.models import Timeframe
from firm.data import providers as P

from .market_data import Tick

log = logging.getLogger("firm.feed")
IST = ZoneInfo("Asia/Kolkata")
TF_MIN = {Timeframe.M1: 1, Timeframe.M5: 5, Timeframe.M15: 15, Timeframe.H1: 60}
SESSION_START = (9, 15)                                  # NSE cash/F&O; buckets are aligned to 09:15 IST


def bucket_start(ts: datetime, tf: Timeframe) -> datetime:
    """Start of the bar `ts` falls in, aligned to the 09:15 IST session open (so 5m bars are 09:15, 09:20, ...)."""
    t = ts.astimezone(IST)
    anchor = t.replace(hour=SESSION_START[0], minute=SESSION_START[1], second=0, microsecond=0)
    step = TF_MIN[tf]
    mins = int((t - anchor).total_seconds() // 60)
    return anchor + timedelta(minutes=(mins // step) * step)


@dataclass
class _Bar:
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    cum0: float | None                                    # cumulative day volume at the bar's first tick

    def as_dict(self) -> dict[str, float]:
        return {"open": self.open, "high": self.high, "low": self.low, "close": self.close, "volume": self.volume}


class TickSource(Protocol):
    def start(self, symbols: list[str], on_tick: Callable[[str, float, datetime, float | None], None]) -> None: ...
    def stop(self) -> None: ...


class LiveFeed:
    kind = "live"

    def __init__(self, timeframe: Timeframe, history: dict[str, pd.DataFrame] | None = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), keep: int = 2000):
        if timeframe not in TF_MIN:
            raise ValueError("the live feed builds intraday bars: use 1m, 5m, 15m or 1h")
        self.timeframe, self.clock, self.keep = timeframe, clock, keep
        self.data: dict[str, pd.DataFrame] = {s: df.tail(keep) for s, df in (history or {}).items()}
        self.building: dict[str, _Bar] = {}
        self.closed: deque[tuple[datetime, str, dict[str, float]]] = deque()
        self.prices: deque[tuple[str, float, datetime]] = deque(maxlen=50_000)
        self.ltp: dict[str, float] = {}
        self.last_tick_at: datetime | None = None
        self.ticks = 0
        self.lock = threading.Lock()
        self.stopped = False
        self.pos, self.times = 0, []                     # replay-compatible progress fields (unused for live)
        self._now: datetime | None = None
        self.source: TickSource | None = None

    # ---------------------------------------------------------------------------------------------- input side
    def on_tick(self, symbol: str, ltp: float, ts: datetime | None = None, cum_volume: float | None = None) -> None:
        """Called from the socket thread. Only updates in-memory state; never touches the broker."""
        if not ltp or ltp <= 0:
            return
        ts = (ts or self.clock()).astimezone(UTC)
        start = bucket_start(ts, self.timeframe)
        with self.lock:
            self.ticks += 1
            self.last_tick_at = ts
            self.ltp[symbol] = ltp
            self.prices.append((symbol, ltp, ts))
            b = self.building.get(symbol)
            if b is not None and start > b.start:            # a tick of the next bar closes the current one
                self._close(symbol, b)
                b = None
            if b is None:
                self.building[symbol] = _Bar(start, ltp, ltp, ltp, ltp, 0.0, cum_volume)
            elif start == b.start:
                b.high, b.low, b.close = max(b.high, ltp), min(b.low, ltp), ltp
                if cum_volume is not None and b.cum0 is not None:
                    b.volume = max(0.0, cum_volume - b.cum0)
            # a late tick from an already-closed bar is ignored for bars (its price still reached the broker)

    def _close(self, symbol: str, b: _Bar) -> None:
        self.closed.append((b.start, symbol, b.as_dict()))
        row = pd.DataFrame([b.as_dict()], index=pd.DatetimeIndex([pd.Timestamp(b.start)]).tz_convert(P.IST))
        df = self.data.get(symbol)
        self.data[symbol] = row if df is None or df.empty else pd.concat([df[df.index < row.index[0]], row]).tail(self.keep)

    def close_due(self, now: datetime | None = None) -> None:
        """Close bars whose time is over even when no newer tick arrived (quiet symbol / end of session)."""
        now = (now or self.clock()).astimezone(UTC)
        step = timedelta(minutes=TF_MIN[self.timeframe])
        with self.lock:
            for sym, b in list(self.building.items()):
                if b.start + step <= now:
                    self._close(sym, b)
                    del self.building[sym]

    # ---------------------------------------------------------------------------------------------- firm side
    def drain_prices(self) -> list[tuple[str, float, datetime]]:
        with self.lock:
            out = list(self.prices)
            self.prices.clear()
            return out

    def next(self) -> Tick | None:
        """All bars that closed since the last call, grouped into one Tick per bar time (oldest first is returned;
        the rest wait for the next call so strategies see every bar)."""
        self.close_due()
        with self.lock:
            if not self.closed:
                return None
            first = self.closed[0][0]
            bars = {}
            while self.closed and self.closed[0][0] == first:
                _, sym, bar = self.closed.popleft()
                bars[sym] = bar
            self._now = first
            return Tick(first, bars)

    def history(self, symbol: str, n: int) -> pd.DataFrame:
        with self.lock:
            df = self.data.get(symbol)
            if df is None:
                return pd.DataFrame()
            if self._now is not None:
                df = df.loc[:pd.Timestamp(self._now).tz_convert(P.IST)]
            return df.tail(n).copy()

    def symbols(self) -> list[str]:
        return sorted(set(self.data) | set(self.building) | set(self.ltp))

    @property
    def done(self) -> bool:
        return self.stopped

    @property
    def now(self) -> datetime | None:
        return self._now

    def info(self) -> dict[str, Any]:
        with self.lock:
            return {"ticks": self.ticks, "last_tick_at": self.last_tick_at.isoformat() if self.last_tick_at else None,
                    "building": {s: b.start.isoformat() for s, b in self.building.items()}, "ltp": dict(self.ltp)}

    # ---------------------------------------------------------------------------------------------- lifecycle
    @classmethod
    def open(cls, source: TickSource, symbols: list[str], timeframe: Timeframe, warmup_source: str = "sample",
             warmup_days: int = 10, end: date | None = None, **kw: Any) -> LiveFeed:
        end = end or date.today()
        hist, errors = P.load_many(warmup_source, symbols, timeframe, end - timedelta(days=warmup_days), end)
        if errors:
            log.warning("live feed warm-up: %s", "; ".join(errors))
        feed = cls(timeframe, {s: df for s, df in hist.items() if len(df)}, **kw)
        feed.source = source
        source.start(symbols, feed.on_tick)
        return feed

    def stop(self) -> None:
        self.stopped = True
        if self.source is not None:
            try:
                self.source.stop()
            except Exception:                                     # noqa: BLE001
                log.exception("tick source stop failed")


class FyersTickSource:
    """FYERS API v3 data WebSocket (requirements-fyers.txt). Needs FYERS_APP_ID and today's FYERS_ACCESS_TOKEN.
    Message keys used: `symbol`, `ltp`, `vol_traded_today`, `exch_feed_time` (fyers-apiv3 3.3.0 map.json)."""

    def __init__(self, app_id: str, access_token: str, socket_factory: Callable[..., Any] | None = None,
                 log_dir: str | None = None):
        if not app_id or not access_token:
            raise ValueError("live feed needs FYERS_APP_ID and FYERS_ACCESS_TOKEN in .env")
        self.app_id, self.token = app_id, access_token
        self.factory = socket_factory
        self.log_dir = log_dir                           # the SDK writes fyersDataSocket.log here (default: data dir)
        self.ws: Any = None
        self.map: dict[str, str] = {}

    def start(self, symbols: list[str], on_tick: Callable[[str, float, datetime, float | None], None]) -> None:
        self.map = {P.FyersProvider.broker_symbol(s): s for s in symbols}
        factory = self.factory
        if factory is None:
            try:
                from fyers_apiv3.FyersWebsocket import data_ws  # type: ignore[import-not-found]
            except ImportError as e:
                raise ValueError("the live feed needs the FYERS SDK: pip install -r requirements-fyers.txt") from e
            factory = data_ws.FyersDataSocket

        def on_message(msg: Any) -> None:
            for m in msg if isinstance(msg, list) else [msg]:
                if not isinstance(m, dict) or "ltp" not in m or "symbol" not in m:
                    continue
                sym = self.map.get(m["symbol"]) or m["symbol"]
                ts = m.get("exch_feed_time") or m.get("last_traded_time")
                when = datetime.fromtimestamp(int(ts), UTC) if ts else None
                vol = m.get("vol_traded_today")
                on_tick(sym, float(m["ltp"]), when, float(vol) if vol is not None else None)

        def on_open() -> None:                       # (not keep_running(): it starts a non-daemon busy thread)
            self.ws.subscribe(symbols=list(self.map), data_type="SymbolUpdate")

        self.ws = factory(access_token=f"{self.app_id}:{self.token}", log_path=self._log_dir(), litemode=False, write_to_file=False,
                          reconnect=True, on_connect=on_open, on_close=lambda m: log.warning("FYERS socket closed: %s", m),
                          on_error=lambda m: log.error("FYERS socket error: %s", m), on_message=on_message)
        self.ws.connect()

    def _log_dir(self) -> str:
        d = self.log_dir or str(P.DATA_DIR)
        os.makedirs(d, exist_ok=True)
        return d

    def stop(self) -> None:
        if self.ws is not None:
            for name in ("unsubscribe", "close_connection"):
                fn = getattr(self.ws, name, None)
                if fn is None:
                    continue
                try:
                    fn(symbols=list(self.map)) if name == "unsubscribe" else fn()
                except Exception:                                  # noqa: BLE001
                    log.exception("FYERS socket %s failed", name)
