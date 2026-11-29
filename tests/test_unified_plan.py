import json
from datetime import date

from scripts import unified_plan as up


def test_build_plan_buy_and_protect_only(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    monkeypatch.setattr(up, "ACTION_LOCKS_PATH", tmp_path / "action_locks.json")
    rotation = {
        "as_of": "2026-11-27", "is_rebalance_day": True,
        "target_shares": {"600036": 300, "601288": 600},
    }
    levels = [
        {"code": "600036", "name": "招商银行", "entry": 42.0, "stop": 40.0, "tp": 46.0},
        {"code": "601288", "name": "农业银行", "entry": 7.5, "stop": 7.0, "tp": 8.5},
    ]
    actions = up.build_plan(rotation, levels, cash=50_000,
                            holdings={"600036": {"qty": 100, "price": 42.5}})
    by_code = {a["code"]: a for a in actions}
    assert by_code["600036"]["action"] == "买入"
    assert by_code["600036"]["quantity"] == 200
    assert by_code["601288"]["quantity"] > 0

    rotation["is_rebalance_day"] = False
    actions = up.build_plan(rotation, levels, cash=50_000,
                            holdings={"600036": {"qty": 100, "price": 42.5}})
    assert all(a["action"] == "持仓保护" for a in actions)


def test_missing_report_price_keeps_manual_action(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    rotation = {"is_rebalance_day": True, "threshold": 0.05,
                "target_shares": {"511260": 100}}
    actions = up.build_plan(rotation, [], 50_000, {})
    assert actions
    assert actions[0]["action"] == "暂缓"
    assert actions[0]["quantity"] == 100


def test_buy_with_entry_and_stop_but_no_take_profit_is_executable(tmp_path, monkeypatch):
    """A rotation-only buy gets a technical TP without triggering report RR gating."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    monkeypatch.setattr(up, "ACTION_LOCKS_PATH", tmp_path / "action_locks.json")
    monkeypatch.setattr(up, "atr_levels", lambda code, price=0: (40.0, 46.0))
    rotation = {
        "is_rebalance_day": True, "threshold": 0.05,
        "target_shares": {"600036": 300},
        "target_values": {"600036": 12_600},
        "reference_prices": {"600036": 42.0},
    }
    levels = [{"code": "600036", "name": "招商银行", "entry": 42.0, "stop": 40.0, "tp": 0.0}]

    actions = up.build_plan(rotation, levels, cash=50_000, holdings={})

    assert len(actions) == 1
    assert actions[0]["action"] == "买入"
    assert actions[0]["quantity"] == 300


def test_buy_with_stop_above_entry_stays_deferred_without_take_profit(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    rotation = {
        "is_rebalance_day": True, "threshold": 0.05,
        "target_shares": {"600036": 300},
        "target_values": {"600036": 12_600},
        "reference_prices": {"600036": 42.0},
    }
    levels = [{"code": "600036", "entry": 42.0, "stop": 43.0, "tp": 0.0}]

    actions = up.build_plan(rotation, levels, cash=50_000, holdings={})

    assert actions[0]["action"] == "暂缓"


def test_low_score_holding_gets_technical_take_profit(tmp_path, monkeypatch):
    """A held low-score stock with only a report stop still gets a TP level."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    monkeypatch.setattr(up, "atr_levels", lambda code, price=0: (4.41, 4.91))
    report = tmp_path / "report.md"
    report.write_text("## ⚪ 中国广核 (003816)\n- 理由: 跌破4.45清仓。\n",
                      encoding="utf-8")

    levels = up.fallback_levels_from_report(str(report), ["003816"], set())
    assert levels[0]["stop"] == 4.45
    assert levels[0]["tp"] == 4.91

    actions = up.build_plan({"is_rebalance_day": False}, levels, 50_000,
                            {"003816": {"qty": 5700, "price": 4.62}})
    assert actions[0]["action"] == "持仓保护"
    assert actions[0]["take_profit"] == 4.91


def test_holding_without_any_report_level_gets_atr_protection(tmp_path, monkeypatch):
    """A low-score holding with no numeric stop still gets protective levels."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    monkeypatch.setattr(up, "atr_levels",
                        lambda code, price=0: (4.41, 4.91))
    report = tmp_path / "report.md"
    report.write_text("⚪ 低分观察（暂无操作价值）: 中国广核(003816) 48分\n",
                      encoding="utf-8")

    levels = up.fallback_levels_from_report(
        str(report), {"003816": {"qty": 5700, "price": 4.62}}, set())
    assert levels[0]["stop"] == 4.41
    assert levels[0]["tp"] == 4.91


def test_atr_take_profit_below_stop_or_price_is_skipped(tmp_path, monkeypatch):
    """Contradictory protective levels must never be emitted."""
    monkeypatch.setattr(up, "atr_levels", lambda code, price=0: (4.41, 4.50))
    report = tmp_path / "report.md"
    report.write_text("## ⚪ 中国广核 (003816)\n- 理由: 跌破4.45清仓。\n",
                      encoding="utf-8")

    levels = up.fallback_levels_from_report(
        str(report), {"003816": {"qty": 5700, "price": 4.62}}, set())
    assert levels[0]["stop"] == 4.45
    assert levels[0]["tp"] == 0.0


def test_render_markdown_is_clean():
    md = up.render_markdown(
        {"as_of": "2026-11-27", "is_rebalance_day": False,
         "tech_weight": 0.2, "bank_weight": 0.4,
         "bond_weight": 0.4, "cash_weight": 0.0},
        [])
    assert "今日执行清单" in md
    assert "非调仓日" in md
    assert "唯一权威" not in md
    assert "不作为独立买卖指令" not in md


def test_frozen_plan_shows_gate_status_and_no_buy_sell_actions(tmp_path, monkeypatch):
    """A gate freeze must survive even if an older plan says rebalance day."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    rotation = {
        "as_of": "2026-11-29", "is_rebalance_day": True,
        "gate_status": "闸门不可用，冻结调仓", "gate_policy": "freeze",
        "target_shares": {"600036": 300, "601288": 100},
        "target_values": {"600036": 12_600, "601288": 750},
        "reference_prices": {"600036": 42, "601288": 7.5},
    }
    levels = [{"code": "600036", "name": "招商银行", "entry": 42, "stop": 40, "tp": 46}]
    holdings = {"600036": {"qty": 100, "price": 42.5}}

    actions = up.build_plan(rotation, levels, 50_000, holdings)
    md = up.render_markdown(rotation, actions)

    assert "闸门不可用，冻结调仓" in md
    assert all(a["action"] == "持仓保护" for a in actions)
    assert not any(a["action"] in ("买入", "卖出", "暂缓") for a in actions)


def test_buy_without_any_report_level_gets_atr_protection(tmp_path, monkeypatch):
    """A rotation-only buy that never appeared in the LLM report still gets levels."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    monkeypatch.setattr(up, "atr_levels", lambda code, price=0: (3.40, 3.80))
    rotation = {
        "is_rebalance_day": True, "threshold": 0.05,
        "target_shares": {"600016": 200},
        "target_values": {"600016": 704},
        "reference_prices": {"600016": 3.52},
    }
    actions = up.build_plan(rotation, [], 50_000, {})
    assert len(actions) == 1
    assert actions[0]["action"] == "买入"
    assert actions[0]["stop"] == 3.40
    assert actions[0]["take_profit"] == 3.80
    assert "技术保护位(ATR)" in actions[0]["basis"]



def test_buy_without_levels_is_deferred(tmp_path, monkeypatch):
    """Never emit a zero-protection buy; technical fallback failure defers it."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    monkeypatch.setattr(up, "atr_levels", lambda code, price=0: None)
    rotation = {
        "is_rebalance_day": True, "threshold": 0.05,
        "target_shares": {"600016": 200}, "target_values": {"600016": 704},
        "reference_prices": {"600016": 3.52},
    }
    actions = up.build_plan(rotation, [], 50_000, {})
    assert actions[0]["action"] == "暂缓"
    assert "点位" in actions[0]["basis"] or "参考价" in actions[0]["basis"]


def test_atr_levels_are_anchored_to_plan_entry(tmp_path, monkeypatch):
    """Technical levels must bracket the plan entry, not a different quote."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    seen = {}

    def fake_atr(code, price=0):
        seen["price"] = price
        return (price - 0.8, price + 1.2)

    monkeypatch.setattr(up, "atr_levels", fake_atr)
    rotation = {
        "is_rebalance_day": True, "threshold": 0.05,
        "target_shares": {"600016": 200}, "target_values": {"600016": 780},
        "reference_prices": {"600016": 4.20},
    }
    levels = [{"code": "600016", "name": "民生银行", "entry": 3.90, "stop": 0, "tp": 0}]
    actions = up.build_plan(rotation, levels, 50_000, {})
    assert seen["price"] == 3.90
    action = actions[0]
    if action["action"] == "买入":
        assert action["stop"] < 3.90 < action["take_profit"]


def test_final_levels_are_revalidated_after_atr_fill(tmp_path, monkeypatch):
    """A stale 'missing level' warning must not persist, but RR still gates."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    monkeypatch.setattr(up, "atr_levels", lambda code, price=0: (price - 0.32, price + 0.38))
    rotation = {
        "is_rebalance_day": True, "threshold": 0.05,
        "target_shares": {"600016": 200}, "target_values": {"600016": 704},
        "reference_prices": {"600016": 3.52},
    }
    levels = [{"code": "600016", "name": "民生银行", "entry": 3.52, "stop": 0, "tp": 3.80}]
    actions = up.build_plan(rotation, levels, 50_000, {})
    assert actions[0]["action"] == "暂缓"
    assert "RR" in actions[0]["basis"]
    assert "点位缺失" not in actions[0]["basis"]


def _locked_buy_inputs(monkeypatch, tmp_path, as_of, until):
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "plan_locks.json")
    action_path = tmp_path / "action_locks.json"
    action_path.write_text(json.dumps(
        {"600036": {"action": "卖出", "until": until}}), encoding="utf-8")
    monkeypatch.setattr(up, "ACTION_LOCKS_PATH", action_path)
    rotation = {
        "is_rebalance_day": True, "threshold": 0.05,
        "target_shares": {"600036": 300},
        "target_values": {"600036": 12_600},
        "reference_prices": {"600036": 42.0},
    }
    if as_of is not None:
        rotation["as_of"] = as_of
    levels = [{"code": "600036", "name": "招商银行", "entry": 42.0,
               "stop": 40.0, "tp": 46.0}]
    return rotation, levels


