"""
Multi-timeframe candle loader for the strategy modal price chart.

Sources from repo's existing parquet cache at order_flow_engine/data/raw/.
Native timeframes for ES: 1d, 1h, 15m, 5m. Other timeframes derive by
resampling. Index is normalized to America/New_York and returned as UNIX
seconds (UTC epoch) so the chart's NY-time formatter can render correctly.

Result schema:
    {
      instrument, timeframe, tz: "America/New_York",
      source: "native:5m" | "resampled:from-5m" | "unavailable",
      bars: [{ time, open, high, low, close, volume }, ...],
      warnings: [...],
    }
"""

from __future__ import annotations

import os
from datetime import timedelta

import pandas as pd

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_RAW       = os.path.join(_REPO_ROOT, "order_flow_engine/data/raw")
_PROCESSED = os.path.join(_REPO_ROOT, "order_flow_engine/data/processed")
_NY        = "America/New_York"

# Available native timeframes per instrument (parquet file suffixes).
# ES 1m sourced from front-month live feed (ESM6_1m_live) in processed dir.
_NATIVE: dict[str, set[str]] = {
    "ES":   {"1d", "1h", "5m", "15m", "1m"},
    "SPY":  {"1d", "1h", "5m", "15m", "1m"},
    "ESM6": {"1d", "1h", "5m", "15m", "1m"},
    "on":   {"1d", "1h", "5m", "15m"},
    "txn":  {"1d", "1h", "5m", "15m"},
}

# Special-cased paths — instrument+tf pairs that don't follow the standard
# raw/<INST>_<TF>.parquet convention.
_SPECIAL_PATHS: dict[tuple[str, str], str] = {
    ("ES",   "1m"): os.path.join(_PROCESSED, "ESM6_1m_live.parquet"),
    ("ESM6", "1m"): os.path.join(_PROCESSED, "ESM6_1m_live.parquet"),
}

# Resample rule per pandas: 1Min, 5Min, 10Min, 15Min, 30Min, 1H, 4H, 1D
_PD_RULE: dict[str, str] = {
    "1m":  "1min",
    "5m":  "5min",
    "10m": "10min",
    "15m": "15min",
    "30m": "30min",
    "1h":  "1h",
    "4h":  "4h",
    "1d":  "1D",
}

# Default lookback when the client omits lookback_days.
_DEFAULT_LOOKBACK: dict[str, int] = {
    "1m":  2,
    "5m":  45,
    "10m": 60,
    "15m": 90,
    "30m": 120,
    "1h":  180,
    "4h":  365,
    "1d":  1825,
}

# Hard cap applied even when the UI sends a large backtest lookback (e.g. 365d).
# Keeps intraday chart payloads fast; use 1D for full backtest history.
_CHART_LOOKBACK_CAP: dict[str, int] = _DEFAULT_LOOKBACK.copy()

# Absolute bar ceiling — tail slice if resampling/synthesis still overshoots.
_MAX_BARS = 4000
# Per-TF override for high-density intraday frames. Halves payload + render
# cost on TF switch without losing the typical inspection window.
_MAX_BARS_TF: dict[str, int] = {
    "15m": 2000,
    "30m": 2000,
}

# Strategy for deriving non-native timeframes (lowest-cost native source).
_DERIVE_FROM: dict[str, str] = {
    "10m": "5m",
    "30m": "15m",
    "4h":  "1h",
}


def _instrument_key(inst: str) -> str:
    from carver import data as carver_data
    return carver_data._resolve_key(inst) or inst.upper()


def _raw_path(inst_key: str, tf: str) -> str:
    if (inst_key, tf) in _SPECIAL_PATHS:
        return _SPECIAL_PATHS[(inst_key, tf)]
    suffix = "ES_F" if inst_key == "ES" else inst_key
    return os.path.join(_RAW, f"{suffix}_{tf}.parquet")


