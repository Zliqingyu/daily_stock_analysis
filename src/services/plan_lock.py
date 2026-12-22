"""Locked trade plans for DSA positions.

The LLM re-generates take-profit/stop-loss on every run, which makes the
targets drift with price and turns "hold and hope" into an automated
behaviour.  This module keeps the first plan for a symbol and only allows
the stop to move up (never down) and the target to move up (never down).

ATR helpers are intentionally dependency-free: they are used for validation
and can later replace subjective "previous high / round number" targets.
"""
import json
import math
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


def atr_levels_from_bars(highs, lows, closes, reference_price: float = 0.0):
    """ATR levels in unadjusted quote units.

    Some daily-bar sources return front-adjusted (qfq) prices.  A reference
    unadjusted close (usually the portfolio snapshot price) rescales the whole
    series so the emitted trigger prices match what the user sees in the
    broker app.  Returns None when data is insufficient or non-finite.
    """
    try:
        closes = [_num(x) for x in closes]
        highs = [_num(x) for x in highs]
        lows = [_num(x) for x in lows]
        if not closes:
            return None
        last = closes[-1]
        if reference_price <= 0 or last <= 0:
            # qfq bars without a raw reference would emit broker prices that
            # do not match the quote screen; refuse instead of guessing.
            return None
        factor = reference_price / last
        closes = [x * factor for x in closes]
        highs = [x * factor for x in highs]
        lows = [x * factor for x in lows]
        atr = atr_from_prices(highs, lows, closes)
        entry = closes[-1]
        if not all(math.isfinite(x) for x in (atr, entry)) or atr <= 0 or entry <= 0:
            return None
        stop, tp = atr_boundaries(entry, atr)
        if not all(math.isfinite(x) for x in (stop, tp)) or stop <= 0 or tp <= entry:
            return None
        return round(stop, 2), round(tp, 2)
    except (TypeError, ValueError, IndexError):
        return None


def requires_technical_levels(entry: float, stop: float, tp: float) -> bool:
    """A tradable plan must carry both protective levels; fill missing ones."""
    return _num(entry) > 0 and (_num(stop) <= 0 or _num(tp) <= 0)


def validate_plan(entry: float, stop: float, tp: float, atr: float = 0.0,
                  min_rr: float = 1.3, require_tp: bool = True) -> List[str]:
    warnings: List[str] = []
    entry, stop, tp = _num(entry), _num(stop), _num(tp)
    if entry <= 0 or stop <= 0 or (require_tp and tp <= 0):
        return ["点位缺失"]
    if stop >= entry:
        warnings.append("止损高于买入价")
    if 0 < tp <= entry:
        warnings.append("止盈低于买入价")
    if stop < entry:
        if tp > 0:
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


def should_alert_buy(entry: float, stop: float, tp: float,
                     min_gap: float = 0.03, min_rr: float = 1.3):
    """Return (ok, reason) for a buy-price alert.

    The report generator filters weak setups at order time, but the intraday
    alert script used to fire on any raw entry price.  Reapply the same gap
    and RR rules here so a 43.00/42.50 pair cannot shout "buy" and "stop"
    within one morning.
    """
    entry, stop, tp = _num(entry), _num(stop), _num(tp)
    if entry <= 0 or stop <= 0:
        return False, "点位缺失"
    if stop >= entry:
        return False, "止损高于买入价"
    gap = (entry - stop) / entry
    if gap < min_gap:
        return False, f"买点-止损间距仅 {gap * 100:.1f}%（<{min_gap * 100:.0f}%），抑制买入提醒"
    if tp > entry:
        rr = (tp - entry) / (entry - stop)
        if rr < min_rr:
            return False, f"RR 不足({rr:.2f}<{min_rr})，抑制买入提醒"
    return True, ""


def alert_decisions(level: Dict[str, Any], price: float, state: Dict[str, Any],
                    *, is_add: bool = False):
    """Decide which alerts may fire for one level at the current price.

    Stop is checked before buy: once the stop triggers, the buy alert is
    suppressed even if the price had also crossed the buy point earlier.
    For an existing position, the add alert uses a tighter 1.5% minimum
    entry-stop gap; this lets a valid "hold and add on pullback" plan fire
    without loosening the 3% rule for fresh entries.
    """
    entry = _num(level.get("entry"))
    stop = _num(level.get("stop"))
    tp = _num(level.get("tp"))
    price = _num(price)
    stopped = bool(state.get("stop"))

    buy_ok, reason = False, ""
    if not stopped and not state.get("entry") and entry > 0 and price <= entry:
        buy_ok, reason = should_alert_buy(
            entry, stop, tp, min_gap=0.015 if is_add else 0.03)

    return {
        "buy": buy_ok,
        "stop": bool(stop > 0 and not stopped and price < stop),
        "tp": bool(tp > 0 and not state.get("tp") and price >= tp),
        "reason": reason,
    }


