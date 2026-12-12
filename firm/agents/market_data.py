"""Market Data agent: turns a feed into closed bars + last prices, publishes them on the bus (-> Redis) and feeds
the paper broker.

Feeds:
  ReplayFeed  (paper default) steps through stored/synthetic bars one bar per tick, so the whole agent pipeline can
              be watched end to end outside market hours. The simulated clock is the bar time.
  A FYERS WebSocket feed for real-time paper/live trading arrives in Phase 5 (it needs the daily login flow)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import pandas as pd

from firm.core.models import Timeframe
from firm.data import providers as P


@dataclass
class Tick:
    ts: datetime
    bars: dict[str, dict[str, float]]             # symbol -> the bar that just closed


@dataclass
class ReplayFeed:
    data: dict[str, pd.DataFrame]
    timeframe: Timeframe
    start_index: int = 300                         # warm-up bars available to strategies before the first tick
    pos: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        idx = sorted(set().union(*[set(df.index) for df in self.data.values()]))
        if len(idx) <= self.start_index:
            self.start_index = max(1, len(idx) // 2)
        self.times = idx
        self.pos = self.start_index

    @classmethod
    def load(cls, source: str, symbols: list[str], timeframe: Timeframe, days: int | None = None,
             end: date | None = None, start_index: int = 300) -> ReplayFeed:
        end = end or date.today()
        days = days or (900 if timeframe is Timeframe.D1 else 40)
        data, errors = P.load_many(source, symbols, timeframe, end - timedelta(days=days), end)
        data = {s: df for s, df in data.items() if len(df)}
        if not data:
            raise ValueError("no data for the replay feed" + (f": {'; '.join(errors)}" if errors else ""))
        return cls(data, timeframe, start_index)

    @property
    def done(self) -> bool:
        return self.pos >= len(self.times)

    @property
    def now(self) -> datetime | None:
        return pd.Timestamp(self.times[min(self.pos, len(self.times)) - 1]).to_pydatetime() if self.pos else None

    def next(self) -> Tick | None:
        if self.done:
            return None
        t = self.times[self.pos]
        self.pos += 1
        bars = {}
        for s, df in self.data.items():
            if t in df.index:
                r = df.loc[t]
                bars[s] = {k: float(r[k]) for k in ("open", "high", "low", "close", "volume")}
        return Tick(pd.Timestamp(t).to_pydatetime(), bars)

    def history(self, symbol: str, n: int) -> pd.DataFrame:
        """Closed bars up to and including the current tick (never the future)."""
        df = self.data.get(symbol)
        if df is None or not self.pos:
            return pd.DataFrame()
        cutoff = self.times[self.pos - 1]
        return df.loc[:cutoff].tail(n)

    def symbols(self) -> list[str]:
        return list(self.data)
