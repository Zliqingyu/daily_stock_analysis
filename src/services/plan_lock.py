"""Locked trade plans for DSA positions.

The LLM re-generates take-profit/stop-loss on every run, which makes the
targets drift with price and turns "hold and hope" into an automated
behaviour.  This module keeps the first plan for a symbol and only allows
the stop to move up (never down) and the target to move up (never down).

ATR helpers are intentionally dependency-free: they are used for validation
and can later replace subjective "previous high / round number" targets.
"""
import json
import os
from typing import Any, Dict, List, Optional


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def merge_locked_plan(stored: Optional[Dict[str, Any]], proposed: Dict[str, Any]) -> Dict[str, float]:
    """Merge a freshly proposed plan with the stored locked plan.

    Rules:
      * stop loss never moves down;
      * take profit never moves down;
      * buy point may refresh (it is a pending order, not a position);
      * first record simply locks the proposed values.
    """
    entry = _num(proposed.get("entry"))
    stop = _num(proposed.get("stop"))
    tp = _num(proposed.get("tp"))

    if not stored:
        return {"entry": entry, "stop": stop, "tp": tp}

    old_stop = _num(stored.get("stop"))
    old_tp = _num(stored.get("tp"))
    if old_stop > 0:
        stop = max(old_stop, stop) if stop > 0 else old_stop
    if old_tp > 0:
        tp = max(old_tp, tp) if tp > 0 else old_tp
    return {"entry": entry, "stop": stop, "tp": tp}


def atr_from_prices(highs: List[float], lows: List[float], closes: List[float], period: int = 14) -> float:
    """Average True Range from daily high/low/close arrays."""
    if len(highs) < period + 1 or len(lows) < period + 1 or len(closes) < period + 1:
        return 0.0
    true_ranges = []
    for i in range(-period, 0):
        high = _num(highs[i])
        low = _num(lows[i])
        prev_close = _num(closes[i - 1])
        true_ranges.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    return sum(true_ranges) / period


def atr_boundaries(entry: float, atr: float, stop_mult: float = 1.5, tp_mult: float = 2.5):
    return round(entry - stop_mult * atr, 4), round(entry + tp_mult * atr, 4)


def validate_plan(entry: float, stop: float, tp: float, atr: float = 0.0, min_rr: float = 1.3) -> List[str]:
    warnings: List[str] = []
    entry, stop, tp = _num(entry), _num(stop), _num(tp)
    if entry <= 0 or stop <= 0 or tp <= 0:
        return ["点位缺失"]
    if stop >= entry:
        warnings.append("止损高于买入价")
    if tp <= entry:
        warnings.append("止盈低于买入价")
    if stop < entry:
        rr = (tp - entry) / (entry - stop)
        if rr < min_rr:
            warnings.append(f"RR 不足({rr:.2f}<{min_rr})")
        if atr > 0 and (entry - stop) < atr:
            warnings.append("止损过紧(不足1ATR)")
    return warnings


def apply_locks_to_levels(levels: List[Dict[str, Any]], locks: Dict[str, Any]):
    """Overlay locked stop/tp onto extracted price-alert levels.

    Returns (levels, locks).  The buy point is allowed to refresh from the
    latest report; only the exit plan is locked.
    """
    updated = []
    for level in levels or []:
        item = dict(level)
        code = str(item.get("code") or "").strip()
        if code:
            proposed = {
                "entry": item.get("entry", 0),
                "stop": item.get("stop", 0),
                "tp": item.get("tp", 0),
            }
            merged = merge_locked_plan(locks.get(code), proposed)
            item["stop"] = merged["stop"]
            item["tp"] = merged["tp"]
            if merged["stop"] > 0 or merged["tp"] > 0:
                locks[code] = merged
        updated.append(item)
    return updated, locks


def load_locks(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_locks(path: str, locks: Dict[str, Any]) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(locks, handle, ensure_ascii=False, indent=2)
