from scripts.price_alert_email import rotation_scope


def test_rotation_scope_on_rebalance_day():
    plan = {"is_rebalance_day": True,
            "target_shares": {"600036": 0, "601288": 200, "603501": 100}}
    held = {"600036": 200, "003816": 5700}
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


def test_rotation_scope_without_plan():
    rebalance, buy, sell, outside = rotation_scope(None, {"600036": 200})
    assert rebalance is None
    assert buy == sell == outside == set()
