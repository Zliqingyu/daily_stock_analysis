def test_trading_assistant_prompts_include_three_modules_and_guardrails():
    from scripts.trading_assistant import build_trading_assistant_prompts

    portfolio = {
        "positions": [
            {"symbol": "600036", "quantity": 200, "avg_cost": 43.28,
             "last_price": 42.31, "market_value_base": 8462.0},
        ],
        "cash": 759.11,
    }
    trades = [
        {"symbol": "600036", "trade_date": "2026-11-20", "side": "BUY",
         "quantity": 200, "price": 43.28},
        {"symbol": "600036", "trade_date": "2026-11-26", "side": "SELL",
         "quantity": 200, "price": 42.50},
    ]
    text = build_trading_assistant_prompts(portfolio, trades, "2026-11-27")

    assert "持仓风控经理" in text
    assert "交易复盘分析器" in text
    assert "每日交易计划" in text
    assert "600036" in text
    assert "759.11" in text
    for guard in ("假突破", "假下单", "当天买入又卖出"):
        assert guard in text


def test_fallback_rotation_without_actions_is_not_labelled_authoritative():
    from scripts.trading_assistant import build_trading_assistant_prompts

    rotation = {
        "as_of": "2026-11-27",
        "is_rebalance_day": True,
        "target_shares": {"600036": 200, "601166": 300},
    }
    text = build_trading_assistant_prompts(
        {"positions": [], "cash": 1000.0}, [], "2026-11-27", rotation)

    assert "target_shares" in text
    assert "actions 数组是唯一权威买卖清单" not in text


def test_unified_rotation_with_actions_keeps_authority_clause():
    from scripts.trading_assistant import build_trading_assistant_prompts

    rotation = {
        "as_of": "2026-11-27",
        "is_rebalance_day": True,
        "target_shares": {"600036": 200},
        "actions": [{"symbol": "600036", "action": "BUY", "quantity": 200}],
    }
    text = build_trading_assistant_prompts(
        {"positions": [], "cash": 1000.0}, [], "2026-11-27", rotation)

    assert "actions 数组是唯一权威买卖清单" in text


def test_frozen_plan_is_not_labelled_authoritative_buy_sell_list():
    from scripts.trading_assistant import build_trading_assistant_prompts

    rotation = {
        "as_of": "2026-11-29", "is_rebalance_day": True,
        "gate_status": "闸门不可用，冻结调仓",
        "actions": [{"code": "600036", "action": "买入", "quantity": 100}],
    }
    text = build_trading_assistant_prompts(
        {"positions": [], "cash": 1000.0}, [], "2026-11-29", rotation)

    assert "闸门不可用，冻结调仓，本清单只保留持仓保护" in text
    assert "actions 数组是唯一权威买卖清单" not in text
    assert "若上方标注闸门冻结，则今日只输出持仓保护，不产生任何调仓买卖单" in text


def test_stale_unified_plan_falls_back_to_fresh_rotation(tmp_path, monkeypatch):
    from datetime import date

    import scripts.trading_assistant as ta

    (tmp_path / "reports").mkdir()
    monkeypatch.setattr(ta, "HOME", tmp_path)
    monkeypatch.setattr(ta, "load_portfolio", lambda: {"positions": [], "cash": 0})
    monkeypatch.setattr(ta, "load_trades", lambda: [])
    monkeypatch.setattr(ta, "load_unified_plan", lambda: {
        "as_of": "2026-01-01",
        "target_shares": {"600000": 100},
        "actions": [{"symbol": "600000", "action": "BUY", "quantity": 100}],
    })
    fresh = {"as_of": date.today().isoformat(),
             "is_rebalance_day": True, "target_shares": {"600036": 200}}
    monkeypatch.setattr(ta, "load_rotation_plan", lambda: fresh)

    captured = {}

    def capture(portfolio, trades, today, rotation=None):
        captured["rotation"] = rotation
        return "text"

    monkeypatch.setattr(ta, "build_trading_assistant_prompts", capture)
    ta.main()

    assert captured["rotation"]["target_shares"] == {"600036": 200}
    assert captured["rotation"]["actions"] == [
        {"symbol": "600000", "action": "BUY", "quantity": 100}]
    assert captured["rotation"].get("gate_status")


def test_load_portfolio_uses_total_cash_field(monkeypatch):
    import scripts.trading_assistant as ta

    class DummyPS:
        def get_portfolio_snapshot(self, include_realtime=False):
            return {"accounts": [{"total_cash": 759.11, "positions": [
                {"symbol": "600036", "quantity": 200, "avg_cost": 43.28,
                 "last_price": 42.31, "market_value_base": 8462.0}]}]}

    monkeypatch.setattr("src.services.portfolio_service.PortfolioService", DummyPS)
    monkeypatch.setattr("scripts.rotation_orders.current_holdings",
                        lambda: (759.11, {}, {}))
    portfolio = ta.load_portfolio()
    assert portfolio["cash"] == 759.11
    assert portfolio["positions"][0]["symbol"] == "600036"


def test_digest_extracts_only_order_lists():
    from scripts.send_digest_email import extract_digest_from_report

    report = """# 📋 挂单清单

**卖出保护单**
- 招行：条件卖单 42.5

**买入计划**
- 建行：买入 12.55

---
# 🎯 2026-11-27 决策仪表盘

很长很长的基本面分析...
"""
    digest = extract_digest_from_report(report)
    assert "挂单清单" in digest
    assert "卖出保护单" in digest
    assert "买入计划" in digest
    assert "决策仪表盘" not in digest
    assert "基本面分析" not in digest


def test_digest_falls_back_to_summary_when_no_order_block():
    from scripts.send_digest_email import extract_digest_from_report

    report = """# 🎯 决策仪表盘

## 📊 分析结果摘要
🟢 建行：买入 12.55

## 🟢 建设银行
长篇分析...
"""
    digest = extract_digest_from_report(report)
    assert "分析结果摘要" in digest
    assert "长篇分析" not in digest
