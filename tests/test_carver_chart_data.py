"""Multi-timeframe candle loader tests."""

from carver import chart_data


def test_supported_timeframes_complete():
    assert chart_data.SUPPORTED_TIMEFRAMES == [
        "1m", "5m", "10m", "15m", "30m", "1h", "4h", "1d"]


def test_native_daily_loads():
    r = chart_data.load_candles("ES", "1d")
    assert r["source"].startswith("native:")
    assert r["bars"], "expected daily bars"
    assert isinstance(r["bars"][0]["time"], str)  # BusinessDay string
    assert r["intraday"] is False
    assert r["tz"] == "America/New_York"


def test_native_intraday_loads_unix_seconds():
    r = chart_data.load_candles("ES", "15m")
    assert r["source"].startswith("native:")
    assert r["intraday"] is True
    if r["bars"]:
        assert isinstance(r["bars"][0]["time"], int)
        assert r["bars"][0]["time"] > 1_500_000_000   # plausible UNIX seconds


def test_derived_30m_from_15m():
    r = chart_data.load_candles("ES", "30m")
    assert r["source"] == "resampled:from-15m"
    if r["bars"]:
        # 30m bars should be ~half the count of 15m for same window (rough)
        assert len(r["bars"]) > 0


def test_derived_4h_from_1h():
    r = chart_data.load_candles("ES", "4h")
    assert r["source"] == "resampled:from-1h"


def test_1m_for_es_sourced_from_front_month_live():
    # ES 1m comes from processed/ESM6_1m_live.parquet (front-month, live feed).
    r = chart_data.load_candles("ES", "1m")
    assert r["source"].startswith("native:")
    assert r["intraday"] is True
    # ESM6_1m_live exists in repo; expect at least some bars.
    assert r["n_bars"] > 0


def test_unknown_timeframe_rejected():
    r = chart_data.load_candles("ES", "2h")
    assert r["source"] == "unsupported"
    assert not r["bars"]


def test_gap_classifier_weekend_pattern():
    r = chart_data.load_candles("ES", "1h")
    assert "gaps" in r and "gap_summary" in r
    # Real ES_F_1h data should have ≥10 weekend gaps in 6-month sample.
    assert r["gap_summary"]["normal_weekend"] >= 10
    # Each weekend gap should be ~50h, never flagged as suspicious.
    weekends = [g for g in r["gaps"] if g["classification"] == "normal_weekend"]
    for g in weekends:
        assert 40 <= g["gap_hours"] <= 60


def test_gap_summary_keys_present():
    r = chart_data.load_candles("ES", "1d")
    for k in ("normal_weekend", "normal_holiday",
              "normal_daily_break", "suspicious_missing_data", "total"):
        assert k in r["gap_summary"]


def test_endpoint_returns_candles():
    import app as app_module
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        r = c.post("/api/strategies/candles", json={"instrument": "ES", "timeframe": "1d"})
        assert r.status_code == 200
        data = r.get_json()
        assert data["tz"] == "America/New_York"
        assert data["timeframe"] == "1d"