def _hourly_to_intraday(hourly: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Expand 1h OHLC onto a finer grid (flat forward-fill) for chart continuity."""
    rule = _PD_RULE.get(tf)
    if rule is None or hourly is None or hourly.empty:
        return hourly
    idx = hourly.index
    if getattr(idx, "tz", None) is None:
        idx = idx.tz_localize("UTC")
    start, end = idx.min(), idx.max()
    grid = pd.date_range(start, end, freq=rule, tz=idx.tz)
    out = hourly.reindex(grid, method="ffill")
    return out.dropna(how="any")


def _extend_intraday_from_hourly(df: pd.DataFrame, inst_key: str, tf: str,
                                 cutoff: pd.Timestamp,
                                 warnings: list[str]) -> pd.DataFrame:
    """
    Native 5m/15m files may be shorter than 1h/1d history. Prepend synthetic
    bars from 1h so intraday charts cover the backtest lookback window.
    """
    if tf not in {"5m", "10m", "15m", "30m"} or df is None or df.empty:
        return df
    if df.index.min() <= cutoff + pd.Timedelta(days=1):
        return df

    hourly = _read_native(inst_key, "1h")
    if hourly is None or hourly.empty:
        warnings.append(
            f"{tf} history starts {df.index.min():%Y-%m-%d} — no older intraday data")
        return df

    gap_end = df.index.min()
    older = hourly.loc[(hourly.index >= cutoff) & (hourly.index < gap_end)]
    if older.empty:
        return df

    if tf in {"5m", "15m"}:
        synth = _hourly_to_intraday(older, tf)
    elif tf == "10m":
        synth = _hourly_to_intraday(older, "5m")
        synth = _resample(synth, _PD_RULE["10m"]) if not synth.empty else synth
    else:  # 30m
        synth = _hourly_to_intraday(older, "15m")
        synth = _resample(synth, _PD_RULE["30m"]) if not synth.empty else synth

    if synth is None or synth.empty:
        return df

    combined = pd.concat([synth, df]).sort_index()
    combined = combined[~combined.index.duplicated(keep="last")]
    warnings.append(
        f"{tf} native from {df.index.min():%Y-%m-%d}; "
        f"older bars synthesized from 1h through {gap_end:%Y-%m-%d}")
    return combined


def _read_native(inst_key: str, tf: str) -> pd.DataFrame | None:
    path = _raw_path(inst_key, tf)
    if not os.path.exists(path):
        return None
    df = pd.read_parquet(path)
    df = df.rename(columns={c: c.lower() for c in df.columns})
    keep = [c for c in ("open", "high", "low", "close", "volume") if c in df.columns]
    df = df[keep].copy()
    idx = pd.to_datetime(df.index)
    if getattr(idx, "tz", None) is None:
        idx = idx.tz_localize("UTC")
    df.index = idx.tz_convert(_NY)
    df = df.sort_index()
    df = df[~df.index.duplicated(keep="last")]
    return df


def _resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
    if "volume" in df.columns:
        agg["volume"] = "sum"
    out = df.resample(rule, label="left", closed="left").agg(agg).dropna(how="any")
    return out


def _to_bars(df: pd.DataFrame, intraday: bool) -> list[dict]:
    """Convert DataFrame to Lightweight-Charts bar list.

    Intraday: time = UNIX seconds (UTC). Chart formats display in NY tz.
    Daily:    time = 'YYYY-MM-DD' string (BusinessDay).
    """
    if df is None or df.empty:
        return []

    idx = df.index
    if intraday:
        ts = idx
        if getattr(ts, "tz", None) is None:
            ts = ts.tz_localize("UTC")
        utc = ts.tz_convert("UTC")
        times = [int(t.timestamp()) for t in utc]
    else:
        times = pd.DatetimeIndex(idx).strftime("%Y-%m-%d").tolist()

    opens = df["open"].astype(float).tolist()
    highs = df["high"].astype(float).tolist()
    lows = df["low"].astype(float).tolist()
    closes = df["close"].astype(float).tolist()
    if "volume" in df.columns:
        volumes = df["volume"].fillna(0).astype(float).tolist()
    else:
        volumes = [0.0] * len(df)

    return [
        {
            "time": t,
            "open": o,
            "high": h,
            "low": lo,
            "close": c,
            "volume": v,
        }
        for t, o, h, lo, c, v in zip(times, opens, highs, lows, closes, volumes)
    ]


def load_candles(instrument: str,
                 timeframe: str,
                 lookback_days: int | None = None) -> dict:
    """Return chart-ready bars + meta for `instrument` at `timeframe`."""
    tf = timeframe.lower()
    if tf not in _PD_RULE:
        return {"instrument": instrument, "timeframe": tf, "tz": _NY,
                "source": "unsupported", "bars": [],
                "warnings": [f"unknown timeframe '{tf}'"]}

    inst_key = _instrument_key(instrument)
    requested = lookback_days or _DEFAULT_LOOKBACK[tf]
    cap = _CHART_LOOKBACK_CAP.get(tf, requested)
    lookback = min(requested, cap)
    warnings: list[str] = []
    if lookback < requested:
        warnings.append(
            f"chart lookback capped at {lookback}d for {tf} "
            f"(requested {requested}d — use 1D for full backtest window)")

    # Choose source
    native_for_inst = _NATIVE.get(inst_key, set())
    if tf in native_for_inst:
        df = _read_native(inst_key, tf)
        source = f"native:{tf}"
    elif tf in _DERIVE_FROM and _DERIVE_FROM[tf] in native_for_inst:
        base_tf = _DERIVE_FROM[tf]
        base = _read_native(inst_key, base_tf)
        if base is None:
            return {"instrument": instrument, "timeframe": tf, "tz": _NY,
                    "source": "unavailable", "bars": [],
                    "warnings": [f"need {base_tf} data to derive {tf}"]}
        cutoff_pre = base.index.max() - timedelta(days=lookback)
        base = _extend_intraday_from_hourly(base, inst_key, base_tf,
                                            cutoff_pre, warnings)
        df = _resample(base, _PD_RULE[tf])
        source = f"resampled:from-{base_tf}"
        warnings.append(f"{tf} resampled from {base_tf} bars")
    else:
        return {"instrument": instrument, "timeframe": tf, "tz": _NY,
                "source": "unavailable", "bars": [],
                "warnings": [f"no {tf} data available for {inst_key} — "
                             f"native timeframes: {sorted(native_for_inst) or 'none'}"]}

    if df is None or df.empty:
        return {"instrument": instrument, "timeframe": tf, "tz": _NY,
                "source": source, "bars": [],
                "warnings": warnings + ["no bars after load"]}

    cutoff = df.index.max() - timedelta(days=lookback)
    df = _extend_intraday_from_hourly(df, inst_key, tf, cutoff, warnings)
    df = df.loc[df.index >= cutoff].copy()
    max_bars = _MAX_BARS_TF.get(tf, _MAX_BARS)
    if len(df) > max_bars:
        df = df.iloc[-max_bars:].copy()
        warnings.append(f"showing last {max_bars} bars for chart performance")

    intraday = tf != "1d"
    bars = _to_bars(df, intraday=intraday)
    gaps = detect_gaps(df, tf)
    gap_summary = summarize_gaps(gaps)
    return {
        "instrument":   instrument,
        "timeframe":    tf,
        "tz":           _NY,
        "source":       source,
        "intraday":     intraday,
        "bars":         bars,
        "warnings":     warnings,
        "start":        bars[0]["time"]  if bars else None,
        "end":          bars[-1]["time"] if bars else None,
        "n_bars":           len(bars),
        "lookback_days":    lookback,
        "lookback_requested": requested,
        "gaps":             gaps,
        "gap_summary":      gap_summary,
    }


SUPPORTED_TIMEFRAMES = ["1m", "5m", "10m", "15m", "30m", "1h", "4h", "1d"]


# Expected bar interval per timeframe (minutes).
_TF_MINUTES: dict[str, int] = {
    "1m": 1, "5m": 5, "10m": 10, "15m": 15, "30m": 30,
    "1h": 60, "4h": 240, "1d": 1440,
}


def detect_gaps(df: pd.DataFrame, timeframe: str) -> list[dict]:
    """
    Classify gaps between consecutive bars.
    Returns list sorted by gap size descending, capped at 30 entries.

    Classifications:
      normal_weekend       — Fri 16:00 ET → Sun 18:00 ET (CME ES session close)
      normal_holiday       — extended Fri→Mon/Tues for major US holidays
      normal_daily_break   — daily 17:00-18:00 ET settlement break (~1h)
      suspicious_missing_data — anything else > 1.5× expected interval
    """
    if df is None or df.empty or len(df) < 2:
        return []
    tf_min = _TF_MINUTES.get(timeframe, 1)
    expected = pd.Timedelta(minutes=tf_min)
    threshold = expected * 1.5

    idx = df.index
    diffs = idx.to_series().diff().iloc[1:]
    out: list[dict] = []
    for i in range(1, len(idx)):
        gap = diffs.iloc[i - 1]
        if gap <= threshold:
            continue
        prev_ts = idx[i - 1]
        next_ts = idx[i]
        gap_hours = gap.total_seconds() / 3600.0

        # Classification
        prev_dow = prev_ts.dayofweek   # 0=Mon, 4=Fri, 5=Sat, 6=Sun
        prev_hour = prev_ts.hour
        cls = "suspicious_missing_data"
        if tf_min >= 60 and 1.0 <= gap_hours <= 2.0 and prev_hour in (16, 17):
            cls = "normal_daily_break"
        elif (40.0 <= gap_hours <= 60.0
              and prev_dow == 4 and prev_hour >= 15):
            cls = "normal_weekend"
        elif gap_hours > 60.0 and prev_dow in (3, 4):
            cls = "normal_holiday"     # Fri/Thu close with long extension
        elif gap_hours > 24.0 and prev_dow in (2, 3, 4):
            cls = "normal_holiday"     # mid-week holiday closure
        elif tf_min < 60 and 0.5 <= gap_hours <= 1.5:
            cls = "normal_daily_break"

        out.append({
            "prev":           prev_ts.strftime("%Y-%m-%d %H:%M %Z").strip(),
            "next":           next_ts.strftime("%Y-%m-%d %H:%M %Z").strip(),
            "gap_hours":      round(gap_hours, 2),
            "expected_min":   tf_min,
            "classification": cls,
        })
    # Largest gaps first, cap result list
    out.sort(key=lambda x: x["gap_hours"], reverse=True)
    return out[:30]


def summarize_gaps(gaps: list[dict]) -> dict:
    """Counts per classification."""
    summary = {"normal_weekend": 0, "normal_holiday": 0,
               "normal_daily_break": 0, "suspicious_missing_data": 0}
    for g in gaps:
        cls = g["classification"]
        summary[cls] = summary.get(cls, 0) + 1
    summary["total"] = len(gaps)
    return summary
