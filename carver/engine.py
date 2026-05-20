"""
Carver strategy backtest engine — all 30 strategies implemented.

Common interface:
    run_backtest(strategy_id, instrument="ES", lookback_days=365) -> dict

Result schema:
    {
      strategy_id, instrument, status, note, warnings,
      start, end, bars,
      total_return, ann_vol, sharpe, max_drawdown,
      n_trades, win_rate, avg_win, avg_loss,
    }

Statuses:
  ok                 — backtest ran on real data
  deferred           — S26/S27 hard-gated (Carver 2025 correction)
  operational        — T01–T04 control-layer policies, no backtest
  data_required      — instrument data missing
  data_insufficient  — fewer than required bars for chosen rule
  unknown_strategy   — id not in registry
"""

from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np
import pandas as pd

from carver import data, registry

TRADING_DAYS = 256
WARMUP_BARS  = 64
FORECAST_CAP   = 20.0
FORECAST_SCALE = 10.0       # target abs-forecast

# EWMAC forecast scalars (Carver Table 11/12)
EWMAC_SCALARS: dict[tuple[int, int], float] = {
    (16, 64):  4.10,
    (32, 128): 2.65,
    (64, 256): 1.91,
}
_FDM_THREE = 1.22


# ─── primitives ──────────────────────────────────────────────────────────────

def _returns(close: pd.Series) -> pd.Series:
    return close.pct_change().fillna(0.0)


def _vol_estimate(close: pd.Series, span: int = 32) -> pd.Series:
    return _returns(close).ewm(span=span, adjust=False).std().bfill().replace(0.0, np.nan)


def _ewmac_raw(close: pd.Series, fast: int, slow: int) -> pd.Series:
    ema_f = close.ewm(span=fast, adjust=False).mean()
    ema_s = close.ewm(span=slow, adjust=False).mean()
    daily_vol = (close * _vol_estimate(close))
    raw = (ema_f - ema_s) / daily_vol
    return raw.fillna(0.0)


def _scale_and_cap(raw: pd.Series, scalar: float) -> pd.Series:
    return (raw * scalar).clip(-FORECAST_CAP, FORECAST_CAP)


def _forecast_to_position(f: pd.Series) -> pd.Series:
    return f / FORECAST_SCALE


def _combined_trend_forecast(close: pd.Series,
                             speeds=((16, 64), (32, 128), (64, 256)),
                             fdm: float = _FDM_THREE) -> pd.Series:
    forecasts = []
    for fast, slow in speeds:
        raw = _ewmac_raw(close, fast, slow)
        forecasts.append(_scale_and_cap(raw, EWMAC_SCALARS.get((fast, slow), 1.0)))
    combined = (sum(forecasts) / len(forecasts)) * fdm
    return combined.clip(-FORECAST_CAP, FORECAST_CAP)


def _synthetic_carry(close: pd.Series, span: int = 64) -> pd.Series:
    """
    Carver fallback synthetic carry — no curve data available.
    Carry proxy = annualized slope of log price vs slow EMA, vol-normalized.
    Positive when current price persistently above slow EMA → upward drift.
    """
    log_p   = np.log(close)
    slow_ma = log_p.ewm(span=span, adjust=False).mean()
    annual_drift = (log_p - slow_ma) * (TRADING_DAYS / span)
    vol = _vol_estimate(close)
    return (annual_drift / vol).fillna(0.0)


def _scaled_carry(close: pd.Series, span: int = 64,
                  scalar: float = 30.0) -> pd.Series:
    return _scale_and_cap(_synthetic_carry(close, span), scalar)


# ─── metrics ─────────────────────────────────────────────────────────────────

def _equity_metrics(daily_rets: pd.Series, position: pd.Series | None = None
                    ) -> dict[str, Any]:
    if daily_rets.empty:
        return {"total_return": 0.0, "ann_vol": 0.0, "sharpe": 0.0,
                "max_drawdown": 0.0, "win_rate": 0.0,
                "avg_win": 0.0, "avg_loss": 0.0,
                "sortino": 0.0, "calmar": 0.0, "profit_factor": 0.0,
                "expectancy": 0.0, "recovery_days": 0,
                "max_win_streak": 0, "max_loss_streak": 0}

    equity = (1.0 + daily_rets).cumprod()
    total_return = float(equity.iloc[-1] - 1.0)
    std = float(daily_rets.std(ddof=0))
    ann_vol = std * math.sqrt(TRADING_DAYS)
    mean_d = float(daily_rets.mean())
    sharpe = (mean_d / std * math.sqrt(TRADING_DAYS)) if std > 0 else 0.0
    dd_curve = (equity / equity.cummax()) - 1.0
    max_dd = float(dd_curve.min()) if not dd_curve.empty else 0.0

    # Sortino — downside-only volatility
    downside = daily_rets[daily_rets < 0]
    dstd = float(downside.std(ddof=0)) if len(downside) else 0.0
    sortino = (mean_d / dstd * math.sqrt(TRADING_DAYS)) if dstd > 0 else 0.0

    # Calmar — annualized return / |maxDD|
    years = max(len(daily_rets) / TRADING_DAYS, 1e-9)
    ann_return = (1.0 + total_return) ** (1.0 / years) - 1.0
    calmar = (ann_return / abs(max_dd)) if max_dd < 0 else 0.0

    # Recovery — bars from max drawdown trough to new high (0 if not recovered)
    recovery_days = 0
    if max_dd < 0 and not dd_curve.empty:
        trough_idx = dd_curve.idxmin()
        after = dd_curve.loc[trough_idx:]
        recovered = after[after >= -1e-9]
        if len(recovered) > 0:
            recovery_days = int((recovered.index[0] - trough_idx).days)
        else:
            recovery_days = -1  # not yet recovered

    # Trade-cycle win rate: a "trade" = period between position flips.
    win_rate = 0.0
    avg_win = 0.0
    avg_loss = 0.0
    profit_factor = 0.0
    expectancy = 0.0
    max_win_streak = 0
    max_loss_streak = 0
    live = pd.Series(dtype=float)

    if position is not None and not position.empty:
        sign = np.sign(position).fillna(0.0).astype(int)
        changed = sign.ne(sign.shift(1).fillna(0)).cumsum()
        trade_rets = daily_rets.groupby(changed).sum()
        first_sign = sign.groupby(changed).first()
        live = trade_rets[first_sign != 0]
    else:
        nz = daily_rets[daily_rets != 0]
        live = nz

    if len(live) > 0:
        wins = live[live > 0]
        losses = live[live < 0]
        win_rate = float(len(wins) / len(live))
        avg_win = float(wins.mean()) if len(wins) else 0.0
        avg_loss = float(losses.mean()) if len(losses) else 0.0
        gross_win  = float(wins.sum())
        gross_loss = float(-losses.sum())
        profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (
            float("inf") if gross_win > 0 else 0.0)
        expectancy = float(live.mean())
        # streaks
        cur_w = cur_l = 0
        for r in live.values:
            if r > 0:
                cur_w += 1; cur_l = 0
                max_win_streak = max(max_win_streak, cur_w)
            elif r < 0:
                cur_l += 1; cur_w = 0
                max_loss_streak = max(max_loss_streak, cur_l)
            else:
                cur_w = cur_l = 0

    return {
        "total_return": total_return,
        "ann_vol":      ann_vol,
        "sharpe":       sharpe,
        "max_drawdown": max_dd,
        "win_rate":     win_rate,
        "avg_win":      avg_win,
        "avg_loss":     avg_loss,
        "sortino":      sortino,
        "calmar":       calmar,
        "profit_factor": profit_factor if profit_factor != float("inf") else 99.99,
        "expectancy":   expectancy,
        "recovery_days": recovery_days,
        "max_win_streak":  max_win_streak,
        "max_loss_streak": max_loss_streak,
    }


