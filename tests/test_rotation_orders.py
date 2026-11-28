import sqlite3

import pytest

from scripts import rotation_orders as ro
from scripts import send_digest_email as sd


def test_append_rotation_orders(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "rotation_orders.md").write_text("## rotation\n- tech 20%", encoding="utf-8")
    monkeypatch.setattr(sd, "HOME", tmp_path)
    out = sd.append_rotation_orders("## 挂单清单\n- buy A")
    assert "挂单清单" in out
    assert "rotation" in out


def test_unified_plan_is_integrated_into_dashboard(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "unified_plan.md").write_text(
        "## ✅ 今日执行清单\n| 600036 | 买入 | 100 |", encoding="utf-8")
    (data / "unified_plan.json").write_text(
        '{"rotation": {"as_of": "' + __import__("datetime").date.today().isoformat() + '"}}',
        encoding="utf-8")
    monkeypatch.setattr(sd, "HOME", tmp_path)
    out = sd.integrate_unified_plan("# 🎯 2026-11-28 决策仪表盘\n\n## 📊 分析结果摘要\n正文")
    assert "今日执行清单" in out
    assert "| 600036 | 买入 | 100 |" in out
    assert "分析结果摘要" in out


def test_fallback_rotation_email_matches_dashboard_format(tmp_path, monkeypatch):
    """Both email paths put the plan at the top without extra priority prose."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "rotation_orders.md").write_text("## rotation\n- tech 20%", encoding="utf-8")
    monkeypatch.setattr(sd, "HOME", tmp_path)

    out = sd.prepend_rotation_orders("# 🎯 决策仪表盘\n\n正文")

    assert out.startswith("## rotation")
    assert "决策优先级" not in out


def test_append_rotation_orders_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "HOME", tmp_path)
    assert sd.append_rotation_orders("digest") == "digest"


def test_manual_rebalance_forces_executable_plan():
    plan = ro.apply_manual_rebalance({"is_rebalance_day": False})
    assert plan["is_rebalance_day"] is True
    assert plan["manual_rebalance"] is True


def test_market_bear_zeroes_tech_weight():
    import numpy as np
    import pandas as pd
    from scripts import rotation_orders as ro

    idx = pd.date_range("2026-01-01", periods=80, freq="B")
    all_codes = ro.DEFAULT_TECH + ro.DEFAULT_BANK + [ro.BOND_CODE]
    qfq = pd.DataFrame({c: 10 + np.arange(80) * 0.1 for c in all_codes}, index=idx)
    op = qfq.copy()
    bear = pd.Series(True, index=idx)
    plan = ro.latest_target(op, op, qfq, ro.DEFAULT_TECH, ro.DEFAULT_BANK,
                            50_000, 100, 12, 0.22, True, market_bear=bear)
    assert plan["market_bear"] is True
    assert plan["tech_on"] == []
    assert plan["tech_weight"] == 0.0
    assert plan["bank_weight"] == 1.0


def test_latest_target_returns_weights_and_shares():
    import pandas as pd
    import numpy as np

    idx = pd.date_range("2021-01-01", periods=70, freq="B")
    qfq = pd.DataFrame({"T": 10 + np.arange(70) * 0.1,
                        "B": 5 + np.arange(70) * 0.01,
                        ro.BOND_CODE: 100 + np.arange(70) * 0.01}, index=idx)
    op = qfq.copy()
    plan = ro.latest_target(op, op, qfq, ["T"], ["B"], 100_000, 100,
                            3, 0.22, True)
    assert 0 <= plan["tech_weight"] <= 1
    assert 0 <= plan["bank_weight"] <= 1
    assert 0 <= plan["bond_weight"] <= 1
    assert plan["tech_weight"] + plan["bank_weight"] + plan["bond_weight"] <= 1.0001
    assert all(v % 100 == 0 for v in plan["target_shares"].values())


def _seed_account_db(path):
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE portfolio_accounts (id INTEGER PRIMARY KEY, is_active INTEGER);
        INSERT INTO portfolio_accounts VALUES (1, 1), (2, 1), (3, 0);
        CREATE TABLE portfolio_positions (
            account_id INTEGER, symbol TEXT, quantity INTEGER, last_price REAL);
        INSERT INTO portfolio_positions VALUES
            (1, '003816', 5700, 4.0), (2, '003816', 300, 4.4),
            (1, '600036', 200, 40.0), (3, '600036', 999, 40.0);
        CREATE TABLE portfolio_cash_ledger (
            id INTEGER, account_id INTEGER, event_date TEXT,
            direction TEXT, amount REAL);
        INSERT INTO portfolio_cash_ledger VALUES
            (1, 1, '2026-01-01', 'in', 100.0),
            (2, 2, '2026-01-01', 'in', 50.0),
            (3, 3, '2026-01-01', 'in', 999.0);
        CREATE TABLE portfolio_trades (
            id INTEGER, account_id INTEGER, trade_date TEXT, symbol TEXT,
            side TEXT, quantity INTEGER, price REAL, fee REAL, tax REAL);
    """)
    con.commit()
    con.close()


