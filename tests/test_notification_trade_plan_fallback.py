"""Low-score holdings must still get protective levels in the order block."""
from types import SimpleNamespace
from unittest import mock

import pandas as pd
import pytest

from src.notification import NotificationService

REPORT = """# 🎯 2026-11-28 决策仪表盘

## 📊 分析结果摘要
⚪ 低分观察（暂无操作价值）: 中国广核(003816) 59分

## 中国广核(003816)
- 评分 59，持有 5700 股，暂无明确操作信号。
"""

LLM_REPORT = """# 🎯 2026-11-28 决策仪表盘

## 📊 分析结果摘要
🟡 **中国广核(003816)**: 持有 | 评分 59 | 看多 | 止盈 全部止盈位：4.80元 止损 清仓止损位：4.05元（跌破清仓）
"""


class FakeQuery:
    def __init__(self, rows):
        self.rows = rows

    def join(self, *args, **kwargs):
        return self

    def filter(self, *args, **kwargs):
        return self

    def all(self):
        return self.rows

    def first(self):
        return None


class FakeSession:
    def query(self, *args, **kwargs):
        return FakeQuery([] if len(args) > 1 else [
            SimpleNamespace(symbol="003816", quantity=5700,
                            last_price=4.10, market_value_base=23370.0)])

    def close(self):
        pass


@pytest.fixture(autouse=True)
def clear_atr_cache():
    NotificationService._atr_levels_cached.cache_clear()
    yield
    NotificationService._atr_levels_cached.cache_clear()


@pytest.fixture(autouse=True)
def isolate_plan_locks(tmp_path, monkeypatch):
    """Ignore runtime lock files from data/ so tests are deterministic."""
    monkeypatch.setattr("src.notification.PLAN_LOCKS_PATH",
                        tmp_path / "plan_locks.json")
    monkeypatch.setattr("src.notification.ACTION_LOCKS_PATH",
                        tmp_path / "action_locks.json")


@pytest.fixture
def held_db():
    db = SimpleNamespace(get_session=lambda: FakeSession())
    with mock.patch("src.storage.get_db", return_value=db):
        yield


def _bars():
    idx = pd.date_range("2026-11-01", periods=20, freq="B")
    return pd.DataFrame({"open": [4.1] * 20, "high": [4.2] * 20,
                         "low": [4.0] * 20, "close": [4.1] * 20}, index=idx)


def _order_block(content):
    out = NotificationService()._prepend_trade_plan(content)
    return out.split("# 🎯", 1)[0]


def test_low_score_holding_gets_atr_stop_and_take_profit(held_db):
    with mock.patch("data_provider.tencent_fetcher.TencentFetcher.get_daily_data",
                    return_value=_bars()):
        block = _order_block(REPORT)
    assert "条件卖单" in block
    assert "技术保护位(ATR)" in block
    # ATR(14)=0.20, close 4.10 -> stop 3.80, take-profit 4.60.
    assert "触发价 3.80 元（技术保护位(ATR)）" in block
    assert "止盈 4.60 元（技术保护位(ATR)）" in block
    assert "需自行设定止损位" not in block


def test_atr_failure_degrades_to_original_message(held_db):
    with mock.patch("data_provider.tencent_fetcher.TencentFetcher.get_daily_data",
                    side_effect=RuntimeError("network down")):
        block = _order_block(REPORT)
    assert "中国广核：持仓 5700 股，需自行设定止损位" in block
    assert "技术保护位(ATR)" not in block


def test_nan_bars_degrade_instead_of_emitting_nan_prices(held_db):
    bars = _bars()
    bars.loc[bars.index[-1], "high"] = float("nan")
    with mock.patch("data_provider.tencent_fetcher.TencentFetcher.get_daily_data",
                    return_value=bars):
        block = _order_block(REPORT)
    assert "nan" not in block
    assert "需自行设定止损位" in block


def test_atr_take_profit_never_below_authoritative_stop(held_db):
    report = LLM_REPORT.replace("清仓止损位：4.05元", "清仓止损位：5.00元") \
                       .replace("止盈 全部止盈位：4.80元 ", "")
    with mock.patch("data_provider.tencent_fetcher.TencentFetcher.get_daily_data",
                    return_value=_bars()):
        block = _order_block(report)
    assert "触发价 5.00 元" in block
    assert "止盈 4.6" not in block


def test_llm_levels_keep_priority_and_get_take_profit_in_sell_block(held_db):
    with mock.patch("data_provider.tencent_fetcher.TencentFetcher.get_daily_data",
                    return_value=_bars()):
        block = _order_block(LLM_REPORT)
    assert "触发价 4.05 元" in block
    assert "止盈 4.80 元" in block
    assert "技术保护位(ATR)" not in block