def test_active_sell_lock_blocks_rotation_buy(tmp_path, monkeypatch):
    """An active sell lock at execution time must not emit a buy action."""
    from datetime import timedelta
    rotation, levels = _locked_buy_inputs(
        monkeypatch, tmp_path, "2020-01-01",
        (date.today() + timedelta(days=5)).isoformat())

    actions = up.build_plan(
        rotation, levels, 50_000, {"600036": {"qty": 100, "price": 42.5}})

    assert not any(a["action"] == "买入" for a in actions)
    assert actions[0]["action"] == "暂缓"
    assert "冷却" in actions[0]["basis"]


def test_expired_sell_lock_allows_buy(tmp_path, monkeypatch):
    """A lock already expired at execution time does not block a buy."""
    rotation, levels = _locked_buy_inputs(
        monkeypatch, tmp_path, date.today().isoformat(), "2020-01-31")

    actions = up.build_plan(
        rotation, levels, 50_000, {"600036": {"qty": 100, "price": 42.5}})

    assert actions[0]["action"] == "买入"


def test_sell_lock_falls_back_to_today_without_as_of(tmp_path, monkeypatch):
    """Without as_of, the lock cutoff is today's date."""
    rotation, levels = _locked_buy_inputs(
        monkeypatch, tmp_path, None, "2020-01-31")

    class FakeDate:
        @staticmethod
        def today():
            return date(2026, 11, 29)

    monkeypatch.setattr(up, "date", FakeDate)
    actions = up.build_plan(
        rotation, levels, 50_000, {"600036": {"qty": 100, "price": 42.5}})

    assert actions[0]["action"] == "买入"


def test_sell_locked_buy_does_not_consume_cash(tmp_path, monkeypatch):
    """A deferred cooldown buy must not reserve cash for later targets."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
    action_path = tmp_path / "action_locks.json"
    action_path.write_text(json.dumps(
        {"600036": {"action": "卖出", "until": "2099-12-31"}}), encoding="utf-8")
    monkeypatch.setattr(up, "ACTION_LOCKS_PATH", action_path)
    rotation = {
        "as_of": date.today().isoformat(), "is_rebalance_day": True, "threshold": 0.05,
        "target_shares": {"600036": 300, "601288": 600},
        "target_values": {"600036": 12600, "601288": 4716},
        "reference_prices": {"600036": 42.0, "601288": 7.86},
    }
    levels = [
        {"code": "600036", "entry": 42.0, "stop": 40.0, "tp": 46.0},
        {"code": "601288", "entry": 7.86, "stop": 7.4, "tp": 8.6},
    ]
    actions = up.build_plan(rotation, levels, 13_000, {})
    locked = next(a for a in actions if a["code"] == "600036")
    other = next(a for a in actions if a["code"] == "601288")
    assert locked["action"] == "暂缓"
    assert other["action"] == "买入" and other["quantity"] == 600