def lock_action(stored_action: str, proposed_action: str, stored_score: float,
                proposed_score: float, days_held: int, min_days: int = 3,
                min_swing: float = 5.0):
    """Keep a buy/sell direction stable for at least min_days.

    A flip is only allowed after the position has been held long enough and
    the LLM score moved by at least min_swing points. This prevents the daily
    "buy -> hold -> buy" churn that caused false orders.
    """
    stored_action = str(stored_action or "").strip()
    proposed_action = str(proposed_action or "").strip()
    if not stored_action:
        return proposed_action, "首次建仓"
    if stored_action == proposed_action:
        return stored_action, "方向一致"
    if int(days_held or 0) < min_days:
        return stored_action, f"方向锁定（持有{days_held}日<{min_days}日）"
    swing = abs(_num(proposed_score) - _num(stored_score))
    if swing < min_swing:
        return stored_action, f"方向锁定（评分变动{swing:.1f}<{min_swing}）"
    return proposed_action, f"方向解锁（持有{days_held}日，评分变动{swing:.1f}）"


def breakout_confirmed(close: float, resistance: float, volume: float,
                       avg_volume: float, min_break: float = 0.01,
                       vol_mult: float = 1.2):
    """Reject false breakouts: close must clear resistance by >1% with volume."""
    close, resistance = _num(close), _num(resistance)
    volume, avg_volume = _num(volume), _num(avg_volume)
    if resistance <= 0:
        return False, "阻力位缺失"
    if (close / resistance - 1) < min_break:
        return False, f"收盘突破不足{min_break * 100:.0f}%，视为假突破"
    if avg_volume > 0 and volume < avg_volume * vol_mult:
        return False, f"量能不足5日均量{vol_mult:.1f}倍，视为假突破"
    return True, ""


def position_size_guard(entry: float, stop: float, cash: float, equity: float,
                        max_risk: float = 0.01, max_position: float = 0.30):
    """Hard risk rules for A-share cash accounts."""
    entry, stop = _num(entry), _num(stop)
    cash, equity = _num(cash), _num(equity)
    if entry <= 0 or stop <= 0:
        return ["点位缺失"]
    if stop >= entry:
        return ["止损高于买入价"]
    lots = int(cash // entry // 100)
    warnings = []
    if lots < 1:
        warnings.append("现金不足一手，不出单")
    else:
        risk = lots * (entry - stop) * 100
        if equity > 0 and risk > equity * max_risk:
            warnings.append(f"单笔风险{risk:.0f}元超过账户{max_risk * 100:.0f}%")
    if equity > 0 and entry * 100 > equity * max_position:
        warnings.append(f"单只标的一手超过总仓位{max_position * 100:.0f}%")
    return warnings


def display_advice_with_lock(advice: str, locks: Dict[str, Any], code: str, today: str) -> str:
    """Override LLM advice with an active direction lock for display."""
    entry = (locks or {}).get(str(code))
    if not isinstance(entry, dict):
        return advice
    until = str(entry.get("until") or "")
    if not until or until < today:
        return advice
    action = str(entry.get("action") or "")
    if action == "买入":
        return "买入（锁定）"
    if action == "卖出":
        return "卖出锁定（30日）"
    return advice


def action_lock_blocks_buy(locks: Dict[str, Any], code: str, today: str) -> bool:
    """True when a recent stop/sell lock is still active for this symbol."""
    entry = (locks or {}).get(str(code))
    if not isinstance(entry, dict):
        return False
    if str(entry.get("action") or "") != "卖出":
        return False
    until = str(entry.get("until") or "")
    return bool(until and until >= today)


def filter_levels_for_locking(levels: Any, held_codes: Any = None) -> list:
    """Keep only levels backed by a holding or a real buy plan.

    A report-level stop/tp on a stock the user does not hold is an observation,
    not an executable plan; locking it creates stale sell locks.
    """
    held = {str(code).strip() for code in (held_codes or ())}
    kept = []
    for level in levels or []:
        code = str((level or {}).get("code") or "").strip()
        if code in held or _num((level or {}).get("entry")) > 0:
            kept.append(level)
    return kept


def prune_stale_locks(locks: Dict[str, Any], held_codes: Any = None) -> Dict[str, Any]:
    """Drop locks that have neither a current holding nor a buy plan."""
    held = {str(code).strip() for code in (held_codes or ())}
    return {
        code: entry for code, entry in (locks or {}).items()
        if str(code).strip() in held or _num((entry or {}).get("entry")) > 0
    }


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
