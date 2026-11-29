import pytest

from src.services.plan_lock import (
    atr_boundaries,
    atr_from_prices,
    load_locks,
    merge_locked_plan,
    save_locks,
    validate_plan,
)


def test_merge_locked_plan_initializes_from_report():
    proposed = {"entry": 43.10, "stop": 42.50, "tp": 45.50}
    merged = merge_locked_plan(None, proposed)
    assert merged["stop"] == 42.50
    assert merged["tp"] == 45.50
    assert merged["entry"] == 43.10


def test_merge_locked_plan_never_lowers_stop():
    stored = {"entry": 43.10, "stop": 42.50, "tp": 45.50}
    proposed = {"entry": 43.30, "stop": 42.00, "tp": 45.80}
    merged = merge_locked_plan(stored, proposed)
    assert merged["stop"] == 42.50, "stop must never move down"
    assert merged["tp"] == 45.80, "raising tp after price rises is allowed"


def test_merge_locked_plan_never_lowers_take_profit():
    stored = {"entry": 43.10, "stop": 42.50, "tp": 45.50}
    proposed = {"entry": 42.90, "stop": 42.60, "tp": 44.00}
    merged = merge_locked_plan(stored, proposed)
    assert merged["stop"] == 42.60, "stop may move up"
    assert merged["tp"] == 45.50, "tp must never move down"


def test_atr_from_prices_constant_range():
    highs = [11.0] * 20
    lows = [9.0] * 20
    closes = [10.0] * 20
    assert atr_from_prices(highs, lows, closes, period=14) == pytest.approx(2.0)


def test_atr_boundaries_and_validation():
    stop, tp = atr_boundaries(100.0, 2.0, stop_mult=1.5, tp_mult=2.5)
    assert stop == pytest.approx(97.0)
    assert tp == pytest.approx(105.0)
    assert validate_plan(100.0, 97.5, 105.0, atr=2.0) == []
    warnings = validate_plan(100.0, 99.0, 101.0, atr=2.0)
    assert any("RR" in w for w in warnings)
    assert any("止损过紧" in w for w in warnings)


def test_lock_file_roundtrip(tmp_path):
    path = tmp_path / "locks.json"
    locks = {"600036": {"entry": 43.10, "stop": 42.50, "tp": 45.50}}
    save_locks(str(path), locks)
    assert load_locks(str(path)) == locks


def test_apply_locks_to_levels_prevents_drift():
    from src.services.plan_lock import apply_locks_to_levels

    levels = [{"code": "600036", "entry": 43.10, "stop": 42.50, "tp": 45.50}]
    locks = {}
    levels1, locks = apply_locks_to_levels(levels, locks)
    assert levels1[0]["stop"] == 42.50
    assert levels1[0]["tp"] == 45.50

    drifted = [{"code": "600036", "entry": 42.90, "stop": 42.00, "tp": 44.00}]
    levels2, locks = apply_locks_to_levels(drifted, locks)
    assert levels2[0]["stop"] == 42.50, "alert stop must stay locked"
    assert levels2[0]["tp"] == 45.50, "alert tp must stay locked"


def test_should_alert_buy_rejects_tight_entry_stop_gap():
    from src.services.plan_lock import should_alert_buy

    ok, reason = should_alert_buy(43.00, 42.50, 45.80)
    assert ok is False
    assert "间距" in reason or "gap" in reason


def test_should_alert_buy_accepts_proper_gap_and_rr():
    from src.services.plan_lock import should_alert_buy

    ok, reason = should_alert_buy(43.00, 41.50, 46.00)
    assert ok is True, reason


def test_alert_decisions_cancel_buy_after_stop():
    from src.services.plan_lock import alert_decisions

    level = {"code": "600036", "entry": 43.00, "stop": 42.50, "tp": 45.80}
    at_entry = alert_decisions(level, 42.98, {})
    assert at_entry["buy"] is False
    assert at_entry["stop"] is False

    at_stop = alert_decisions(level, 42.47, {"entry": True})
    assert at_stop["stop"] is True
    assert at_stop["buy"] is False, "a stop must cancel any earlier buy alert"