def test_current_holdings_and_unified_plan_aggregate_all_active_accounts(tmp_path, monkeypatch):
    from scripts import unified_plan as up

    db = tmp_path / "stock_analysis.db"
    _seed_account_db(db)
    monkeypatch.setattr(ro, "DB", db)

    cash, holdings, prices = ro.current_holdings()
    assert cash == 150.0  # inactive account's 999 is excluded
    assert holdings == {"003816": 6_000, "600036": 200}
    assert prices["003816"] == pytest.approx((5700 * 4.0 + 300 * 4.4) / 6_000)

    up_cash, up_holdings = up.load_account()
    assert up_cash == cash
    assert up_holdings["003816"]["qty"] == 6_000
    assert up_holdings["600036"]["price"] == 40.0


def test_gate_unknown_freezes_live_plan_and_markdown():
    import numpy as np
    import pandas as pd

    idx = pd.date_range("2026-01-01", periods=70, freq="B")
    qfq = pd.DataFrame({"T": 10 + np.arange(70) * 0.1,
                        "B": 5 + np.arange(70) * 0.01,
                        ro.BOND_CODE: 100 + np.arange(70) * 0.01}, index=idx)
    gate = pd.Series(pd.NA, index=idx, dtype="boolean")
    inherited = {"T": 300, "B": 100, ro.BOND_CODE: 0}
    plan = ro.latest_target(qfq, qfq, qfq, ["T"], ["B"], 100_000, 100,
                            3, 0.22, True, market_bear=gate,
                            frozen_targets=inherited)
    assert plan["gate_status"] == "闸门不可用，冻结调仓"
    assert plan["gate_policy"] == ro.GATE_POLICY == "freeze"
    assert plan["is_rebalance_day"] is False
    assert plan["market_bear"] is None
    assert plan["target_shares"] == inherited

    prices = {c: float(qfq[c].iloc[-1]) for c in qfq.columns}
    md = ro.build_markdown(plan, inherited, prices, 100_000, 0.05, {}, prices)
    assert "闸门不可用，冻结调仓" in md
    assert "冻结调仓：沿用上次目标/当前持仓，今日不调仓" in md


def test_frozen_plan_markdown_has_no_buy_sell_rows_when_flag_is_stale():
    plan = {"as_of": "2026-11-29", "is_rebalance_day": True,
            "gate_status": "闸门不可用，冻结调仓", "gate_policy": "freeze",
            "tech_weight": 0.2, "bank_weight": 0.8,
            "bond_weight": 0.0, "cash_weight": 0.0,
            "target_shares": {"600036": 100}, "target_values": {"600036": 4200}}
    md = ro.build_markdown(plan, {"600036": 0}, {"600036": 42.0},
                           100_000, 0.05, {}, {"600036": 42.0})
    assert "闸门不可用，冻结调仓" in md
    assert "| 买入 100 股 |" not in md
    assert "| 卖出" not in md
    assert "观察（非调仓日或低于阈值）" in md


def test_gap_buffer_reserves_cash_for_buy_gap():
    import numpy as np
    import pandas as pd

    idx = pd.date_range("2021-01-01", periods=70, freq="B")
    qfq = pd.DataFrame({"T": 10 + np.arange(70) * 0.1,
                        "B": 5 + np.arange(70) * 0.01,
                        ro.BOND_CODE: 100 + np.arange(70) * 0.01}, index=idx)
    plain = ro.latest_target(qfq, qfq, qfq, ["T"], ["B"], 100_000, 100,
                             3, 0.22, True, gap_buffer_bps=0)
    buffered = ro.latest_target(qfq, qfq, qfq, ["T"], ["B"], 100_000, 100,
                                3, 0.22, True, gap_buffer_bps=500)
    assert any(buffered["target_shares"][c] <= plain["target_shares"][c]
               for c in plain["target_shares"])
    assert buffered["target_shares"] != plain["target_shares"]


def test_gap_buffer_does_not_inflate_sell_targets():
    import numpy as np
    import pandas as pd

    idx = pd.date_range("2021-01-01", periods=70, freq="B")
    qfq = pd.DataFrame({"T": 10 + np.arange(70) * 0.1,
                        "B": 5 + np.arange(70) * 0.01,
                        ro.BOND_CODE: 100 + np.arange(70) * 0.01}, index=idx)
    held = {"T": 20_000}  # far above any target -> this is a reduction leg
    plain = ro.latest_target(qfq, qfq, qfq, ["T"], ["B"], 100_000, 100,
                             3, 0.22, True, gap_buffer_bps=0,
                             current_shares=held)
    buffered = ro.latest_target(qfq, qfq, qfq, ["T"], ["B"], 100_000, 100,
                                3, 0.22, True, gap_buffer_bps=500,
                                current_shares=held)
    assert buffered["target_shares"] == plain["target_shares"]
