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
