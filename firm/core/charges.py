"""Per-order Indian trading charges: brokerage, STT/CTT, exchange transaction, SEBI fee, stamp duty, GST, DP.

Charges are computed per fill (one side of a round trip), the way a contract note does it. All rates come from
`charges.yaml` and can be overridden per backtest run."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from .models import Segment, Side

DEFAULTS_FILE = Path(__file__).with_name("charges.yaml")


class SideRates(BaseModel):
    buy: float = Field(default=0.0, ge=0)
    sell: float = Field(default=0.0, ge=0)

    def for_side(self, side: Side) -> float:
        return self.buy if side is Side.BUY else self.sell


class SegmentRates(BaseModel):
    brokerage_pct: float = Field(ge=0)
    brokerage_max_rs: float = Field(ge=0)
    stt: SideRates
    exchange_txn: float = Field(ge=0)
    stamp: SideRates
    dp_charge_rs: float = Field(default=0.0, ge=0)


class ChargesConfig(BaseModel):
    version: str = "custom"
    effective_from: str | None = None
    gst_pct: float = Field(default=18.0, ge=0)
    sebi_fee: float = Field(default=0.000001, ge=0)
    segments: dict[Segment, SegmentRates]


class ChargeBreakdown(BaseModel):
    brokerage: float = 0.0
    stt: float = 0.0
    exchange_txn: float = 0.0
    sebi: float = 0.0
    stamp: float = 0.0
    dp: float = 0.0
    gst: float = 0.0

    @property
    def total(self) -> float:
        return self.brokerage + self.stt + self.exchange_txn + self.sebi + self.stamp + self.dp + self.gst

    def __add__(self, o: ChargeBreakdown) -> ChargeBreakdown:
        return ChargeBreakdown(**{k: getattr(self, k) + getattr(o, k) for k in type(self).model_fields})


@lru_cache(maxsize=1)
def default_config() -> ChargesConfig:
    return ChargesConfig.model_validate(yaml.safe_load(DEFAULTS_FILE.read_text()))


def load_config(override: dict[str, Any] | None = None) -> ChargesConfig:
    """Defaults deep-merged with a (partial) override from the UI."""
    base = default_config().model_dump(mode="json")
    if override:
        _merge(base, override)
    return ChargesConfig.model_validate(base)


def _merge(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        else:
            dst[k] = v


class ChargesCalculator:
    def __init__(self, config: ChargesConfig | None = None):
        self.config = config or default_config()

    def order(self, segment: Segment, side: Side, qty: float, price: float) -> ChargeBreakdown:
        """Charges for one executed order of `qty` at `price` (for options, `price` is the premium)."""
        if qty <= 0 or price <= 0:
            return ChargeBreakdown()
        r = self.config.segments[segment]
        turnover = qty * price
        brokerage = min(turnover * r.brokerage_pct, r.brokerage_max_rs)
        stt = turnover * r.stt.for_side(side)
        txn = turnover * r.exchange_txn
        sebi = turnover * self.config.sebi_fee
        stamp = turnover * r.stamp.for_side(side)
        dp = r.dp_charge_rs if side is Side.SELL else 0.0
        gst = (brokerage + txn + sebi + dp) * self.config.gst_pct / 100
        return ChargeBreakdown(brokerage=brokerage, stt=stt, exchange_txn=txn, sebi=sebi, stamp=stamp, dp=dp, gst=gst)

    def round_trip(self, segment: Segment, qty: float, entry: float, exit_: float, long: bool = True) -> ChargeBreakdown:
        first, second = (Side.BUY, Side.SELL) if long else (Side.SELL, Side.BUY)
        return self.order(segment, first, qty, entry) + self.order(segment, second, qty, exit_)
