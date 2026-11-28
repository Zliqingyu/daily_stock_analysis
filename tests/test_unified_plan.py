from scripts import unified_plan as up


def test_build_plan_buy_and_protect_only(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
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
    """A rotation-only buy has no report take-profit; it must not be downgraded."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "locks.json")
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