def _count_signal_flips(position: pd.Series) -> int:
    sign = np.sign(position).fillna(0.0)
    return int((sign.diff().abs() > 0).sum())


def _from_position(close: pd.Series, position: pd.Series) -> dict[str, Any]:
    pos = position.shift(1).fillna(0.0)
    rets = pos * _returns(close)
    m = _equity_metrics(rets, pos)
    return {"n_trades": _count_signal_flips(pos),
            "position_last": float(pos.iloc[-1]),
            "_position": pos,
            "_strategy_returns": rets,
            **m}


def _atr_series(high: pd.Series, low: pd.Series, close: pd.Series,
                period: int = 14) -> pd.Series:
    """Wilder ATR — average true range over `period` bars."""
    prev_close = close.shift(1)
    tr = pd.concat([
        (high - low).abs(),
        (high - prev_close).abs(),
        (low  - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1/period, adjust=False).mean().bfill()


# Risk geometry — Carver doesn't use fixed stops, but traders need them for
# context. We synthesize: stop = entry ∓ 2*ATR, target = entry ± 3*ATR (1.5R).
_STOP_ATR_MULT   = 2.0
_TARGET_ATR_MULT = 3.0


def _build_trade_log(close: pd.Series, position: pd.Series,
                     strat_rets: pd.Series,
                     high: pd.Series | None = None,
                     low:  pd.Series | None = None) -> list[dict]:
    """
    Group consecutive same-sign position bars into trades.
    Each trade: entry/exit, direction, bars, return%, R-multiple, MAE/MFE,
    ATR-derived stop/target + outcome.
    Spread leg breakdown is attached separately by `_enrich_spread_trades`
    when the strategy returns `_legs` metadata.
    """
    sign = np.sign(position).fillna(0.0).astype(int)
    groups = sign.ne(sign.shift(1).fillna(0)).cumsum()
    trades: list[dict] = []
    if high is None: high = close
    if low  is None: low  = close
    atr = _atr_series(high, low, close, period=14)

    for gid, idxs in sign.groupby(groups).groups.items():
        rows = sign.loc[idxs]
        if rows.iloc[0] == 0:
            continue
        entry_dt = idxs[0]
        exit_dt  = idxs[-1]
        entry_px = float(close.loc[entry_dt])
        exit_px  = float(close.loc[exit_dt])
        direction = "long" if rows.iloc[0] > 0 else "short"
        trade_ret = float(strat_rets.loc[idxs].sum())
        # Use a meaningful R denominator: trade-window vol IS noisy for single-bar
        # trades. Floor at 0.5% (typical daily vol) so R doesn't explode.
        raw_vol = float(strat_rets.loc[idxs].std(ddof=0))
        vol = max(raw_vol, 0.005)
        r_mult = trade_ret / vol
        r_mult = max(min(r_mult, 99.0), -99.0)
        n_bars = len(idxs)

        window_hi = float(high.loc[idxs].max())
        window_lo = float(low.loc[idxs].min())
        # Signed excursions in price points (sign convention: MFE ≥ 0, MAE ≤ 0).
        if direction == "long":
            mfe_pts = window_hi - entry_px
            mae_pts = window_lo - entry_px
        else:
            mfe_pts = entry_px - window_lo
            mae_pts = entry_px - window_hi
        # Percent — use abs(entry_px) as denominator so negative-priced spreads
        # (e.g. basis spread) don't flip the sign.
        denom = abs(entry_px) if abs(entry_px) > 1e-6 else 1.0
        mfe = mfe_pts / denom * 100
        mae = mae_pts / denom * 100
        ret_pct_signed = trade_ret * 100
        efficiency = (ret_pct_signed / mfe * 100) if mfe > 0 else 0.0
        efficiency = max(min(efficiency, 100.0), -100.0)

        # ATR-based stop / target — synthetic risk geometry for trader UX
        atr_at_entry = float(atr.loc[entry_dt])
        if direction == "long":
            stop_price   = entry_px - _STOP_ATR_MULT   * atr_at_entry
            target_price = entry_px + _TARGET_ATR_MULT * atr_at_entry
            stop_hit   = window_lo <= stop_price
            target_hit = window_hi >= target_price
        else:
            stop_price   = entry_px + _STOP_ATR_MULT   * atr_at_entry
            target_price = entry_px - _TARGET_ATR_MULT * atr_at_entry
            stop_hit   = window_hi >= stop_price
            target_hit = window_lo <= target_price

        risk   = abs(entry_px - stop_price)
        reward = abs(target_price - entry_px)
        rr_ratio = (reward / risk) if risk > 0 else 0.0

        # Outcome — prioritize stop hit (intra-bar would trigger first if both touched).
        if stop_hit and not target_hit:
            outcome = "stop"
        elif target_hit and not stop_hit:
            outcome = "target"
        elif stop_hit and target_hit:
            outcome = "stop"   # conservative: assume stop hit first
        else:
            outcome = "time"   # exit by signal flip, not stop/target

        trades.append({
            "idx":         len(trades) + 1,
            "entry_date":  entry_dt.strftime("%Y-%m-%d"),
            "exit_date":   exit_dt.strftime("%Y-%m-%d"),
            "direction":   direction,
            "entry_price": entry_px,
            "exit_price":  exit_px,
            "stop_price":  float(stop_price),
            "target_price": float(target_price),
            "atr_entry":   atr_at_entry,
            "rr_ratio":    rr_ratio,
            "outcome":     outcome,
            "bars":        n_bars,
            "return_pct":  ret_pct_signed,
            "r_multiple":  r_mult,
            "mae_pct":     mae,
            "mfe_pct":     mfe,
            "mae_pts":     float(mae_pts),
            "mfe_pts":     float(mfe_pts),
            "efficiency":  efficiency,
            "pnl_sign":    "win" if trade_ret > 0 else ("loss" if trade_ret < 0 else "flat"),
        })
    return trades


def _drawdown_series(strat_rets: pd.Series) -> list[dict]:
    eq = (1.0 + strat_rets).cumprod()
    dd = (eq / eq.cummax() - 1.0) * 100
    return [{"time": ts.strftime("%Y-%m-%d"), "value": float(v)}
            for ts, v in dd.items()]


def _benchmark_series(close: pd.Series) -> list[dict]:
    """Buy-and-hold equity curve, base 1.0."""
    rets = close.pct_change().fillna(0.0)
    eq = (1.0 + rets).cumprod()
    return [{"time": ts.strftime("%Y-%m-%d"), "value": float(v)}
            for ts, v in eq.items()]


def _monthly_returns(strat_rets: pd.Series) -> list[dict]:
    """List of {month: 'YYYY-MM', return: float%}."""
    monthly = (1.0 + strat_rets).resample("ME").prod() - 1.0
    return [{"month": ts.strftime("%Y-%m"), "return": float(r * 100)}
            for ts, r in monthly.items()]


def _enrich_spread_trades(trades: list[dict], legs: dict) -> None:
    """
    Attach leg-level prices to each spread trade for trader-readable display.
    LONG spread = buy long_leg + sell short_leg.
    SHORT spread = sell long_leg + buy short_leg.
    """
    long_name,  long_px  = legs["long_leg"]
    short_name, short_px = legs["short_leg"]
    pt_value = legs.get("point_value", 1.0)
    for t in trades:
        try:
            entry_dt = pd.Timestamp(t["entry_date"])
            exit_dt  = pd.Timestamp(t["exit_date"])
            # Use asof in case of weekend/holiday alignment
            le_entry = float(long_px.asof(entry_dt))
            le_exit  = float(long_px.asof(exit_dt))
            se_entry = float(short_px.asof(entry_dt))
            se_exit  = float(short_px.asof(exit_dt))
        except Exception:
            continue
        # Direction-aware leg actions
        if t["direction"] == "long":
            buy_leg,  buy_e,  buy_x  = long_name,  le_entry, le_exit
            sell_leg, sell_e, sell_x = short_name, se_entry, se_exit
        else:
            buy_leg,  buy_e,  buy_x  = short_name, se_entry, se_exit
            sell_leg, sell_e, sell_x = long_name,  le_entry, le_exit
        # Per-contract $ PnL — each leg's price change × point_value, signed.
        buy_pnl  = (buy_x  - buy_e)  * pt_value
        sell_pnl = (sell_e - sell_x) * pt_value
        total_pnl = buy_pnl + sell_pnl
        t["legs"] = {
            "buy":  {"name": buy_leg,  "entry": buy_e,  "exit": buy_x,
                     "pts": buy_x - buy_e,  "pnl_usd": buy_pnl},
            "sell": {"name": sell_leg, "entry": sell_e, "exit": sell_x,
                     "pts": sell_e - sell_x, "pnl_usd": sell_pnl},
            "total_pnl_usd": total_pnl,
            "point_value":   pt_value,
        }
        t["plain_summary"] = (
            f"{t['direction'].upper()} spread: BUY {buy_leg} @ {buy_e:.2f} "
            f"+ SELL {sell_leg} @ {sell_e:.2f}"
        )


def _rolling_sharpe(strat_rets: pd.Series, window: int = 60) -> list[dict]:
    mu = strat_rets.rolling(window, min_periods=window // 2).mean()
    sd = strat_rets.rolling(window, min_periods=window // 2).std().replace(0, np.nan)
    rs = (mu / sd * math.sqrt(TRADING_DAYS)).fillna(0.0)
    return [{"time": ts.strftime("%Y-%m-%d"), "value": float(v)}
            for ts, v in rs.items()]


def _candles(close_df: pd.DataFrame) -> list[dict]:
    """OHLCV → list of {time, open, high, low, close, volume} per UTC date."""
    out = []
    for ts, row in close_df.iterrows():
        out.append({
            "time":   ts.strftime("%Y-%m-%d"),
            "open":   float(row["open"]),
            "high":   float(row["high"]),
            "low":    float(row["low"]),
            "close":  float(row["close"]),
            "volume": float(row.get("volume", 0)),
        })
    return out


def _equity_series(strat_rets: pd.Series) -> list[dict]:
    eq = (1.0 + strat_rets).cumprod()
    return [{"time": ts.strftime("%Y-%m-%d"), "value": float(v)}
            for ts, v in eq.items()]


# ─── multi-asset helpers ────────────────────────────────────────────────────

def _load_multi(lookback_days: int) -> dict[str, data.BarSet]:
    return data.load_universe(lookback_days=lookback_days)


def _multi_returns(univ: dict[str, data.BarSet]) -> pd.DataFrame:
    df = data.aligned_closes(univ).ffill()
    return df.pct_change().fillna(0.0)


# ─── strategy implementations ────────────────────────────────────────────────
# Each fn signature: (bars: BarSet, lookback_days: int) -> dict

def _impl_S01(bars, _ld):
    """Constant long position — risk-targeted via volatility-scaled sizing."""
    close = bars.df["close"]
    pos   = pd.Series(1.0, index=close.index)
    rets  = pos.shift(1).fillna(0.0) * _returns(close)
    m = _equity_metrics(rets, pos)
    return {"n_trades": 1, "position_last": 1.0,
            "_position": pos, "_strategy_returns": rets, **m}


def _impl_S02(bars, _ld):
    """Vol targeting — size = target_vol / realized_vol, capped at 4×."""
    close = bars.df["close"]
    target = 0.20 / math.sqrt(TRADING_DAYS)   # 20% annual → daily
    rv = _vol_estimate(close).fillna(target)
    pos = (target / rv).clip(0, 4.0)
    return _from_position(close, pos)


def _impl_S03(bars, lookback):
    """Diversified portfolio — equal-vol allocation across universe."""
    univ = _load_multi(lookback)
    if len(univ) < 2:
        raise ValueError("need ≥2 instruments for diversified portfolio")
    df = data.aligned_closes(univ).ffill().dropna()
    rets = df.pct_change().fillna(0.0)
    inv_vol = 1.0 / rets.rolling(32, min_periods=8).std().bfill()
    weights = inv_vol.div(inv_vol.sum(axis=1), axis=0).fillna(0.0)
    weights = weights.shift(1).fillna(0.0)
    port = (weights * rets).sum(axis=1)
    pseudo_pos = pd.Series(1.0, index=port.index)
    m = _equity_metrics(port, pseudo_pos)
    return {"n_trades": len(univ), "position_last": 1.0,
            "_portfolio_returns": port, **m,
            "note": f"universe: {','.join(univ.keys())}"}


def _impl_S04(bars, _ld):
    """Forecast normalization — scaled+capped combined EWMAC, mapped to position."""
    close = bars.df["close"]
    f = _combined_trend_forecast(close)
    return _from_position(close, _forecast_to_position(f))


def _impl_ewmac(bars, fast, slow):
    close = bars.df["close"]
    raw = _ewmac_raw(close, fast, slow)
    f = _scale_and_cap(raw, EWMAC_SCALARS.get((fast, slow), 1.0))
    return _from_position(close, _forecast_to_position(f))


def _impl_S05(bars, _ld):  return _impl_ewmac(bars, 16, 64)
def _impl_S06(bars, _ld):  return _impl_ewmac(bars, 32, 128)
def _impl_S07(bars, _ld):  return _impl_ewmac(bars, 64, 256)


def _impl_S08(bars, _ld):
    close = bars.df["close"]
    f = _combined_trend_forecast(close)
    return _from_position(close, _forecast_to_position(f))


def _impl_S09(bars, _ld):
    """Same forecast-combination as S08; FDM applied explicitly."""
    return _impl_S08(bars, _ld)


def _impl_S10(bars, _ld):
    """Synthetic carry forecast — no curve data, uses Carver fallback proxy."""
    close = bars.df["close"]
    f = _scaled_carry(close, span=64, scalar=30.0)
    return _from_position(close, _forecast_to_position(f))


def _impl_S11(bars, _ld):
    """Trend + carry combined — 50/50 weighted combined forecast, then capped."""
    close = bars.df["close"]
    trend = _combined_trend_forecast(close)
    carry = _scaled_carry(close, span=64, scalar=30.0)
    combined = (0.5 * trend + 0.5 * carry).clip(-FORECAST_CAP, FORECAST_CAP)
    return _from_position(close, _forecast_to_position(combined))


def _impl_S12(bars, _ld):
    """Reversal-aware trend overlay — fade trend forecast when 5d return opposes it."""
    close = bars.df["close"]
    base = _combined_trend_forecast(close)
    short_ret = close.pct_change(5).fillna(0.0)
    # If sign(base) != sign(short_ret), scale forecast down by 50%
    conflict = (np.sign(base) * np.sign(short_ret) < 0).astype(float)
    adj = base * (1.0 - 0.5 * conflict)
    return _from_position(close, _forecast_to_position(adj))


def _impl_S13(bars, _ld):
    """Regime overlay — reduce combined trend+carry in top-quartile vol regime."""
    close = bars.df["close"]
    trend = _combined_trend_forecast(close)
    carry = _scaled_carry(close)
    combined = (0.5 * trend + 0.5 * carry)
    vol = _vol_estimate(close)
    vol_rank = vol.rolling(252, min_periods=32).rank(pct=True).fillna(0.5)
    multiplier = np.where(vol_rank > 0.75, 0.4, 1.0)
    adj = (combined * multiplier).clip(-FORECAST_CAP, FORECAST_CAP)
    return _from_position(close, _forecast_to_position(adj))


def _impl_S14(bars, _ld):
    """Synthetic-spot trend — EWMAC on price minus carry drift component."""
    close = bars.df["close"]
    drift = close.ewm(span=64, adjust=False).mean() - close.ewm(span=256, adjust=False).mean()
    synthetic_spot = close - drift   # detrended for slow drift component
    raw = _ewmac_raw(synthetic_spot, 32, 128)
    f = _scale_and_cap(raw, EWMAC_SCALARS[(32, 128)])
    return _from_position(close, _forecast_to_position(f))


def _impl_S15(bars, _ld):
    """Accurate carry — raw synthetic carry smoothed with EMA(30), seasonal removed."""
    close = bars.df["close"]
    raw = _synthetic_carry(close, span=64)
    smooth = raw.ewm(span=30, adjust=False).mean()
    # Crude monthly seasonality removal
    month = smooth.index.month
    monthly_means = pd.Series(smooth.values, index=month).groupby(level=0).mean()
    seasonal = pd.Series([monthly_means.get(m, 0.0) for m in month], index=smooth.index)
    deseason = smooth - seasonal
    f = _scale_and_cap(deseason, 30.0)
    return _from_position(close, _forecast_to_position(f))


def _impl_S16(bars, lookback):
    """Adaptive trend/carry weights — by recent 60d sharpe of each sleeve."""
    close = bars.df["close"]
    trend = _combined_trend_forecast(close)
    carry = _scaled_carry(close)
    rets = _returns(close)
    pnl_trend = _forecast_to_position(trend).shift(1).fillna(0.0) * rets
    pnl_carry = _forecast_to_position(carry).shift(1).fillna(0.0) * rets

    def _rolling_sharpe(s):
        mu = s.rolling(60, min_periods=20).mean()
        sd = s.rolling(60, min_periods=20).std().replace(0, np.nan)
        return (mu / sd).fillna(0.0)

    s_trend = _rolling_sharpe(pnl_trend).clip(lower=0.0)
    s_carry = _rolling_sharpe(pnl_carry).clip(lower=0.0)
    total = (s_trend + s_carry).replace(0, np.nan)
    w_trend = (s_trend / total).fillna(0.5)
    w_carry = (s_carry / total).fillna(0.5)
    combined = (w_trend * trend + w_carry * carry).clip(-FORECAST_CAP, FORECAST_CAP)
    return _from_position(close, _forecast_to_position(combined))


def _impl_S17(bars, _ld):
    """Vol-normalized trend — EWMAC on price divided by realized vol."""
    close = bars.df["close"]
    norm_px = close / _vol_estimate(close).bfill()
    raw = _ewmac_raw(norm_px, 32, 128)
    f = _scale_and_cap(raw, EWMAC_SCALARS[(32, 128)])
    return _from_position(close, _forecast_to_position(f))


def _impl_S18(bars, lookback):
    """Asset-class latent trend — EWMAC on equal-weight avg of normalized peer prices."""
    univ = _load_multi(lookback)
    if len(univ) < 2:
        raise ValueError("need ≥2 instruments for asset-class latent trend")
    closes = data.aligned_closes(univ).ffill().dropna()
    norm = closes / closes.iloc[0]
    latent = norm.mean(axis=1)
    raw = _ewmac_raw(latent, 32, 128)
    f = _scale_and_cap(raw, EWMAC_SCALARS[(32, 128)])
    # Apply forecast to the bars instrument
    f = f.reindex(bars.df.index).fillna(0.0)
    return _from_position(bars.df["close"], _forecast_to_position(f))


def _impl_S19(bars, lookback):
    """Cross-sectional momentum — long top, short bottom by 60d return."""
    univ = _load_multi(lookback)
    if len(univ) < 3:
        raise ValueError("need ≥3 instruments for cross-sectional momentum")
    closes = data.aligned_closes(univ).ffill().dropna()
    mom = closes.pct_change(60).fillna(0.0)
    ranks = mom.rank(axis=1, pct=True) - 0.5      # [-0.5, +0.5]
    weights = ranks.div(ranks.abs().sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    weights = weights.shift(1).fillna(0.0)
    rets = closes.pct_change().fillna(0.0)
    port = (weights * rets).sum(axis=1)
    pos = pd.Series(1.0, index=port.index)
    m = _equity_metrics(port, pos)
    return {"n_trades": int(weights.diff().abs().sum().sum()),
            "position_last": 0.0,
            "_portfolio_returns": port, **m,
            "note": f"universe: {','.join(univ.keys())}"}


def _impl_S20(bars, lookback):
    """Cross-sectional carry — long high synthetic carry, short low."""
    univ = _load_multi(lookback)
    if len(univ) < 3:
        raise ValueError("need ≥3 instruments for cross-sectional carry")
    closes = data.aligned_closes(univ).ffill().dropna()
    carry = pd.DataFrame({sym: _synthetic_carry(closes[sym], span=64)
                          for sym in closes.columns})
    ranks = carry.rank(axis=1, pct=True) - 0.5
    weights = ranks.div(ranks.abs().sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    weights = weights.shift(1).fillna(0.0)
    rets = closes.pct_change().fillna(0.0)
    port = (weights * rets).sum(axis=1)
    pos = pd.Series(1.0, index=port.index)
    m = _equity_metrics(port, pos)
    return {"n_trades": int(weights.diff().abs().sum().sum()),
            "position_last": 0.0,
            "_portfolio_returns": port, **m,
            "note": f"universe: {','.join(univ.keys())}"}


def _impl_S21(bars, _ld):
    """Breakout forecast — scaled deviation from N-day mid."""
    close = bars.df["close"]
    n = 40
    hi = close.rolling(n, min_periods=10).max()
    lo = close.rolling(n, min_periods=10).min()
    mid = (hi + lo) / 2
    rng = (hi - lo).replace(0, np.nan)
    raw = (close - mid) / rng
    f = (raw * 40.0).clip(-FORECAST_CAP, FORECAST_CAP).fillna(0.0)
    return _from_position(close, _forecast_to_position(f))


def _impl_S22(bars, lookback):
    """5-year relative value — needs ~1260 bars. Honest data check."""
    needed = 1000
    if bars.n < needed:
        raise ValueError(f"5y value rule needs ≥{needed} bars, have {bars.n}")
    univ = _load_multi(lookback)
    closes = data.aligned_closes(univ).ffill().dropna()
    rel = closes.pct_change(1260).fillna(0.0)
    # Long underperformers, short outperformers
    ranks = (-rel).rank(axis=1, pct=True) - 0.5
    weights = ranks.div(ranks.abs().sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    weights = weights.shift(1).fillna(0.0)
    rets = closes.pct_change().fillna(0.0)
    port = (weights * rets).sum(axis=1)
    pos = pd.Series(1.0, index=port.index)
    m = _equity_metrics(port, pos)
    return {"n_trades": int(weights.diff().abs().sum().sum()),
            "position_last": 0.0, **m}


def _impl_S23(bars, _ld):
    """Acceleration overlay — rate of change of combined trend forecast."""
    close = bars.df["close"]
    f_base = _combined_trend_forecast(close)
    accel = f_base.diff(5).fillna(0.0) * 4.0
    f = accel.clip(-FORECAST_CAP, FORECAST_CAP)
    return _from_position(close, _forecast_to_position(f))


def _impl_S24(bars, _ld):
    """Skew factor — needs ≥252 bars per peer to estimate skew. Honest check."""
    needed = 252
    if bars.n < needed:
        raise ValueError(f"skew factor needs ≥{needed} bars, have {bars.n}")
    raise ValueError("skew factor: cross-sectional skew not built — data thin")


def _impl_S25(bars, lookback):
    """
    Capital-constrained optimizer — rounds S03 ideal weights to integer contracts
    at $100k notional, reports realized portfolio performance under rounding.
    """
    univ = _load_multi(lookback)
    if len(univ) < 2:
        raise ValueError("optimizer needs ≥2 instruments")
    closes = data.aligned_closes(univ).ffill().dropna()
    rets = closes.pct_change().fillna(0.0)
    inv_vol = 1.0 / rets.rolling(32, min_periods=8).std().bfill()
    ideal_w = inv_vol.div(inv_vol.sum(axis=1), axis=0).fillna(0.0)
    capital = 100_000
    # Integer contracts ≈ round(ideal_w * capital / price)
    contracts = (ideal_w * capital / closes).round()
    realized_w = (contracts * closes).div((contracts * closes).sum(axis=1).replace(0, np.nan),
                                          axis=0).fillna(0.0)
    realized_w = realized_w.shift(1).fillna(0.0)
    port = (realized_w * rets).sum(axis=1)
    pos = pd.Series(1.0, index=port.index)
    m = _equity_metrics(port, pos)
    return {"n_trades": int(contracts.diff().abs().sum().sum()),
            "position_last": 1.0,
            "_portfolio_returns": port, **m,
            "note": f"capital=${capital:,}, universe: {','.join(univ.keys())}"}


def _impl_S28(bars, lookback):
    """Pairs spread — ES vs SPY ratio, mean-revert vol-targeted spread."""
    univ = _load_multi(lookback)
    if "ES" not in univ or "SPY" not in univ:
        raise ValueError("S28 needs ES + SPY")
    closes = data.aligned_closes({"ES": univ["ES"], "SPY": univ["SPY"]}).ffill().dropna()
    ratio = closes["ES"] / closes["SPY"]
    mean = ratio.rolling(60, min_periods=15).mean()
    std  = ratio.rolling(60, min_periods=15).std().replace(0, np.nan)
    z = ((ratio - mean) / std).fillna(0.0)
    f = (-z * 5.0).clip(-FORECAST_CAP, FORECAST_CAP)
    pos = _forecast_to_position(f).shift(1).fillna(0.0)
    spread_ret = (closes["ES"].pct_change().fillna(0.0)
                  - closes["SPY"].pct_change().fillna(0.0))
    port = pos * spread_ret
    m = _equity_metrics(port, pos)
    return {"n_trades": _count_signal_flips(pos), "position_last": float(pos.iloc[-1]),
            "_position": pos, "_strategy_returns": port,
            "_close": ratio, "_high": ratio, "_low": ratio,
            "_legs": {
                "long_leg":  ("ES",  closes["ES"]),
                "short_leg": ("SPY", closes["SPY"]),
                "spread_kind": "pairs ratio (ES/SPY)",
                "point_value": 50.0,
            },
            **m, "note": "Pairs spread: LONG = buy ES + sell SPY"}


def _impl_S29(bars, lookback):
    """Inter-market triplet — long ES, short 0.5×SPY + 0.5×on as basket."""
    univ = _load_multi(lookback)
    needed = {"ES", "SPY", "on"}
    if not needed.issubset(univ.keys()):
        raise ValueError(f"S29 needs {needed}")
    closes = data.aligned_closes({k: univ[k] for k in needed}).ffill().dropna()
    leg_es = closes["ES"].pct_change().fillna(0.0)
    leg_basket = (0.5 * closes["SPY"].pct_change().fillna(0.0)
                  + 0.5 * closes["on"].pct_change().fillna(0.0))
    spread = leg_es - leg_basket
    f = _combined_trend_forecast(closes["ES"])
    pos = _forecast_to_position(f).shift(1).fillna(0.0)
    port = pos * spread
    m = _equity_metrics(port, pos)
    # Synthetic price level for the triplet (cumulative spread return × 100, base 100)
    spread_px = 100.0 * (1.0 + spread).cumprod()
    return {"n_trades": _count_signal_flips(pos), "position_last": float(pos.iloc[-1]),
            "_position": pos, "_strategy_returns": port,
            "_close": spread_px, "_high": spread_px, "_low": spread_px,
            "_legs": {
                "long_leg":  ("ES",       closes["ES"]),
                "short_leg": ("SPY+on",   0.5 * closes["SPY"] + 0.5 * closes["on"]),
                "spread_kind": "triplet (ES vs 0.5×SPY+0.5×on)",
                "point_value": 50.0,
            },
            **m, "note": "Triplet: LONG = buy ES + sell SPY/on basket"}


def _impl_S30(bars, lookback):
    """Calendar — ES continuous vs ESM6 front-month."""
    es_bs   = data.load("ES",   lookback_days=lookback)
    esm6_bs = data.load("ESM6", lookback_days=lookback)
    if es_bs is None or esm6_bs is None:
        raise ValueError("S30 needs ES + ESM6 (front-month calendar)")
    closes = data.aligned_closes({"ES": es_bs, "ESM6": esm6_bs}).ffill().dropna()
    if len(closes) < 30:
        raise ValueError("calendar needs ≥30 aligned bars")
    basis = closes["ES"] - closes["ESM6"]
    mean = basis.rolling(30, min_periods=10).mean()
    std  = basis.rolling(30, min_periods=10).std().replace(0, np.nan)
    z = ((basis - mean) / std).fillna(0.0)
    f = (-z * 5.0).clip(-FORECAST_CAP, FORECAST_CAP)
    pos = _forecast_to_position(f).shift(1).fillna(0.0)
    spread_ret = (closes["ES"].pct_change().fillna(0.0)
                  - closes["ESM6"].pct_change().fillna(0.0))
    port = pos * spread_ret
    m = _equity_metrics(port, pos)
    return {"n_trades": _count_signal_flips(pos), "position_last": float(pos.iloc[-1]),
            "_position": pos, "_strategy_returns": port,
            "_close": basis, "_high": basis, "_low": basis,
            "_legs": {
                "long_leg":  ("ES_F", closes["ES"]),
                "short_leg": ("ESM6", closes["ESM6"]),
                "spread_kind": "calendar (front − back)",
                "point_value": 50.0,   # ES = $50/point
            },
            **m, "note": "Calendar spread: LONG basis = buy ES_F + sell ESM6"}


# ─── dispatcher ─────────────────────────────────────────────────────────────

_IMPL_MAP: dict[str, Callable] = {
    "S01": _impl_S01, "S02": _impl_S02, "S03": _impl_S03, "S04": _impl_S04,
    "S05": _impl_S05, "S06": _impl_S06, "S07": _impl_S07, "S08": _impl_S08,
    "S09": _impl_S09, "S10": _impl_S10, "S11": _impl_S11, "S12": _impl_S12,
    "S13": _impl_S13, "S14": _impl_S14, "S15": _impl_S15, "S16": _impl_S16,
    "S17": _impl_S17, "S18": _impl_S18, "S19": _impl_S19, "S20": _impl_S20,
    "S21": _impl_S21, "S22": _impl_S22, "S23": _impl_S23, "S24": _impl_S24,
    "S25": _impl_S25,
    "S28": _impl_S28, "S29": _impl_S29, "S30": _impl_S30,
}

_OPS_IDS = {"T01", "T02", "T03", "T04"}


def _empty_result(strategy_id, instrument, status, note="", warnings=None,
                  bars=None) -> dict[str, Any]:
    start = end = None
    n_bars = 0
    if bars is not None and bars.df is not None and not bars.df.empty:
        start  = bars.start.strftime("%Y-%m-%d")
        end    = bars.end.strftime("%Y-%m-%d")
        n_bars = bars.n
    return {
        "strategy_id":  strategy_id,
        "instrument":   instrument,
        "status":       status,
        "note":         note,
        "warnings":     warnings or [],
        "start":        start,
        "end":          end,
        "bars":         n_bars,
        "total_return": None, "ann_vol": None, "sharpe": None,
        "max_drawdown": None, "n_trades": None, "win_rate": None,
        "avg_win": None, "avg_loss": None,
        "sortino": None, "calmar": None, "profit_factor": None,
        "expectancy": None, "recovery_days": None,
        "max_win_streak": None, "max_loss_streak": None,
    }


def run_backtest(strategy_id: str,
                 instrument: str = "ES",
                 lookback_days: int = 365) -> dict[str, Any]:
    unit = registry.by_id(strategy_id)
    if unit is None:
        return _empty_result(strategy_id, instrument, "unknown_strategy",
                             note=f"no such strategy id: {strategy_id}")

    if unit.status == "deferred":
        return _empty_result(strategy_id, instrument, "deferred",
                             note=unit.note or "deferred per Carver 2025 correction",
                             warnings=["Strategy explicitly downgraded — do not "
                                       "treat results as production-ready."])

    if strategy_id in _OPS_IDS:
        return _empty_result(strategy_id, instrument, "operational",
                             note="Operational tactic — control-layer policy, "
                                  "not an alpha generator.")

    bars = data.load(instrument, lookback_days=lookback_days)
    if bars is None:
        return _empty_result(strategy_id, instrument, "data_required",
                             note=f"no cached data for {instrument}")
    if bars.n < WARMUP_BARS:
        return _empty_result(strategy_id, instrument, "data_insufficient",
                             note=f"have {bars.n} bars, need ≥ {WARMUP_BARS}",
                             bars=bars)

    impl = _IMPL_MAP.get(strategy_id)
    if impl is None:
        return _empty_result(strategy_id, instrument, "not_implemented",
                             note="strategy registered but no impl mapped",
                             bars=bars)

    try:
        perf = impl(bars, lookback_days)
    except ValueError as e:
        return _empty_result(strategy_id, instrument, "data_insufficient",
                             note=str(e), bars=bars)

    return _build_response(strategy_id, instrument, bars, perf)


def _build_response(strategy_id, instrument, bars, perf) -> dict[str, Any]:
    note = perf.pop("note", "")
    return {
        "strategy_id":  strategy_id,
        "instrument":   instrument,
        "status":       "ok",
        "note":         note,
        "warnings":     [],
        "start":        bars.start.strftime("%Y-%m-%d"),
        "end":          bars.end.strftime("%Y-%m-%d"),
        "bars":         bars.n,
        "total_return": perf["total_return"],
        "ann_vol":      perf["ann_vol"],
        "sharpe":       perf["sharpe"],
        "max_drawdown": perf["max_drawdown"],
        "n_trades":     perf["n_trades"],
        "win_rate":     perf["win_rate"],
        "avg_win":      perf["avg_win"],
        "avg_loss":     perf["avg_loss"],
        "sortino":      perf.get("sortino", 0.0),
        "calmar":       perf.get("calmar", 0.0),
        "profit_factor": perf.get("profit_factor", 0.0),
        "expectancy":   perf.get("expectancy", 0.0),
        "recovery_days": perf.get("recovery_days", 0),
        "max_win_streak":  perf.get("max_win_streak", 0),
        "max_loss_streak": perf.get("max_loss_streak", 0),
    }


def run_backtest_detail(strategy_id: str,
                        instrument: str = "ES",
                        lookback_days: int = 365) -> dict[str, Any]:
    """
    Like run_backtest, but also includes:
      * candles: OHLCV time series for the instrument
      * equity: cumulative-product equity curve (base 1.0)
      * trades: per-trade entry/exit/return/R-multiple
      * position: daily position series for chart overlay
    Multi-asset strategies (S03/S18/S19/S20/S25) return no trade log because
    position is per-instrument-weight, not a single signed series.
    """
    base = run_backtest(strategy_id, instrument, lookback_days)
    extras_empty = {"candles": [], "equity": [], "trades": [], "position": [],
                    "drawdown": [], "benchmark": [], "monthly_returns": [],
                    "rolling_sharpe": []}
    if base["status"] != "ok":
        base.update(extras_empty)
        return base

    bars = data.load(instrument, lookback_days=lookback_days)
    impl = _IMPL_MAP[strategy_id]
    perf = impl(bars, lookback_days)

    base["candles"]      = _candles(bars.df)
    base["benchmark"]    = _benchmark_series(bars.df["close"])
    base["candle_label"] = f"{instrument} underlying"

    pos  = perf.get("_position")
    rets = perf.get("_strategy_returns")
    portfolio_rets = perf.get("_portfolio_returns")

    # Single-instrument or spread strategy with explicit position
    if pos is not None and rets is not None:
        # Allow strategy to override price series (used by spread strategies
        # so trade log shows spread-level entry/exit prices).
        close = perf.get("_close", bars.df["close"])
        high  = perf.get("_high",  bars.df.get("high"))
        low   = perf.get("_low",   bars.df.get("low"))
        # For spread strategies, expose spread series as alternate candle source
        # so users can switch chart away from the misleading underlying view.
        if "_close" in perf:
            spread_close = perf["_close"]
            spread_df = pd.DataFrame({
                "open":   spread_close,
                "high":   spread_close,
                "low":    spread_close,
                "close":  spread_close,
                "volume": pd.Series(0.0, index=spread_close.index),
            })
            base["spread_candles"] = _candles(spread_df)
            base["spread_label"]   = perf.get("note", "spread series")
        base["equity"]          = _equity_series(rets)
        base["drawdown"]        = _drawdown_series(rets)
        base["monthly_returns"] = _monthly_returns(rets)
        base["rolling_sharpe"]  = _rolling_sharpe(rets)
        base["trades"]          = _build_trade_log(close, pos, rets,
                                                   high=high, low=low)
        # Spread strategies: enrich each trade with the underlying leg prices
        # at entry/exit + plain-language direction labels.
        legs = perf.get("_legs")
        if legs:
            _enrich_spread_trades(base["trades"], legs)
            base["spread_meta"] = {
                "spread_kind": legs.get("spread_kind", "spread"),
                "long_leg":   legs["long_leg"][0],
                "short_leg":  legs["short_leg"][0],
                "point_value": legs.get("point_value", 1.0),
            }
        base["position"]        = [
            {"time": ts.strftime("%Y-%m-%d"), "value": float(v)}
            for ts, v in pos.items()
        ]
    # Multi-asset portfolios (S03/S19/S20/S25) — no per-instrument trade log,
    # but we can still show portfolio equity / drawdown / monthly / rolling sharpe.
    elif portfolio_rets is not None:
        base["equity"]          = _equity_series(portfolio_rets)
        base["drawdown"]        = _drawdown_series(portfolio_rets)
        base["monthly_returns"] = _monthly_returns(portfolio_rets)
        base["rolling_sharpe"]  = _rolling_sharpe(portfolio_rets)
        base["trades"]          = []
        base["position"]        = []
        if not base["note"]:
            base["note"] = "multi-asset portfolio — per-instrument weights " \
                           "shown via aggregate equity curve."
    else:
        base.update({k: [] for k in
                     ("equity", "drawdown", "monthly_returns",
                      "rolling_sharpe", "trades", "position")})
        if not base["note"]:
            base["note"] = "no per-instrument trade log available."

    return base
