from datetime import date

from scripts.price_alert_email import (
    allow_entry_alert, rotation_scope, load_unified_levels,
)
from src.services.plan_lock import alert_decisions


def test_allow_entry_alert_empty_position_only_buys():
    assert allow_entry_alert("", 0) is True
    assert allow_entry_alert("买入", 0) is True
    assert allow_entry_alert("持有", 0) is False
    assert allow_entry_alert("持仓保护", 0) is False
    assert allow_entry_alert("加仓", 0) is False


def test_allow_entry_alert_held_position_allows_add():
    for action in ("买入", "加仓", "持有", "持仓保护", ""):
        assert allow_entry_alert(action, 100) is True
    assert allow_entry_alert("观望", 100) is False
    assert allow_entry_alert("回避", 100) is False


def test_held_position_add_alert_uses_pullback_entry():
    level = {"entry": 4.76, "stop": 4.68, "tp": 5.20}
    decision = alert_decisions(level, 4.75, {}, is_add=True)
    assert decision["buy"] is True
    assert decision["stop"] is False
    assert allow_entry_alert("持仓保护", 100) is True


def test_fresh_entry_keeps_three_percent_gap_rule():
    level = {"entry": 4.76, "stop": 4.68, "tp": 5.20}
    decision = alert_decisions(level, 4.75, {}, is_add=False)
    assert decision["buy"] is False


def test_stop_still_blocks_add():
    level = {"entry": 4.76, "stop": 4.68, "tp": 5.20}
    decision = alert_decisions(level, 4.60, {})
    assert decision["buy"] is False
    assert decision["stop"] is True


def test_rotation_scope_on_rebalance_day():
    plan = {"is_rebalance_day": True, "equity": 50_000, "threshold": 0.05,
            "target_shares": {"600036": 0, "601288": 200, "603501": 100},
            "target_values": {"600036": 0, "601288": 1600, "603501": 2000},
            "reference_prices": {"600036": 40, "601288": 8, "603501": 20}}
    held = {"600036": {"qty": 200}, "003816": {"qty": 5700}}
    rebalance, buy, sell, outside = rotation_scope(plan, held)
    assert rebalance is True
    assert buy == {"601288", "603501"}
    assert sell == {"600036"}
    assert outside == {"003816"}


def test_rotation_scope_non_rebalance_suppresses_buys():
    plan = {"is_rebalance_day": False, "target_shares": {"601288": 200}}
    held = {"600036": 200}
    rebalance, buy, sell, outside = rotation_scope(plan, held)
    assert rebalance is False
    assert buy == set()
    assert sell == set()
    assert outside == {"600036"}


def test_rotation_scope_frozen_plan_suppresses_intraday_trades():
    plan = {"is_rebalance_day": True, "gate_status": "闸门不可用，冻结调仓",
            "equity": 50_000, "threshold": 0.05,
            "target_shares": {"601288": 200},
            "target_values": {"601288": 1600},
            "reference_prices": {"601288": 8}}
    held = {"601288": {"qty": 0}, "003816": {"qty": 5700}}
    rebalance, buy, sell, outside = rotation_scope(plan, held)
    assert rebalance is False
    assert buy == set()
    assert sell == set()
    assert outside == {"003816"}


def test_unified_levels_are_loaded(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "unified_plan.json").write_text(
        '{"rotation": {"as_of": "' + date.today().isoformat() + '"},'
        '"actions": [{"code":"600036","name":"招商银行","entry":42.0,'
        '"stop":41.0,"take_profit":45.0,"action":"买入"}]}', encoding="utf-8")
    monkeypatch.setattr("scripts.price_alert_email.HOME", tmp_path)
    levels = load_unified_levels()
    assert len(levels) == 1
    assert levels[0]["entry"] == 42.0


def test_rotation_scope_reads_dict_holdings():
    plan = {"is_rebalance_day": True, "threshold": 0.05, "equity": 50_000,
            "target_shares": {"600036": 300, "601288": 200},
            "target_values": {"600036": 12_000, "601288": 2_000}}
    held = {"600036": {"qty": 100, "cost": 42.0}}
    rebalance, buy, sell, outside = rotation_scope(plan, held)
    assert rebalance is True
    assert "600036" in buy
    assert "601288" in buy
    assert not sell
    assert outside == set()


def test_rotation_scope_without_plan():
    rebalance, buy, sell, outside = rotation_scope(None, {"600036": 200})
    assert rebalance is None
    assert buy == sell == outside == set()
