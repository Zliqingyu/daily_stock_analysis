from scripts import unified_plan as up


def test_build_plan_buy_and_protect_only():
    rotation = {
        "as_of": "2026-11-27", "is_rebalance_day": True,
        "target_shares": {"600036": 300, "601288": 200},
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


def test_render_markdown_includes_priority():
    md = up.render_markdown(
        {"as_of": "2026-11-27", "is_rebalance_day": False,
         "tech_weight": 0.2, "bank_weight": 0.4,
         "bond_weight": 0.4, "cash_weight": 0.0},
        [])
    assert "最高优先级" in md
    assert "非调仓日" in md
