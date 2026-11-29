"""Evening order block guards: all-account cash, hard rules, locks (no I/O sends)."""
import json
from types import SimpleNamespace
from unittest import mock

import pytest

from src.notification import NotificationService
from src.storage import PortfolioAccount, PortfolioPosition


class FakeQuery:
    def __init__(self, rows):
        self.rows = list(rows)

    def join(self, *args, **kwargs):
        return self

    def filter(self, *args, **kwargs):
        return self

    def all(self):
        return self.rows

    def first(self):
        return self.rows[0] if self.rows else None


class FakeSession:
    def __init__(self, positions=()):
        self.accounts = [SimpleNamespace(id=1, is_active=True)]
        self.positions = list(positions)

    def query(self, *args, **kwargs):
        model = args[0] if args else None
        if model is PortfolioAccount:
            return FakeQuery(self.accounts)
        if model is PortfolioPosition:
            return FakeQuery(self.positions)
        return FakeQuery([])

    def close(self):
        pass


def _positions(symbol="600036", qty=1000):
    return [SimpleNamespace(symbol=symbol, quantity=qty, last_price=45.0,
                            market_value_base=qty * 45.0)]


@pytest.fixture(autouse=True)
def isolated_inputs(tmp_path, monkeypatch):
    # Do not depend on the developer's real data/ lock files.
    monkeypatch.setattr("src.notification.PLAN_LOCKS_PATH", tmp_path / "no_plan_locks.json")
    monkeypatch.setattr("src.notification.ACTION_LOCKS_PATH", tmp_path / "no_action_locks.json")
    monkeypatch.setattr(
        "scripts.rotation_orders.current_holdings",
        lambda: (200000.0, {}, {}))


def _block(content, positions=()):
    session = FakeSession(positions)
    db = SimpleNamespace(get_session=lambda: session)
    with mock.patch("src.storage.get_db", return_value=db):
        out = NotificationService()._prepend_trade_plan(content)
    return out.split("# 🎯", 1)[0]


def _buy_report(entry, stop, tp):
    return f"""# 🎯 2026-11-29 决策仪表盘

## 📊 分析结果摘要
🟢 **招商银行(600036)**: 买入 | 评分 80 | 看多 | 止盈 全部止盈位：{tp:.2f}元 止损 清仓止损位：{stop:.2f}元（跌破清仓）
- 理想建仓位：{entry:.2f}元
"""


def _held_report(entry, stop, tp):
    return f"""# 🎯 2026-11-29 决策仪表盘

## 📊 分析结果摘要
🟢 **招商银行(600036)**: 买入 | 评分 80 | 看多 | 止盈 全部止盈位：{tp:.2f}元 止损 清仓止损位：{stop:.2f}元（跌破清仓）
- 理想建仓位：{entry:.2f}元
- 回落买入位：{entry:.2f}元
"""


def test_buy_sizing_uses_all_active_accounts_cash(monkeypatch):
    monkeypatch.setattr(
        "src.services.portfolio_service.PortfolioService.get_portfolio_snapshot",
        lambda self, **kwargs: {"total_cash": 1000.0})
    block = _block(_buy_report(45.0, 40.0, 52.0))
    # 2% risk budget on 200k => 4000; (45-40) risk/share => 800 shares.
    assert "招商银行：买入 800 股，限价 45.00 元以内" in block


def test_cash_helper_failure_degrades_to_first_account_snapshot(monkeypatch):
    def broken():
        raise RuntimeError("cash ledger unavailable")

    monkeypatch.setattr("scripts.rotation_orders.current_holdings", broken)
    monkeypatch.setattr(
        "src.services.portfolio_service.PortfolioService.get_portfolio_snapshot",
        lambda self, **kwargs: {"total_cash": 200000.0})
    assert "买入 800 股" in _block(_buy_report(45.0, 40.0, 52.0))


@pytest.mark.parametrize("entry,stop,tp", [
    (43.00, 42.50, 50.00),  # 1.2% entry-stop gap
    (43.00, 40.00, 44.00),  # RR 0.33
])
def test_weak_buy_setups_are_suppressed(entry, stop, tp):
    assert "挂单清单" not in _block(_buy_report(entry, stop, tp))


def test_valid_buy_setup_is_still_emitted():
    assert "买入 1300 股" in _block(_buy_report(43.00, 40.00, 47.00))


@pytest.mark.parametrize("stop,tp,expected", [
    (42.50, 46.00, False),  # dip only 1.2% above stop
    (40.00, 44.00, False),  # RR too low
    (40.00, 47.00, True),
])
def test_dip_buy_uses_same_gap_and_rr_rules(stop, tp, expected):
    block = _block(_held_report(43.00, stop, tp), _positions())
    assert ("回落至 43.00 元" in block) is expected


def test_locked_stop_and_take_profit_win_in_order_block(tmp_path, monkeypatch):
    lock_file = tmp_path / "plan_locks.json"
    lock_file.write_text(json.dumps({
        "600036": {"entry": 43.00, "stop": 41.00, "tp": 46.00},
    }), encoding="utf-8")
    monkeypatch.setattr("src.notification.PLAN_LOCKS_PATH", lock_file)
    block = _block(_held_report(43.00, 40.00, 45.80), _positions())
    assert "触发价 41.00 元" in block
    assert "止盈 46.00 元" in block
    assert "止盈 45.80 元" not in block


def test_sell_direction_lock_suppresses_buy_and_dip(tmp_path, monkeypatch):
    report = _held_report(45.00, 40.00, 52.00)
    baseline = _block(report, _positions())
    assert "加仓" in baseline and "回落至" in baseline

    lock_file = tmp_path / "action_locks.json"
    lock_file.write_text(json.dumps({
        "600036": {"action": "卖出", "until": "2099-12-31"},
    }), encoding="utf-8")
    monkeypatch.setattr("src.notification.ACTION_LOCKS_PATH", lock_file)
    block = _block(report, _positions())
    assert "今日无达标新买入信号" in block
    assert "加仓" not in block and "回落至" not in block


def test_sell_count_excludes_non_held_reduce():
    results = [
        SimpleNamespace(code="600021", action="reduce", sentiment_score=38,
                        report_language="zh"),
        SimpleNamespace(code="600036", action="reduce", sentiment_score=52,
                        report_language="zh"),
    ]
    counts = NotificationService()._count_display_decisions(results, held_codes={"600036"})
    assert counts == (0, 1, 1)
