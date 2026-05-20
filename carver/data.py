"""
Market-data adapter for the Carver strategy pager.

Daily-bar universe sourced from repo's existing parquet cache at
  order_flow_engine/data/raw/<sym>_1d.parquet

Supported instruments:
  ES   — S&P 500 continuous (back-adjusted)
  SPY  — S&P 500 ETF
  on   — secondary equity series (used as cross-sectional peer)
  txn  — secondary equity series (used as cross-sectional peer)
  ESM6 — front-month ES contract (June 2026) — used for calendar pair vs ES

Returns OHLCV DataFrame indexed by tz-naive ascending dates.
load(sym) → BarSet | None.  load_universe([...]) → dict[str, BarSet].
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta

import pandas as pd

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_RAW = os.path.join(_REPO_ROOT, "order_flow_engine/data/raw")

# Primary universe for cross-sectional + relative-value math.
UNIVERSE: tuple[str, ...] = ("ES", "SPY", "on", "txn")

_DATA_PATHS: dict[str, str] = {
    "ES":   os.path.join(_RAW, "ES_F_1d.parquet"),
    "ES_F": os.path.join(_RAW, "ES_F_1d.parquet"),
    "SPY":  os.path.join(_RAW, "SPY_1d.parquet"),
    "on":   os.path.join(_RAW, "on_1d.parquet"),
    "txn":  os.path.join(_RAW, "txn_1d.parquet"),
    "ESM6": os.path.join(_RAW, "ESM6_1d.parquet"),
}


@dataclass
class BarSet:
    instrument: str
    df:         pd.DataFrame   # cols lower: open high low close volume
    source:     str

    @property
    def start(self):  return self.df.index.min() if not self.df.empty else None
    @property
    def end(self):    return self.df.index.max() if not self.df.empty else None
    @property
    def n(self):      return len(self.df)


def _read_parquet(path: str, lookback_days: int) -> pd.DataFrame:
    df = pd.read_parquet(path)
    df = df.rename(columns={c: c.lower() for c in df.columns})
    keep = ["open", "high", "low", "close", "volume"]
    df = df[[c for c in keep if c in df.columns]].copy()
    idx = pd.to_datetime(df.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    df.index = idx
    df = df.sort_index()
    df = df[~df.index.duplicated(keep="last")]
    if df.empty:
        return df
    cutoff = df.index.max() - timedelta(days=lookback_days)
    return df.loc[df.index >= cutoff].copy()


def load(instrument: str, lookback_days: int = 365) -> BarSet | None:
    """Load a single instrument."""
    key = instrument.upper() if instrument.upper() in {"ES", "ES_F", "SPY", "ESM6"} \
          else instrument
    path = _DATA_PATHS.get(key) or _DATA_PATHS.get(instrument)
    if not path or not os.path.exists(path):
        return None
    df = _read_parquet(path, lookback_days)
    return BarSet(instrument, df, "parquet")


def load_universe(symbols: list[str] | tuple[str, ...] | None = None,
                  lookback_days: int = 365) -> dict[str, BarSet]:
    """
    Load multiple instruments. Missing ones are simply omitted from the dict —
    caller must check whether the result has enough peers.
    """
    syms = list(symbols) if symbols else list(UNIVERSE)
    out: dict[str, BarSet] = {}
    for s in syms:
        bs = load(s, lookback_days=lookback_days)
        if bs is not None and bs.n > 0:
            out[s] = bs
    return out


def aligned_closes(universe: dict[str, BarSet]) -> pd.DataFrame:
    """Wide DataFrame of close prices indexed by date, columns=instrument."""
    series = {sym: bs.df["close"] for sym, bs in universe.items()}
    return pd.DataFrame(series).dropna(how="all").sort_index()
