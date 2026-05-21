"""Flask blueprint for trading platform dashboard.

Routes:
  GET  /trading-platform                       — main dashboard
  GET  /api/trading-platform/status            — aggregate status JSON
  POST /api/trading-platform/arm/<rule>        — arm a rule
  POST /api/trading-platform/disarm/<rule>     — disarm a rule
  POST /api/trading-platform/kill/engage       — engage kill switch
  POST /api/trading-platform/kill/disengage    — disengage kill switch
  POST /api/trading-platform/consume-pending   — manually run signal consumer
  POST /api/trading-platform/close-position/<id> — manual close at last price

Mounts via order_flow-style register(app) call from app.py.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from flask import jsonify, render_template, request

from trading_platform import (
    audit,
    broker,
    oms,
    positions,
    risk,
    signal_consumer,
    strategy_registry,
)

PROJECT = Path("/Users/ray/Dev/Sentiment analysis projtect")


def live_mark(symbol: str) -> float | None:
    """Lowest-latency mark for `symbol`: MBP-1 mid (Live SDK) → 1m tail close.

    Returns None when no price source is available (feed off / off-hours with
    no cached bar)."""
    try:
        from order_flow_engine.src import realtime_databento_live as rdl
        q = rdl.get_best_quote(symbol)
        if q and q.get("bid") and q.get("ask"):
            return round((float(q["bid"]) + float(q["ask"])) / 2, 4)
    except Exception:
        pass
    try:
        from order_flow_engine.src import ingest
        bar = ingest.get_latest_bar(symbol, "1m")
        if bar and bar.get("Close") is not None:
            return float(bar["Close"])
    except Exception:
        pass
    return None


_TICKER_STARTED = False


def _start_mark_ticker(interval: float = 3.0) -> None:
    """Background daemon: advance the mark for every symbol that has an open
    position or a working order, triggering limit/stop fills and TP/SL exits
    even when no browser tab is driving the page. Idle when nothing is live."""
    global _TICKER_STARTED
    if _TICKER_STARTED:
        return
    _TICKER_STARTED = True

    def _loop():
        while True:
            try:
                syms = {p.get("symbol") for p in positions.open_positions()}
                syms |= {o.get("symbol") for o in oms.working_orders_list()}
                for sym in filter(None, syms):
                    mark = live_mark(sym)
                    if mark is None or mark <= 0:
                        continue
                    oms.check_working_fills(sym, mark)
                    oms.check_position_exits(sym, mark)
            except Exception:
                pass
            time.sleep(interval)

    threading.Thread(target=_loop, name="paper-mark-ticker",
                     daemon=True).start()


def _orders_tail(n: int = 50) -> list[dict]:
    p = PROJECT / "outputs/trading_platform/orders.jsonl"
    if not p.exists():
        return []
    out: list[dict] = []
    with p.open() as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    return out[-n:]


def _aggregate_status() -> dict:
    return {
        "broker": {
            "name": broker.broker_name(),
            "connected": broker.is_connected(),
        },
        "account": oms.account_status(),
        "risk": risk.status(),
        "strategies": strategy_registry.get_state(),
        "open_positions": positions.open_positions(),
        "working_orders": oms.working_orders_list(),
        "trades": oms.trades_history(200),
        "recent_orders": _orders_tail(50),
        "recent_audit": audit.tail(50),
    }


def register(app) -> None:
    _start_mark_ticker()

    @app.route("/trading-platform")
    def trading_platform_view():
        return render_template(
            "trading_platform/dashboard.html",
            status=_aggregate_status(),
        )

    @app.route("/api/trading-platform/status")
    def trading_platform_status():
        return jsonify(_aggregate_status())

    @app.route("/api/trading-platform/quote")
    def trading_platform_quote():
        """Lowest-latency mark for the paper UI (MBP-1 mid → 1m tail)."""
        sym = request.args.get("symbol", "ESM6").strip().upper()
        mark = live_mark(sym)
        return jsonify({"symbol": sym, "mark": mark,
                        "source": "mbp-1" if mark is not None else "none"})

    @app.route("/api/trading-platform/arm/<rule>", methods=["POST"])
    def trading_platform_arm(rule):
        return jsonify(strategy_registry.arm(rule))

    @app.route("/api/trading-platform/disarm/<rule>", methods=["POST"])
    def trading_platform_disarm(rule):
        return jsonify(strategy_registry.disarm(rule))

    @app.route("/api/trading-platform/kill/engage", methods=["POST"])
    def trading_platform_kill_engage():
        risk.engage_kill_switch(by=request.args.get("by", "ui"))
        return jsonify({"engaged": True})

    @app.route("/api/trading-platform/kill/disengage", methods=["POST"])
    def trading_platform_kill_disengage():
        risk.disengage_kill_switch(by=request.args.get("by", "ui"))
        return jsonify({"engaged": False})

    @app.route("/api/trading-platform/consume-pending", methods=["POST"])
    def trading_platform_consume_pending():
        return jsonify(signal_consumer.consume_pending())

    @app.route("/api/trading-platform/consume-settled-tail", methods=["POST"])
    def trading_platform_consume_settled():
        n = int(request.args.get("n", "50"))
        return jsonify(signal_consumer.consume_settled_tail(n=n))

    @app.route("/api/trading-platform/manual-order", methods=["POST"])
    def trading_platform_manual_order():
        symbol = request.args.get("symbol", "ESM6")
        side = request.args.get("side", "buy")
        qty = int(request.args.get("qty", "1"))
        price = float(request.args.get("price", "0"))
        atr = float(request.args.get("atr", "1"))
        rec = oms.place_manual_order(symbol, side, qty, price, atr,
                                     note=request.args.get("note", "manual"))
        return jsonify(rec)

    @app.route("/api/trading-platform/close-position/<pos_id>",
               methods=["POST"])
    def trading_platform_close_position(pos_id):
        pos = positions.find_by_signal_id(pos_id)
        if pos is None:
            for p in positions.open_positions():
                if p.get("position_id") == pos_id:
                    pos = p
                    break
        if pos is None:
            return jsonify({"error": "position not found"}), 404
        exit_price = float(request.args.get("price", pos["entry_price"]))
        rec = oms.close_position(pos["position_id"], exit_price,
                                 exit_reason=request.args.get("reason",
                                                              "manual"))
        return jsonify(rec)

    # ─── TradingView-style paper-trading ticket ─────────────────────────────

    @app.route("/api/trading-platform/order", methods=["POST"])
    def trading_platform_order():
        b = request.get_json(silent=True) or {}
        try:
            mark = float(b.get("mark") or b.get("price") or 0)
        except (TypeError, ValueError):
            mark = 0.0
        if mark <= 0:
            return jsonify({"error": "missing or invalid mark price"}), 400
        try:
            qty = int(b.get("qty", 1))
        except (TypeError, ValueError):
            qty = 1

        def _num(k):
            v = b.get(k)
            try:
                return float(v) if v not in (None, "", 0, "0") else None
            except (TypeError, ValueError):
                return None

        rec = oms.place_order(
            symbol=b.get("symbol", "ESM6"),
            side=b.get("side", "buy"),
            order_type=b.get("order_type", "MARKET"),
            qty=qty, mark=mark,
            limit_price=_num("limit_price"),
            stop_price=_num("stop_price"),
            take_profit=_num("take_profit"),
            stop_loss=_num("stop_loss"),
            tif=b.get("tif", "DAY"),
        )
        return jsonify({"order": rec, "status": _aggregate_status()})

    @app.route("/api/trading-platform/cancel-order/<order_id>",
               methods=["POST"])
    def trading_platform_cancel_order(order_id):
        rec = oms.cancel_working_order(order_id)
        if rec is None:
            return jsonify({"error": "working order not found"}), 404
        return jsonify({"order": rec, "status": _aggregate_status()})

    @app.route("/api/trading-platform/working-orders")
    def trading_platform_working_orders():
        return jsonify(oms.working_orders_list())

    @app.route("/api/trading-platform/mark", methods=["POST"])
    def trading_platform_mark():
        """Push the current mark for a symbol → trigger working-order fills
        and TP/SL position exits, then return refreshed status."""
        b = request.get_json(silent=True) or {}
        symbol = b.get("symbol", "ESM6")
        try:
            mark = float(b.get("mark") or b.get("price") or 0)
        except (TypeError, ValueError):
            mark = 0.0
        filled, closed = [], []
        if mark > 0:
            filled = oms.check_working_fills(symbol, mark)
            closed = oms.check_position_exits(symbol, mark)
        return jsonify({
            "filled": filled, "closed": closed,
            "status": _aggregate_status(),
        })

    @app.route("/api/trading-platform/reset", methods=["POST"])
    def trading_platform_reset():
        oms.reset_account()
        return jsonify({"reset": True, "status": _aggregate_status()})
