"""Order management system — paper.

State machine: NEW → WORKING → FILLED | REJECTED | CANCELLED
Persists to orders.jsonl (append-only).

Public entry points:
  - place_paper_order(fire_dict)      → routes a fire through risk + broker
  - close_position_at_horizon(pos)    → simulated horizon-bar exit
  - close_position_at_stop(pos)       → 1R adverse stop-out exit
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from trading_platform import audit, broker, positions, risk
from trading_platform.broker import COMMISSION_PER_RT, DOLLAR_PER_R

PROJECT = Path("/Users/ray/Dev/Sentiment analysis projtect")
ORDERS_LOG = PROJECT / "outputs/trading_platform/orders.jsonl"
FILLS_LOG = PROJECT / "outputs/trading_platform/fills.jsonl"
ACCOUNT_FILE = PROJECT / "outputs/trading_platform/account.json"

PAPER_BALANCE_DEFAULT = 100_000.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(rec, default=str) + "\n")


def _account() -> dict:
    if not ACCOUNT_FILE.exists():
        a = {
            "broker": broker.broker_name(),
            "connected": broker.is_connected(),
            "paper_balance": PAPER_BALANCE_DEFAULT,
            "starting_balance": PAPER_BALANCE_DEFAULT,
            "realized_pnl": 0.0,
        }
        ACCOUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
        ACCOUNT_FILE.write_text(json.dumps(a, indent=2, default=str))
        return a
    try:
        return json.loads(ACCOUNT_FILE.read_text())
    except Exception:
        return {"broker": broker.broker_name(), "connected": False,
                "paper_balance": PAPER_BALANCE_DEFAULT,
                "starting_balance": PAPER_BALANCE_DEFAULT,
                "realized_pnl": 0.0}


def _save_account(a: dict) -> None:
    ACCOUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
    ACCOUNT_FILE.write_text(json.dumps(a, indent=2, default=str))


def account_status() -> dict:
    return _account()


def place_paper_order(fire: dict) -> dict:
    """Route a fire (dict from outcomes JSONL/pending JSON) to paper broker.

    Required fire fields: signal_id, symbol, rule, direction, entry_close, atr,
    horizon_bars, settle_eta_utc.
    """
    order_id = f"ord-{uuid.uuid4().hex[:12]}"
    side = "buy" if fire.get("direction", 0) > 0 else "sell"
    qty = max(1, int(fire.get("qty", 1)))
    manual = bool(fire.get("manual", False))
    proposed_risk_r = 1.0

    open_pos = positions.open_positions()
    # Manual ticket orders use the permissive paper caps so the user can size
    # and stack freely; automated signal fires keep the strict 1-contract caps.
    if manual:
        allowed, reason = risk.precheck_manual(open_pos, qty, fire["symbol"])
    else:
        allowed, reason = risk.precheck(open_pos, proposed_risk_r, fire["symbol"])

    if not allowed:
        rec = {
            "order_id": order_id,
            "signal_id": fire["signal_id"],
            "rule": fire["rule"],
            "symbol": fire["symbol"],
            "side": side,
            "qty": qty,
            "state": "REJECTED",
            "ts": _now(),
            "reject_reason": reason,
        }
        _append(ORDERS_LOG, rec)
        audit.log("order_rejected", rec)
        return rec

    decision_price = float(fire["entry_close"])
    atr = float(fire["atr"])
    fill = broker.synth_entry_fill(order_id, fire["signal_id"],
                                   fire["symbol"], side, qty,
                                   decision_price, atr)
    rec = {
        "order_id": order_id,
        "signal_id": fire["signal_id"],
        "rule": fire["rule"],
        "symbol": fire["symbol"],
        "side": side,
        "qty": qty,
        "state": "FILLED",
        "decision_price": decision_price,
        "fill_price": fill.fill_price,
        "atr": atr,
        "ts": _now(),
        "fill_id": fill.fill_id,
        "horizon_bars": fire.get("horizon_bars", 12),
        "settle_eta_utc": fire.get("settle_eta_utc"),
    }
    _append(ORDERS_LOG, rec)
    _append(FILLS_LOG, fill.__dict__)
    audit.log("order_filled", rec)

    pos = {
        "position_id": f"pos-{uuid.uuid4().hex[:12]}",
        "order_id": order_id,
        "signal_id": fire["signal_id"],
        "rule": fire["rule"],
        "symbol": fire["symbol"],
        "side": side,
        "qty": qty,
        "entry_price": fill.fill_price,
        "atr": atr,
        "stop_price": fill.fill_price - atr if side == "buy"
                                  else fill.fill_price + atr,
        # User-specified TP/SL (paper UI) — independent of the atr risk-stop.
        "take_profit": fire.get("take_profit"),
        "stop_loss": fire.get("stop_loss"),
        "horizon_eta_utc": fire.get("settle_eta_utc"),
        "open_ts": _now(),
        "fwd_r_signed_settled": fire.get("fwd_r_signed"),
    }
    positions.add(pos)
    audit.log("position_opened", pos)
    return rec


def place_manual_order(symbol: str, side: str, qty: int,
                       decision_price: float, atr: float,
                       note: str = "manual",
                       take_profit: float | None = None,
                       stop_loss: float | None = None) -> dict:
    """Manual order entry — bypasses signal consumer; still passes risk engine."""
    sid = f"manual-{uuid.uuid4().hex[:8]}"
    fire = {
        "signal_id": sid,
        "symbol": symbol,
        "rule": f"manual_{note}",
        "direction": 1 if side == "buy" else -1,
        "entry_close": float(decision_price),
        "atr": float(atr),
        "qty": max(1, int(qty)),
        "manual": True,
        "horizon_bars": None,
        "settle_eta_utc": None,
        "take_profit": take_profit,
        "stop_loss": stop_loss,
    }
    return place_paper_order(fire)


def close_position(position_id: str, exit_price: float,
                   exit_reason: str = "horizon") -> dict | None:
    pos = positions.remove(position_id)
    if pos is None:
        return None
    side = pos["side"]
    fill = broker.synth_exit_fill(pos["order_id"], pos["signal_id"],
                                  pos["symbol"], side, pos["qty"],
                                  exit_price, pos["atr"], exit_reason)
    qty = max(1, int(pos.get("qty", 1)))
    pnl_per_unit = (fill.fill_price - pos["entry_price"]) * (
        1 if side == "buy" else -1
    )
    realized_r = pnl_per_unit / pos["atr"]
    # Scale by contract count: each contract = 1R × $/R, commission per contract.
    realized_dollars = realized_r * DOLLAR_PER_R * qty - COMMISSION_PER_RT * qty
    rec = {
        "position_id": position_id,
        "signal_id": pos["signal_id"],
        "rule": pos["rule"],
        "symbol": pos["symbol"],
        "side": side,
        "qty": qty,
        "entry_price": pos["entry_price"],
        "exit_price": fill.fill_price,
        "atr": pos["atr"],
        "realized_r": round(realized_r, 4),
        "realized_dollars": round(realized_dollars, 2),
        "exit_reason": exit_reason,
        "fill_id": fill.fill_id,
        "close_ts": _now(),
    }
    _append(FILLS_LOG, fill.__dict__)
    audit.log("position_closed", rec)

    a = _account()
    a["realized_pnl"] = round(a.get("realized_pnl", 0.0) + realized_dollars, 2)
    a["paper_balance"] = round(a.get("paper_balance", PAPER_BALANCE_DEFAULT)
                               + realized_dollars, 2)
    _save_account(a)
    risk.realize(realized_r * qty, realized_dollars)
    _append(TRADES_LOG, rec)
    return rec


# ─── Paper-trading UI layer (manual ticket, working orders, mark-to-market) ──
# Additive: existing signal→order flow above is untouched. Everything below
# powers the TradingView-style manual paper-trading page.

from trading_platform import working_orders  # noqa: E402

TRADES_LOG = PROJECT / "outputs/trading_platform/trades.jsonl"


def _atr_from_inputs(price: float, stop_loss: float | None) -> float:
    """Derive an ATR proxy for the risk/stop model.

    If the user gave a stop-loss, ATR = |entry − SL| so 1R == the user's risk.
    Otherwise fall back to 0.4% of price (a typical daily ATR fraction).
    """
    if stop_loss is not None and stop_loss > 0:
        d = abs(price - stop_loss)
        if d > 1e-9:
            return d
    return max(abs(price) * 0.004, 1e-6)


def place_order(symbol: str, side: str, order_type: str, qty: int,
                mark: float, limit_price: float | None = None,
                stop_price: float | None = None,
                take_profit: float | None = None,
                stop_loss: float | None = None,
                tif: str = "DAY") -> dict:
    """Unified paper order entry for the manual ticket.

    MARKET → immediate fill at `mark` (through risk engine + broker).
    LIMIT / STOP → stored as a working order; fills later when mark crosses.
    """
    side = "buy" if str(side).lower() in ("buy", "long") else "sell"
    order_type = str(order_type).upper()
    qty = max(1, int(qty))

    if order_type == "MARKET":
        atr = _atr_from_inputs(float(mark), stop_loss)
        return place_manual_order(symbol, side, qty, float(mark), atr,
                                  note="ticket",
                                  take_profit=take_profit, stop_loss=stop_loss)

    # Working order (LIMIT / STOP)
    order_id = f"ord-{uuid.uuid4().hex[:12]}"
    rec = {
        "order_id": order_id,
        "signal_id": f"manual-{uuid.uuid4().hex[:8]}",
        "rule": "manual_ticket",
        "symbol": symbol,
        "side": side,
        "order_type": order_type,
        "qty": qty,
        "limit_price": float(limit_price) if limit_price else None,
        "stop_price": float(stop_price) if stop_price else None,
        "take_profit": float(take_profit) if take_profit else None,
        "stop_loss": float(stop_loss) if stop_loss else None,
        "tif": tif,
        "state": "WORKING",
        "ts": _now(),
    }
    working_orders.add(rec)
    _append(ORDERS_LOG, rec)
    audit.log("order_working", rec)
    return rec


def cancel_working_order(order_id: str) -> dict | None:
    rec = working_orders.remove(order_id)
    if rec is None:
        return None
    rec = {**rec, "state": "CANCELED", "cancel_ts": _now()}
    _append(ORDERS_LOG, rec)
    audit.log("order_canceled", rec)
    return rec


def check_working_fills(symbol: str, mark: float) -> list[dict]:
    """Fill any working order on `symbol` whose trigger the mark has crossed."""
    filled: list[dict] = []
    for o in working_orders.all():
        if o.get("symbol") != symbol:
            continue
        if working_orders.is_triggered(o, float(mark)):
            working_orders.remove(o["order_id"])
            atr = _atr_from_inputs(float(mark), o.get("stop_loss"))
            rec = place_manual_order(
                symbol, o["side"], int(o.get("qty", 1)), float(mark), atr,
                note="working_fill",
                take_profit=o.get("take_profit"), stop_loss=o.get("stop_loss"))
            filled.append(rec)
    return filled


def check_position_exits(symbol: str, mark: float) -> list[dict]:
    """Auto-close open positions on `symbol` when mark hits their TP or SL."""
    closed: list[dict] = []
    for pos in positions.open_positions():
        if pos.get("symbol") != symbol:
            continue
        side = pos.get("side")
        tp = pos.get("take_profit")
        sl = pos.get("stop_loss")
        hit_reason = None
        if side == "buy":
            if tp is not None and mark >= tp:
                hit_reason = "take_profit"
            elif sl is not None and mark <= sl:
                hit_reason = "stop_loss"
        else:  # sell / short
            if tp is not None and mark <= tp:
                hit_reason = "take_profit"
            elif sl is not None and mark >= sl:
                hit_reason = "stop_loss"
        if hit_reason:
            rec = close_position(pos["position_id"], float(mark),
                                 exit_reason=hit_reason)
            if rec:
                closed.append(rec)
    return closed


def working_orders_list() -> list[dict]:
    return working_orders.all()


def trades_history(n: int = 200) -> list[dict]:
    if not TRADES_LOG.exists():
        return []
    out: list[dict] = []
    with TRADES_LOG.open() as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    return out[-n:][::-1]  # newest first


def reset_account() -> dict:
    """Wipe paper state back to a fresh account. Logs/history are archived
    by truncation — positions, working orders, account and risk all reset."""
    a = {
        "broker": broker.broker_name(),
        "connected": broker.is_connected(),
        "paper_balance": PAPER_BALANCE_DEFAULT,
        "starting_balance": PAPER_BALANCE_DEFAULT,
        "realized_pnl": 0.0,
    }
    _save_account(a)
    positions._save([])
    working_orders.clear()
    for p in (ORDERS_LOG, FILLS_LOG, TRADES_LOG):
        try:
            if p.exists():
                p.unlink()
        except Exception:
            pass
    try:
        risk.STATE_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    audit.log("account_reset", {"by": "ui"})
    return a
