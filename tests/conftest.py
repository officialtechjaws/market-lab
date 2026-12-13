from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def bars(rows, start="2024-01-01 09:15", freq="D") -> pd.DataFrame:
    """rows: list of (open, high, low, close) or close floats."""
    rows = [(r, r, r, r) if isinstance(r, (int, float)) else r for r in rows]
    idx = pd.date_range(start, periods=len(rows), freq=freq, tz="Asia/Kolkata")
    o, h, l, c = zip(*rows, strict=True)
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1000.0}, index=idx)


def walk(n=300, seed=1, start="2022-01-03 09:15", freq="B") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.015, n)))
    o = np.concatenate([[100], c[:-1]]) * (1 + rng.normal(0, 0.003, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.006, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.006, n)))
    idx = pd.date_range(start, periods=n, freq=freq, tz="Asia/Kolkata")
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1e5}, index=idx)


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    from firm.data import providers as P
    monkeypatch.setattr(P, "DATA_DIR", tmp_path)
    monkeypatch.setattr(P, "PARQUET", tmp_path / "parquet")
    return tmp_path


os.environ.setdefault("FIRM_DATA_DIR", str(ROOT / "data"))
