"""Telegram-signal smoke tests for Carver strategies."""

import pytest

from carver import telegram_signal


def test_unknown_strategy_returns_unknown(monkeypatch):
    monkeypatch.delenv("TG_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TG_CHAT_ID",   raising=False)
    r = telegram_signal.send_strategy_signal("S99")
    assert r["status"] == "unknown_strategy"
    assert r["sent"] is False


def test_deferred_strategy_does_not_send(monkeypatch):
    monkeypatch.setenv("TG_BOT_TOKEN", "x")
    monkeypatch.setenv("TG_CHAT_ID",   "y")
    r = telegram_signal.send_strategy_signal("S26")
    assert r["status"] == "deferred"
    assert r["sent"] is False


def test_skips_when_env_unset(monkeypatch):
    monkeypatch.delenv("TG_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TG_CHAT_ID",   raising=False)
    r = telegram_signal.send_strategy_signal("S05")
    assert r["configured"] is False
    assert r["sent"] is False
    assert "TG_BOT_TOKEN" in (r["note"] or "")


def test_format_trade_includes_entry_stop_target():
    sample = {
        "idx": 7, "direction": "long",
        "entry_date": "2026-01-15", "exit_date": "2026-01-20",
        "entry_price": 6500.0, "exit_price": 6550.0,
        "stop_price": 6450.0, "target_price": 6650.0,
        "rr_ratio": 3.0, "outcome": "target", "bars": 5,
        "return_pct": 0.77, "r_multiple": 1.54,
        "mfe_pct": 1.2, "mae_pct": -0.3,
    }
    msg = telegram_signal._format_trade("S05", "Fast EWMAC", "ES", sample, "ok")
    for token in ("ENTRY", "STOP", "TARGET", "EXIT", "6500", "6450", "6650",
                  "Fast EWMAC", "S05", "LONG"):
        assert token in msg


def test_format_trade_spread_includes_legs():
    sample = {
        "idx": 1, "direction": "long",
        "entry_date": "2026-01-15", "exit_date": "2026-01-15",
        "entry_price": -3.0, "exit_price": -2.0,
        "stop_price": -50.0, "target_price": 40.0,
        "rr_ratio": 1.5, "outcome": "time", "bars": 1,
        "return_pct": 0.02, "r_multiple": 0.1,
        "mfe_pct": 0.5, "mae_pct": -0.1,
        "legs": {
            "buy":  {"name": "ES_F", "entry": 6500, "exit": 6510, "pts": 10, "pnl_usd": 500},
            "sell": {"name": "ESM6", "entry": 6503, "exit": 6512, "pts": -9, "pnl_usd": -450},
            "total_pnl_usd": 50.0, "point_value": 50.0,
        },
    }
    msg = telegram_signal._format_trade("S30", "Calendar", "ES", sample, "ok")
    assert "Legs:" in msg
    assert "ES_F" in msg and "ESM6" in msg
    assert "$+50" in msg


def test_endpoint_handles_missing_id():
    import app as app_module
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        r = c.post("/api/strategies/telegram/send", json={})
        assert r.status_code == 400


def test_status_endpoint(monkeypatch):
    import app as app_module
    app_module.app.config["TESTING"] = True
    monkeypatch.delenv("TG_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TG_CHAT_ID",   raising=False)
    with app_module.app.test_client() as c:
        r = c.get("/api/strategies/telegram/status")
        assert r.status_code == 200
        assert r.get_json()["configured"] is False
