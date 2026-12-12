"""Indicators for strategy authors. Plain numpy, causal (value at i uses data up to i only).
The math matches Market Lab's `lab.features` (Wilder RMA for RSI/ATR, standard EMA)."""
from __future__ import annotations

import numpy as np

from lab.features import ema as _ema
from lab.features import rma as _rma


def ema(x: np.ndarray, n: int) -> np.ndarray:
    return np.asarray(_ema(np.asarray(x, float), n), float)


def sma(x: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(x, float)
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        c = np.cumsum(np.insert(x, 0, 0.0))
        out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def rma(x: np.ndarray, n: int) -> np.ndarray:
    return np.asarray(_rma(np.asarray(x, float), n), float)


def rsi(close: np.ndarray, n: int = 14) -> np.ndarray:
    c = np.asarray(close, float)
    if len(c) < 2:
        return np.full(len(c), np.nan)
    d = np.diff(c, prepend=c[0])
    up, dn = rma(np.maximum(d, 0), n), rma(np.maximum(-d, 0), n)
    out = 100 - 100 / (1 + up / np.maximum(dn, 1e-12))
    out[: n] = np.nan                                   # warm-up
    return out


def atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, n: int = 14) -> np.ndarray:
    h, l, c = (np.asarray(a, float) for a in (high, low, close))
    if not len(c):
        return np.array([])
    pc = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    return rma(tr, n)


def crossed_above(a: np.ndarray, b: np.ndarray | float) -> bool:
    """True if `a` crossed above `b` on the LAST bar."""
    a = np.asarray(a, float)
    bb = np.broadcast_to(np.asarray(b, float), a.shape)
    return len(a) >= 2 and bool(a[-1] > bb[-1] and a[-2] <= bb[-2])


def crossed_below(a: np.ndarray, b: np.ndarray | float) -> bool:
    a = np.asarray(a, float)
    bb = np.broadcast_to(np.asarray(b, float), a.shape)
    return len(a) >= 2 and bool(a[-1] < bb[-1] and a[-2] >= bb[-2])
