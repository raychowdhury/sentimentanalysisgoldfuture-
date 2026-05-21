"""Working-order tracker — paper.

Holds LIMIT / STOP orders that have NOT yet filled. Mirrors positions.py:
a flat JSON list persisted to working_orders.json. Market orders never land
here — they fill immediately through oms.place_order.

An order fills when the current mark crosses its trigger:
  - BUY  LIMIT  fills when mark <= limit_price
  - SELL LIMIT  fills when mark >= limit_price
  - BUY  STOP   fills when mark >= stop_price
  - SELL STOP   fills when mark <= stop_price
"""

from __future__ import annotations

import json
from pathlib import Path

PROJECT = Path("/Users/ray/Dev/Sentiment analysis projtect")
WORKING_FILE = PROJECT / "outputs/trading_platform/working_orders.json"


def _load() -> list[dict]:
    if not WORKING_FILE.exists():
        return []
    try:
        return json.loads(WORKING_FILE.read_text())
    except Exception:
        return []


def _save(orders: list[dict]) -> None:
    WORKING_FILE.parent.mkdir(parents=True, exist_ok=True)
    WORKING_FILE.write_text(json.dumps(orders, indent=2, default=str))


def all() -> list[dict]:
    return _load()


def add(order: dict) -> None:
    o = _load()
    o.append(order)
    _save(o)


def remove(order_id: str) -> dict | None:
    o = _load()
    out = None
    keep: list[dict] = []
    for x in o:
        if x.get("order_id") == order_id:
            out = x
        else:
            keep.append(x)
    _save(keep)
    return out


def clear() -> None:
    _save([])


def is_triggered(order: dict, mark: float) -> bool:
    """True when `mark` crosses the order's trigger price."""
    side = order.get("side")
    otype = order.get("order_type")
    if otype == "LIMIT":
        px = order.get("limit_price")
        if px is None:
            return False
        return mark <= px if side == "buy" else mark >= px
    if otype == "STOP":
        px = order.get("stop_price")
        if px is None:
            return False
        return mark >= px if side == "buy" else mark <= px
    return False
