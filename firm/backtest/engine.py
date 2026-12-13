"""Event-driven backtester for `BaseStrategy` strategies.

Order of events for every timestamp (all symbols that have a bar at that time):
  1. pending orders from the previous bar's signals fill at THIS bar's open (+ adverse slippage)
  2. open positions are checked against stop / target inside this bar
     (gap through the stop -> fill at the open; bar touches both -> stop first, unless configured otherwise)
  3. intraday segment: positions are squared off at the close of the last bar at/after the square-off time
  4. the strategy sees the CLOSED bar and may return signals -> they become pending for the next bar
Nothing in step 4 can affect steps 1-3 of the same bar, so there is no look-ahead.

Accounting is cash-based on full notional (no margin/leverage modelling): longs pay the notional, shorts receive it,
equity = cash + sum(signed qty x last close). Charges are applied per fill from the segment's charge table."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator, model_validator

from firm.core.charges import ChargeBreakdown, ChargesCalculator, load_config
from firm.core.models import Action, Bar, Segment, Side, Signal, Sizing, Timeframe
from firm.strategy.base import BaseStrategy, Position

TF_MINUTES = {Timeframe.M1: 1, Timeframe.M5: 5, Timeframe.M15: 15, Timeframe.H1: 60, Timeframe.D1: 1440}


class BacktestConfig(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=50)
    timeframe: Timeframe = Timeframe.D1
    start: date | None = None
    end: date | None = None
    capital: float = Field(default=1_000_000, gt=0)
    segment: Segment = Segment.EQ_DELIVERY
    sizing: Sizing = Field(default_factory=Sizing)
    slippage_pct: float = Field(default=0.05, ge=0, le=5, description="% of price, per side, adverse")
    slippage_points: float = Field(default=0.0, ge=0)
    charges: dict[str, Any] | None = Field(default=None, description="partial override of charges.yaml")
    allow_short: bool | None = None                       # None -> not for EQ_DELIVERY, yes otherwise
    squareoff_time: time | None = None                    # None -> 15:15 for EQ_INTRADAY, else no square-off
    stop_first: bool = True                               # bar touches stop and target: stop first (pessimistic)
    max_positions: int | None = Field(default=None, ge=1)
    risk_free_pct: float = Field(default=0.0, ge=0, le=20)
    trade_start: date | None = None                       # bars before this are warm-up only: no signals, no equity
    params: dict[str, Any] = Field(default_factory=dict)  # strategy parameters (override the class defaults)

    @field_validator("symbols")
    @classmethod
    def _clean(cls, v: list[str]) -> list[str]:
        out = []
        for s in v:
            s = s.strip().upper()
            if s and s not in out:
                out.append(s)
        if not out:
            raise ValueError("at least one symbol")
        return out

    @model_validator(mode="after")
    def _defaults(self) -> BacktestConfig:
        if self.start and self.end and self.start > self.end:
            raise ValueError("start must be on or before end")
        if self.trade_start and self.end and self.trade_start > self.end:
            raise ValueError("trade_start must be on or before end")
        if self.allow_short is None:
            self.allow_short = self.segment is not Segment.EQ_DELIVERY
        if self.segment is Segment.EQ_DELIVERY and self.allow_short:
            raise ValueError("EQ_DELIVERY (CNC) cannot be shorted")
        if self.squareoff_time is None and self.segment is Segment.EQ_INTRADAY:
            self.squareoff_time = time(15, 15)
        return self


@dataclass
class _Pending:
    signal: Signal
    qty: int                      # sized at signal time from the signal bar's close
    signal_ts: datetime


@dataclass
class _Open:
    symbol: str
    qty: int                      # signed
    entry_px: float
    entry_ts: datetime
    entry_charges: ChargeBreakdown
    stop: float | None
    target: float | None
    reason: str
    bars: int = 0
    lo: float = math.inf
    hi: float = -math.inf

    def as_position(self) -> Position:
        return Position(self.symbol, self.qty, self.entry_px, self.stop, self.target, self.entry_ts)


@dataclass
class BacktestResult:
    config: dict[str, Any]
    equity: pd.Series                         # equity after every timestamp
    trades: list[dict[str, Any]]
    benchmark: pd.Series | None
    exposure_bars: int
    total_bars: int
    warnings: list[str] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    counters: dict[str, int] = field(default_factory=dict)


class _Book:
    """Per-symbol read-only arrays plus a cursor: what the strategy is allowed to see."""

    def __init__(self, df: pd.DataFrame):
        self.t = df.index.to_numpy()
        self.o, self.h, self.l, self.c, self.v = (df[k].to_numpy(dtype=float, copy=True) for k in ("open", "high", "low", "close", "volume"))
        for a in (self.t, self.o, self.h, self.l, self.c, self.v):
            a.setflags(write=False)
        days = pd.DatetimeIndex(df.index).date
        self.last_of_day = np.append(days[1:] != days[:-1], True)
        self.cur = -1                         # index of the last CLOSED bar the strategy has seen

    def view(self, a: np.ndarray, n: int | None) -> np.ndarray:
        end = self.cur + 1
        return a[max(0, end - n) if n else 0:end]


class _Context:
    def __init__(self, engine: Engine):
        self._e = engine
        self.now: datetime = datetime.min
        self.segment = engine.cfg.segment

    def position(self, symbol: str) -> Position:
        p = self._e.open.get(symbol.upper())
        return p.as_position() if p else Position(symbol.upper())

    def cash(self) -> float:
        return self._e.cash

    def equity(self) -> float:
        return self._e.mark()

    def symbols(self) -> list[str]:
        return list(self._e.books)

    def bars_seen(self, symbol: str) -> int:
        return self._e.books[symbol.upper()].cur + 1

    def _b(self, symbol: str) -> _Book:
        try:
            return self._e.books[symbol.upper()]
        except KeyError:
            raise KeyError(f"{symbol} is not part of this backtest") from None

    def opens(self, symbol: str, n: int | None = None) -> np.ndarray:
        b = self._b(symbol)
        return b.view(b.o, n)

    def highs(self, symbol: str, n: int | None = None) -> np.ndarray:
        b = self._b(symbol)
        return b.view(b.h, n)

    def lows(self, symbol: str, n: int | None = None) -> np.ndarray:
        b = self._b(symbol)
        return b.view(b.l, n)

    def closes(self, symbol: str, n: int | None = None) -> np.ndarray:
        b = self._b(symbol)
        return b.view(b.c, n)

    def volumes(self, symbol: str, n: int | None = None) -> np.ndarray:
        b = self._b(symbol)
        return b.view(b.v, n)

    def times(self, symbol: str, n: int | None = None) -> np.ndarray:
        b = self._b(symbol)
        return b.view(b.t, n)

    def log(self, msg: str) -> None:
        if len(self._e.logs) < 500:
            self._e.logs.append(f"{self.now:%Y-%m-%d %H:%M} {str(msg)[:300]}")


class Engine:
    def __init__(self, strategy: BaseStrategy, data: dict[str, pd.DataFrame], cfg: BacktestConfig):
        self.s, self.cfg = strategy, cfg
        self.calc = ChargesCalculator(load_config(cfg.charges))
        self.books: dict[str, _Book] = {}
        self.warnings: list[str] = []
        for sym in cfg.symbols:
            df = data.get(sym)
            if df is None or df.empty:
                self.warnings.append(f"{sym}: no data in the selected range, skipped")
                continue
            self.books[sym] = _Book(_clean(df, cfg.start, cfg.end))
        if not self.books:
            raise ValueError("no data for any symbol in the selected range")
        self.cash = float(cfg.capital)
        self.open: dict[str, _Open] = {}
        self.pending: dict[str, list[_Pending]] = {s: [] for s in self.books}
        self.last: dict[str, float] = {}
        self.trades: list[dict[str, Any]] = []
        self.logs: list[str] = []
        self.counters = {"signals": 0, "ignored_signals": 0, "rejected_no_cash": 0, "orders": 0}
        self.ctx = _Context(self)
        self.tf_delta = timedelta(minutes=TF_MINUTES[cfg.timeframe])
        self.lot = max(1, cfg.sizing.lot_size)

    # ------------------------------------------------------------------ helpers
    def mark(self) -> float:
        return self.cash + sum(p.qty * self.last.get(s, p.entry_px) for s, p in self.open.items())

    def _slip(self, px: float, side: Side) -> float:
        d = px * self.cfg.slippage_pct / 100 + self.cfg.slippage_points
        return px + d if side is Side.BUY else max(px - d, 0.01)

    def _size(self, sig: Signal, ref_px: float) -> int:
        if sig.qty:
            return sig.qty
        sz, eq = self.cfg.sizing, self.mark()
        if sz.mode == "fixed_qty":
            q = sz.qty
        elif sz.mode == "lots":
            q = sz.qty * self.lot
        elif sz.mode == "pct_equity":
            q = int(eq * sz.pct / 100 / ref_px)
        else:                                                   # fixed_risk
            if not sig.stop_loss:
                self._warn_once("fixed_risk sizing needs a stop_loss on every entry signal; such signals were ignored")
                return 0
            risk = abs(ref_px - sig.stop_loss)
            q = int(eq * sz.risk_pct / 100 / risk) if risk > 0 else 0
        return (q // self.lot) * self.lot

    def _warn_once(self, w: str) -> None:
        if w not in self.warnings:
            self.warnings.append(w)

    # ------------------------------------------------------------------ order handling
    def _enter(self, sym: str, side: Side, qty: int, px_open: float, ts: datetime, sig: Signal) -> None:
        if self.cfg.max_positions and len(self.open) >= self.cfg.max_positions:
            self.counters["ignored_signals"] += 1
            return
        fill = self._slip(px_open, side)
        if side is Side.BUY:                                    # cannot spend more than the cash we have
            per = fill * 1.003
            if qty * per > self.cash:
                qty = (int(self.cash / per) // self.lot) * self.lot
        elif qty * fill > self.mark():                          # shorts: notional capped at equity (1x)
            qty = (int(self.mark() / fill) // self.lot) * self.lot
        if qty <= 0:
            self.counters["rejected_no_cash"] += 1
            return
        ch = self.calc.order(self.cfg.segment, side, qty, fill)
        signed = qty if side is Side.BUY else -qty
        self.cash -= signed * fill + ch.total
        self.open[sym] = _Open(sym, signed, fill, ts, ch, sig.stop_loss, sig.target, sig.reason or sig.action.value)
        self.counters["orders"] += 1

    def _exit(self, sym: str, px: float, ts: datetime, reason: str, slip: bool = True) -> None:
        p = self.open.pop(sym)
        side = Side.SELL if p.qty > 0 else Side.BUY
        fill = self._slip(px, side) if slip else px
        q = abs(p.qty)
        ch = self.calc.order(self.cfg.segment, side, q, fill)
        self.cash += p.qty * fill - ch.total
        self.counters["orders"] += 1
        gross = p.qty * (fill - p.entry_px)
        charges = p.entry_charges + ch
        lo, hi = min(p.lo, fill), max(p.hi, fill)
        if p.qty > 0:
            mae, mfe = (lo / p.entry_px - 1) * 100, (hi / p.entry_px - 1) * 100
        else:
            mae, mfe = (1 - hi / p.entry_px) * 100, (1 - lo / p.entry_px) * 100
        self.trades.append({
            "symbol": sym, "side": "LONG" if p.qty > 0 else "SHORT", "qty": q,
            "entry_ts": pd.Timestamp(p.entry_ts).isoformat(), "entry_px": round(p.entry_px, 4),
            "exit_ts": pd.Timestamp(ts).isoformat(), "exit_px": round(fill, 4), "exit_reason": reason,
            "entry_reason": p.reason, "stop_loss": p.stop, "target": p.target, "bars_held": p.bars,
            "gross_pnl": round(gross, 2), "charges": round(charges.total, 2), "net_pnl": round(gross - charges.total, 2),
            "return_pct": round((gross - charges.total) / (q * p.entry_px) * 100, 4),
            "mae_pct": round(mae, 4), "mfe_pct": round(mfe, 4),
            "charges_detail": {k: round(v, 2) for k, v in charges.model_dump().items()},
        })

    def _fill_pending(self, sym: str, i: int, ts: datetime) -> None:
        b = self.books[sym]
        for pd_ in self.pending[sym]:
            sig, p = pd_.signal, self.open.get(sym)
            px = b.o[i]
            if sig.action is Action.EXIT:
                if p:
                    self._exit(sym, px, ts, "signal")
                continue
            want_long = sig.action is Action.BUY
            if p and (p.qty > 0) != want_long:                  # opposite side: close it
                self._exit(sym, px, ts, "signal")
            elif p:                                             # same side again: no pyramiding
                self.counters["ignored_signals"] += 1
            elif not want_long and not self.cfg.allow_short:
                self.counters["ignored_signals"] += 1
                self._warn_once(f"SELL signals with no open long were ignored: {self.cfg.segment.value} does not allow shorts")
            elif pd_.qty > 0:
                self._enter(sym, Side.BUY if want_long else Side.SELL, pd_.qty, px, ts, sig)
            else:
                self.counters["ignored_signals"] += 1
        self.pending[sym] = []

    def _check_exits(self, sym: str, i: int, ts: datetime) -> None:
        p = self.open.get(sym)
        if not p:
            return
        b = self.books[sym]
        o, h, l = b.o[i], b.h[i], b.l[i]
        p.bars += 1
        p.lo, p.hi = min(p.lo, l), max(p.hi, h)
        long = p.qty > 0
        st, tg = p.stop, p.target
        # gaps at the open first
        if st is not None and (o <= st if long else o >= st):
            return self._exit(sym, o, ts, "stop_gap")
        if tg is not None and (o >= tg if long else o <= tg):
            return self._exit(sym, o, ts, "target_gap", slip=False)
        hit_s = st is not None and (l <= st if long else h >= st)
        hit_t = tg is not None and (h >= tg if long else l <= tg)
        if hit_s and (not hit_t or self.cfg.stop_first):
            return self._exit(sym, st, ts, "stop")          # type: ignore[arg-type]
        if hit_t:
            return self._exit(sym, tg, ts, "target", slip=False)  # type: ignore[arg-type]

    def _squareoff_due(self, b: _Book, i: int, ts: datetime) -> bool:
        so = self.cfg.squareoff_time
        if so is None:
            return False
        if b.last_of_day[i]:
            return True
        if self.cfg.timeframe is Timeframe.D1:
            return True
        end = (pd.Timestamp(ts) + self.tf_delta).time()
        return end >= so

    # ------------------------------------------------------------------ main loop
    def run(self) -> BacktestResult:
        ev = []
        for sym, b in self.books.items():
            ev.extend((t, sym, i) for i, t in enumerate(b.t))
        order = {s: k for k, s in enumerate(self.books)}
        ev.sort(key=lambda e: (e[0], order[e[1]]))
        groups: list[list[tuple[Any, str, int]]] = []
        for e in ev:
            if groups and groups[-1][0][0] == e[0]:
                groups[-1].append(e)
            else:
                groups.append([e])

        self.s.on_start(self.ctx)                               # type: ignore[arg-type]
        eq_t, eq_v, exposed = [], [], 0
        for g in groups:
            ts = pd.Timestamp(g[0][0]).to_pydatetime()
            for _, sym, i in g:                                 # 1-2: fills and intrabar exits
                self._fill_pending(sym, i, ts)
                self._check_exits(sym, i, ts)
            blocked: set[str] = set()
            for _, sym, i in g:                                 # 3: close prices, square-off
                b = self.books[sym]
                self.last[sym] = b.c[i]
                if self._squareoff_due(b, i, ts):
                    if sym in self.open:
                        self._exit(sym, b.c[i], ts, "squareoff")
                    if self.cfg.timeframe is not Timeframe.D1:
                        blocked.add(sym)                        # no new intraday entries after square-off
            self.ctx.now = ts
            for _, sym, i in g:                                 # 4: the strategy sees the closed bar
                b = self.books[sym]
                b.cur = i
                bar = Bar(symbol=sym, ts=ts, open=b.o[i], high=b.h[i], low=b.l[i], close=b.c[i], volume=b.v[i])
                out = self.s.on_bar(bar, self.ctx) or []        # type: ignore[arg-type]
                if not isinstance(out, list):
                    raise TypeError(f"on_bar must return a list of Signal, got {type(out).__name__}")
                for sig in out:
                    self._queue(sig, sym, blocked, ts)
            if self.cfg.trade_start and ts.date() < self.cfg.trade_start:
                continue
            eq_t.append(ts)
            eq_v.append(self.mark())
            exposed += bool(self.open)
        if not eq_t:
            raise ValueError("no bars on or after trade_start")
        end_ts = eq_t[-1]
        for sym in list(self.open):
            self._exit(sym, self.last[sym], end_ts, "end_of_data")
        if eq_v:
            eq_v[-1] = self.mark()
        self.s.on_end(self.ctx)                                 # type: ignore[arg-type]
        equity = pd.Series(eq_v, index=pd.DatetimeIndex(eq_t), name="equity")
        return BacktestResult(config=self.cfg.model_dump(mode="json"), equity=equity, trades=self.trades,
                              benchmark=self._benchmark(equity.index), exposure_bars=exposed, total_bars=len(eq_t),
                              warnings=self.warnings, logs=self.logs, counters=self.counters)

    def _queue(self, sig: Any, bar_sym: str, blocked: set[str], ts: datetime) -> None:
        if not isinstance(sig, Signal):
            raise TypeError(f"on_bar returned {type(sig).__name__}; return Signal(...) objects")
        sym = sig.symbol.upper()
        if sym not in self.books:
            raise ValueError(f"signal for {sym}, which is not in this backtest's symbols")
        if self.cfg.trade_start and ts.date() < self.cfg.trade_start:
            return                                              # warm-up period
        self.counters["signals"] += 1
        if sig.action is not Action.EXIT and sym in blocked and sym not in self.open:
            self.counters["ignored_signals"] += 1
            return
        if self.books[sym].cur < 0:                              # no closed bar of that symbol yet: no price to size on
            self.counters["ignored_signals"] += 1
            return
        ref = self.books[sym].c[self.books[sym].cur]
        qty = 0 if sig.action is Action.EXIT else self._size(sig, ref)
        self.pending[sym].append(_Pending(sig.model_copy(update={"symbol": sym}), qty, ts))

    def _benchmark(self, idx: pd.DatetimeIndex) -> pd.Series | None:
        """Equal-weight buy & hold of the same symbols (no costs), for reference on the equity chart."""
        cols = {s: pd.Series(b.c, index=pd.DatetimeIndex(b.t)) for s, b in self.books.items()}
        df = pd.DataFrame(cols).reindex(idx).ffill()
        if df.empty:
            return None
        rel = (df / df.bfill().iloc[0]).mean(axis=1)
        return rel * self.cfg.capital


def _clean(df: pd.DataFrame, start: date | None, end: date | None) -> pd.DataFrame:
    need = {"open", "high", "low", "close"}
    cols = {c.lower(): c for c in df.columns}
    if not need <= set(cols):
        raise ValueError(f"data needs columns {sorted(need)} (+ volume)")
    d = df.rename(columns={v: k for k, v in cols.items()})[[c for c in ("open", "high", "low", "close", "volume") if c in cols]].copy()
    if "volume" not in d:
        d["volume"] = 0.0
    if not isinstance(d.index, pd.DatetimeIndex):
        raise ValueError("data index must be a DatetimeIndex")
    d = d[~d.index.duplicated(keep="last")].sort_index().dropna(subset=["open", "high", "low", "close"])
    if start:
        d = d[d.index.date >= start]
    if end:
        d = d[d.index.date <= end]
    return d


def run_backtest(strategy: BaseStrategy, data: dict[str, pd.DataFrame], cfg: BacktestConfig) -> BacktestResult:
    return Engine(strategy, data, cfg).run()