def test_direction_lock_holds_until_score_swing_and_days():
    from src.services.plan_lock import lock_action

    action, reason = lock_action("买入", "持有", 60, 55, days_held=1)
    assert action == "买入"
    assert "锁定" in reason

    action, reason = lock_action("买入", "卖出", 60, 57, days_held=5)
    assert action == "买入", "score swing below threshold must not flip"

    action, reason = lock_action("买入", "卖出", 60, 52, days_held=5, min_swing=5)
    assert action == "卖出" or "平局" in reason  # 60->52 swing=8 >=5


def test_breakout_confirmation_requires_close_and_volume():
    from src.services.plan_lock import breakout_confirmed

    ok, reason = breakout_confirmed(101.2, 100, 1200, 1000)
    assert ok is True, reason

    ok, reason = breakout_confirmed(100.5, 100, 1200, 1000)
    assert ok is False
    assert "1%" in reason

    ok, reason = breakout_confirmed(101.2, 100, 800, 1000)
    assert ok is False
    assert "量能" in reason


def test_position_size_guard():
    from src.services.plan_lock import position_size_guard

    warnings = position_size_guard(10.0, 9.0, cash=1000, equity=10000)
    assert warnings == []

    warnings = position_size_guard(10.0, 9.0, cash=500, equity=10000)
    assert any("一手" in w or "现金" in w for w in warnings)

    warnings = position_size_guard(10.0, 9.0, cash=5000, equity=10000)
    assert any("1%" in w for w in warnings)


def test_action_lock_blocks_buy_during_cooldown():
    from src.services.plan_lock import action_lock_blocks_buy

    locks = {"600036": {"action": "卖出", "until": "2026-12-27"}}
    assert action_lock_blocks_buy(locks, "600036", "2026-11-27") is True
    assert action_lock_blocks_buy(locks, "600036", "2026-12-28") is False


def test_display_advice_respects_action_lock():
    from src.services.plan_lock import display_advice_with_lock

    locks = {"600036": {"action": "买入", "until": "2026-11-30"}}
    assert display_advice_with_lock("持有", locks, "600036", "2026-11-27") == "买入（锁定）"

    locks2 = {"600036": {"action": "卖出", "until": "2026-12-27"}}
    assert display_advice_with_lock("买入", locks2, "600036", "2026-11-27") == "卖出锁定（30日）"


def test_atr_levels_require_raw_reference_price():
    from src.services.plan_lock import atr_levels_from_bars

    highs = [10.5] * 20
    lows = [9.5] * 20
    closes = [10.0] * 20
    # No raw reference means qfq units are unverifiable; refuse to quote levels.
    assert atr_levels_from_bars(highs, lows, closes, reference_price=0) is None
    levels = atr_levels_from_bars(highs, lows, closes, reference_price=10.0)
    assert levels and levels[0] < 10.0 < levels[1]



def test_requires_technical_levels():
    from src.services.plan_lock import requires_technical_levels

    assert requires_technical_levels(10.0, 0.0, 0.0) is True
    assert requires_technical_levels(10.0, 9.5, 0.0) is True
    assert requires_technical_levels(10.0, 9.5, 11.0) is False
    assert requires_technical_levels(0.0, 0.0, 0.0) is False


def test_lock_writer_skips_non_held_levels_without_entry():
    from src.services.plan_lock import filter_levels_for_locking

    levels = [
        {"code": "600021", "entry": 0.0, "stop": 10.17, "tp": 0.0},
        {"code": "160644", "entry": 0.0, "stop": 1.24, "tp": 1.33},
        {"code": "600036", "entry": 43.0, "stop": 42.5, "tp": 46.0},
        {"code": "601288", "entry": 7.78, "stop": 7.54, "tp": 8.06},
    ]
    kept = filter_levels_for_locking(levels, {"600036"})
    assert [item["code"] for item in kept] == ["600036", "601288"]


def test_prune_stale_locks_drops_non_held_without_entry():
    from src.services.plan_lock import prune_stale_locks

    locks = {
        "600021": {"entry": 0.0, "stop": 10.17, "tp": 0.0},
        "160644": {"entry": 0.0, "stop": 1.24, "tp": 1.33},
        "600036": {"entry": 43.0, "stop": 42.5, "tp": 46.0},
        "601288": {"entry": 7.78, "stop": 7.54, "tp": 8.06},
    }
    kept = prune_stale_locks(locks, {"600036"})
    assert set(kept) == {"600036", "601288"}
