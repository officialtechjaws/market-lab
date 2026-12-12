"""The strategy interface. Write a class named `Strategy` that subclasses `BaseStrategy`:

    from firm.strategy.base import BaseStrategy, Signal, Action

    class Strategy(BaseStrategy):
        params = {"fast": 9, "slow": 21}

        def on_bar(self, bar, ctx):
            closes = ctx.closes(bar.symbol)          # closed bars only, oldest first, up to and including `bar`
            ...
            return [Signal(symbol=bar.symbol, action=Action.BUY, stop_loss=..., target=...)]

Rules the engine enforces (you cannot break them from inside a strategy):
* `on_bar` runs after `bar` has CLOSED; it only ever sees bars up to and including it.
* Any signal is filled at the NEXT bar's open (+ slippage), never at the bar you saw.
* stop_loss / target are checked from the fill bar onward; a gap through the stop fills at the open, and if a bar
  touches both, the stop is assumed to have been hit first.
The same class runs unchanged in the live strategy agents (Phase 3)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar, Protocol

import numpy as np

from firm.core.models import Action, Bar, Segment, Signal

__all__ = ["BaseStrategy", "StrategyContext", "Position", "Signal", "Action", "Bar"]


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: int = 0              # > 0 long, < 0 short, 0 flat
    avg_price: float = 0.0
    stop_loss: float | None = None
    target: float | None = None
    entry_ts: datetime | None = None

    @property
    def is_flat(self) -> bool:
        return self.qty == 0

    @property
    def is_long(self) -> bool:
        return self.qty > 0

    @property
    def is_short(self) -> bool:
        return self.qty < 0


class StrategyContext(Protocol):
    """What a strategy may read. Implemented by the backtester and (Phase 3) by the live strategy agent."""
    now: datetime
    segment: Segment

    def position(self, symbol: str) -> Position: ...
    def cash(self) -> float: ...
    def equity(self) -> float: ...
    def symbols(self) -> list[str]: ...
    def bars_seen(self, symbol: str) -> int: ...
    def opens(self, symbol: str, n: int | None = None) -> np.ndarray: ...
    def highs(self, symbol: str, n: int | None = None) -> np.ndarray: ...
    def lows(self, symbol: str, n: int | None = None) -> np.ndarray: ...
    def closes(self, symbol: str, n: int | None = None) -> np.ndarray: ...
    def volumes(self, symbol: str, n: int | None = None) -> np.ndarray: ...
    def times(self, symbol: str, n: int | None = None) -> np.ndarray: ...
    def log(self, msg: str) -> None: ...


class BaseStrategy:
    """Subclass this. `params` holds defaults; values passed at run time override them (and are what grid search
    varies). Keep any per-symbol state on `self`; one instance runs over all symbols of a backtest."""
    name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    params: dict[str, Any] = {}
    param_grid: ClassVar[dict[str, list[Any]]] = {}     # optional: suggested values for grid search

    def __init__(self, params: dict[str, Any] | None = None):
        merged = dict(type(self).params)
        unknown = set(params or {}) - set(merged)
        if unknown:
            raise ValueError(f"unknown parameter(s): {', '.join(sorted(unknown))}; known: {', '.join(merged) or 'none'}")
        merged.update(params or {})
        self.params = merged

    def on_start(self, ctx: StrategyContext) -> None:   # noqa: B027 - optional hook
        """Called once before the first bar."""

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        raise NotImplementedError("implement on_bar(self, bar, ctx) -> list[Signal]")

    def on_end(self, ctx: StrategyContext) -> None:     # noqa: B027 - optional hook
        """Called once after the last bar."""
