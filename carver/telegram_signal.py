"""
Carver strategy → Telegram signal sender.

Reads TG_BOT_TOKEN + TG_CHAT_ID from env (already configured for
order_flow_engine notifier). Formats Carver trade with entry / stop /
take-profit / exit + outcome and posts via Telegram Bot API.

Sends silently skip when env vars unset, so this is safe in CI/tests.
"""

from __future__ import annotations

import os
import logging
from typing import Any

import requests

from carver import engine, registry

logger = logging.getLogger(__name__)

_TG_API = "https://api.telegram.org/bot{token}/sendMessage"
_TIMEOUT = 15


def telegram_configured() -> bool:
    return bool(os.getenv("TG_BOT_TOKEN") and os.getenv("TG_CHAT_ID"))


def _esc(s) -> str:
    """Escape Telegram HTML-mode special chars: & < >."""
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _format_trade(unit_id: str, unit_name: str, instrument: str,
                  trade: dict, status: str) -> str:
    """Build a human-readable Telegram HTML-mode signal message."""
    side  = "🟢 LONG" if trade["direction"] == "long" else "🔴 SHORT"
    out   = trade["outcome"].upper()
    rrcls = "✅" if trade["rr_ratio"] >= 1.5 else "⚠️"
    pnl_pct = trade["return_pct"]
    pnl_emoji = "💰" if pnl_pct > 0 else "💸" if pnl_pct < 0 else "➖"

    lines = [
        f"📡 <b>Carver Signal — {_esc(unit_id)}</b>",
        f"<i>{_esc(unit_name)}</i>",
        f"Instrument: <code>{_esc(instrument)}</code>",
        "",
        f"{side}   #{trade['idx']}   <code>{trade['entry_date']} → {trade['exit_date']}</code>",
        f"  ▸ ENTRY:  <code>{trade['entry_price']:.2f}</code>",
        f"  ▸ STOP:   <code>{trade['stop_price']:.2f}</code>",
        f"  ▸ TARGET: <code>{trade['target_price']:.2f}</code>",
        f"  ▸ RR: <code>{trade['rr_ratio']:.2f}</code> {rrcls}",
        f"  ▸ EXIT:   <code>{trade['exit_price']:.2f}</code>  ({_esc(out)})",
    ]

    if "legs" in trade:
        L = trade["legs"]
        lines += [
            "",
            "<b>Legs:</b>",
            f"  BUY  <code>{_esc(L['buy']['name']):>6}</code> @ "
            f"<code>{L['buy']['entry']:.2f}</code> → <code>{L['buy']['exit']:.2f}</code>",
            f"  SELL <code>{_esc(L['sell']['name']):>6}</code> @ "
            f"<code>{L['sell']['entry']:.2f}</code> → <code>{L['sell']['exit']:.2f}</code>",
            f"  💵 P&amp;L (1 contract): <b>${L['total_pnl_usd']:+,.2f}</b>",
        ]

    lines += [
        "",
        f"{pnl_emoji} Return: <b>{pnl_pct:+.2f}%</b>  ·  R: <code>{trade['r_multiple']:.2f}</code>",
        f"Bars held: <code>{trade['bars']}</code>  ·  MFE/MAE: "
        f"<code>+{trade['mfe_pct']:.2f}%</code> / <code>{trade['mae_pct']:.2f}%</code>",
        "",
        f"<i>status: {_esc(status)}</i>",
    ]
    return "\n".join(lines)


def _post(text: str) -> bool:
    token = os.getenv("TG_BOT_TOKEN")
    chat  = os.getenv("TG_CHAT_ID")
    if not token or not chat:
        return False
    url = _TG_API.format(token=token)
    chat_ids = [c.strip() for c in str(chat).split(",") if c.strip()]
    ok = True
    for cid in chat_ids:
        try:
            r = requests.post(url, json={
                "chat_id": cid,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }, timeout=_TIMEOUT)
            if r.status_code >= 400:
                logger.warning(
                    "telegram send to %s failed %s: %s",
                    cid, r.status_code, r.text[:200])
                ok = False
        except Exception as e:
            logger.warning("telegram error to %s: %s", cid, e)
            ok = False
    return ok


def send_strategy_signal(strategy_id: str,
                         instrument: str = "ES",
                         lookback_days: int = 365,
                         trade_idx: int | None = None) -> dict:
    """
    Run detail backtest for `strategy_id`, pick a trade (default: latest),
    format it, and post to Telegram.

    Returns: {sent, configured, strategy_id, trade_idx, status, note}.
    """
    out: dict[str, Any] = {
        "sent": False,
        "configured": telegram_configured(),
        "strategy_id": strategy_id,
        "trade_idx": trade_idx,
        "status": "unknown",
        "note": "",
    }
    unit = registry.by_id(strategy_id)
    if unit is None:
        out["status"] = "unknown_strategy"
        out["note"]   = f"no such strategy {strategy_id}"
        return out

    detail = engine.run_backtest_detail(strategy_id, instrument, lookback_days)
    out["status"] = detail["status"]
    if detail["status"] != "ok":
        out["note"] = detail.get("note") or detail["status"]
        return out

    trades = detail.get("trades") or []
    if not trades:
        out["note"] = ("multi-asset / portfolio strategy — no per-trade signals "
                       "available for Telegram")
        return out

    if trade_idx is None:
        trade = trades[-1]                  # latest
    else:
        match = [t for t in trades if t["idx"] == trade_idx]
        if not match:
            out["note"] = f"trade #{trade_idx} not found ({len(trades)} trades)"
            return out
        trade = match[0]

    out["trade_idx"] = trade["idx"]

    if not telegram_configured():
        out["note"] = "TG_BOT_TOKEN / TG_CHAT_ID not set in env"
        return out

    msg = _format_trade(strategy_id, unit.name, instrument, trade, detail["status"])
    out["sent"] = _post(msg)
    if not out["sent"]:
        out["note"] = "telegram post failed (see server logs)"
    return out
