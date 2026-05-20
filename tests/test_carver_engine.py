"""Backtest-engine tests for the Carver strategy pager.

Focus on contract behavior, not numeric values:
  * every registered unit returns a structured result, never raises
  * deferred + operational + not_implemented surface their status cleanly
  * data-missing path returns 'data_required' without crashing
  * a real-data EWMAC run produces finite metrics
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from carver import data, engine, registry


# ─── universal: every unit returns a structured response ────────────────────

@pytest.mark.parametrize("uid", [u.id for u in registry.all_units()])
def test_run_backtest_never_raises(uid):
    r = engine.run_backtest(uid, instrument="ES", lookback_days=365)
    assert isinstance(r, dict)
    assert r["strategy_id"] == uid
    assert "status" in r and "warnings" in r


# ─── deferred + operational ─────────────────────────────────────────────────

@pytest.mark.parametrize("uid", ["S26", "S27"])
def test_deferred_strategies_return_deferred_status(uid):
    r = engine.run_backtest(uid)
    assert r["status"] == "deferred"
    assert r["warnings"]
    assert "Carver 2025" in r["note"] or "deferred" in r["note"].lower()


@pytest.mark.parametrize("uid", ["T01", "T02", "T03", "T04"])
def test_operational_tactics_return_operational(uid):
    r = engine.run_backtest(uid)
    assert r["status"] == "operational"


def test_unknown_id_returns_unknown_status():
    r = engine.run_backtest("S99")
    assert r["status"] == "unknown_strategy"


# ─── data-missing graceful handling ─────────────────────────────────────────

def test_data_required_when_no_data(monkeypatch):
    monkeypatch.setattr(data, "load", lambda inst, lookback_days=365: None)
    r = engine.run_backtest("S05")
    assert r["status"] == "data_required"
    assert r["total_return"] is None


def test_data_insufficient_when_too_few_bars(monkeypatch):
    tiny = pd.DataFrame(
        {"open":[1]*10, "high":[1]*10, "low":[1]*10, "close":[1]*10, "volume":[1]*10},
        index=pd.date_range("2025-01-01", periods=10, freq="D"),
    )
    bs = data.BarSet("ES", tiny, "synthetic")
    monkeypatch.setattr(data, "load", lambda inst, lookback_days=365: bs)
    r = engine.run_backtest("S05")
    assert r["status"] == "data_insufficient"


# ─── unimplemented strategies ───────────────────────────────────────────────

def _ensure_real_data() -> bool:
    bs = data.load("ES", lookback_days=365)
    return bs is not None and bs.n >= engine.WARMUP_BARS


@pytest.mark.skipif(not _ensure_real_data(), reason="ES parquet missing")
def test_long_horizon_strategy_reports_data_insufficient():
    # S22 5-yr value rule needs ~1260 bars; repo only has ~150.
    r = engine.run_backtest("S22")
    assert r["status"] == "data_insufficient"
    assert r["bars"] > 0
    assert "bars" in r["note"].lower() or "value" in r["note"].lower()


# ─── implemented EWMAC produces finite metrics on real data ─────────────────

_RUNNABLE = ["S01", "S02", "S03", "S04", "S05", "S06", "S07", "S08", "S09",
             "S10", "S11", "S12", "S13", "S14", "S15", "S16", "S17", "S18",
             "S19", "S20", "S21", "S23", "S25",
             "S28", "S29", "S30"]


@pytest.mark.skipif(not _ensure_real_data(), reason="ES parquet missing")
@pytest.mark.parametrize("uid", _RUNNABLE)
def test_implemented_strategies_produce_finite_metrics(uid):
    r = engine.run_backtest(uid, lookback_days=365)
    assert r["status"] == "ok", r
    for k in ("total_return", "ann_vol", "sharpe", "max_drawdown",
              "win_rate", "avg_win", "avg_loss"):
        v = r[k]
        assert v is not None, f"{uid} missing {k}"
        assert np.isfinite(v), f"{uid} {k} not finite: {v}"
    assert r["max_drawdown"] <= 0.0
    assert r["ann_vol"] >= 0.0
    assert 0.0 <= r["win_rate"] <= 1.0
    assert r["bars"] >= engine.WARMUP_BARS


@pytest.mark.skipif(not _ensure_real_data(), reason="ES parquet missing")
def test_all_30_strategies_return_terminal_status():
    """Every strategy returns ok | deferred | data_insufficient — never stub."""
    allowed = {"ok", "deferred", "data_insufficient"}
    for uid in [f"S{n:02d}" for n in range(1, 31)]:
        r = engine.run_backtest(uid)
        assert r["status"] in allowed, f"{uid}: {r['status']}"


@pytest.mark.skipif(not _ensure_real_data(), reason="ES parquet missing")
def test_detail_endpoint_returns_series_for_single_inst_strategy():
    r = engine.run_backtest_detail("S05")     # EWMAC — single-inst, has trades
    assert r["status"] == "ok"
    assert len(r["candles"]) >= engine.WARMUP_BARS
    assert all(k in r["candles"][0] for k in ("time", "open", "high", "low", "close"))
    assert len(r["equity"]) > 0
    assert isinstance(r["trades"], list)
    if r["trades"]:
        t = r["trades"][0]
        for k in ("entry_date", "exit_date", "direction", "entry_price",
                  "exit_price", "bars", "return_pct", "r_multiple"):
            assert k in t


@pytest.mark.skipif(not _ensure_real_data(), reason="ES parquet missing")
def test_detail_for_multi_asset_has_candles_no_trades():
    r = engine.run_backtest_detail("S03")     # diversified portfolio
    assert r["status"] == "ok"
    assert len(r["candles"]) > 0
    assert r["trades"] == []
    assert "universe" in r["note"] or "multi-asset" in r["note"]


def test_detail_for_deferred_returns_empty_arrays():
    r = engine.run_backtest_detail("S26")
    assert r["status"] == "deferred"
    assert r["candles"] == [] and r["trades"] == [] and r["equity"] == []
    # extended series also empty
    for k in ("drawdown", "benchmark", "monthly_returns", "rolling_sharpe"):
        assert r[k] == []


@pytest.mark.skipif(not _ensure_real_data(), reason="ES parquet missing")
def test_extended_risk_metrics_present_on_ok():
    r = engine.run_backtest("S05")
    assert r["status"] == "ok"
    for k in ("sortino", "calmar", "profit_factor", "expectancy",
              "recovery_days", "max_win_streak", "max_loss_streak"):
        assert k in r and r[k] is not None
    assert r["max_win_streak"] >= 0
    assert r["max_loss_streak"] >= 0


@pytest.mark.skipif(not _ensure_real_data(), reason="ES parquet missing")
def test_detail_includes_extra_series_and_mae_mfe():
    r = engine.run_backtest_detail("S05")
    assert len(r["drawdown"]) == len(r["candles"])
    assert len(r["benchmark"]) == len(r["candles"])
    assert len(r["rolling_sharpe"]) == len(r["candles"])
    assert isinstance(r["monthly_returns"], list)
    if r["trades"]:
        t = r["trades"][0]
        for k in ("mae_pct", "mfe_pct", "efficiency", "idx",
                  "stop_price", "target_price", "atr_entry",
                  "rr_ratio", "outcome"):
            assert k in t
        assert t["mfe_pct"] >= 0  # MFE always ≥ 0 by construction
        assert t["mae_pct"] <= 0  # MAE always ≤ 0
        assert t["outcome"] in ("stop", "target", "time")
        assert t["atr_entry"] > 0
        # Stop on the correct side of entry
        if t["direction"] == "long":
            assert t["stop_price"]   < t["entry_price"]
            assert t["target_price"] > t["entry_price"]
        else:
            assert t["stop_price"]   > t["entry_price"]
            assert t["target_price"] < t["entry_price"]
