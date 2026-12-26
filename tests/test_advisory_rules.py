# -*- coding: utf-8 -*-
"""Tests for exit-buffer and market-gate advisory annotations."""

import json

from src.services.advisory_rules import (
    EXIT_BUFFER_PROMPT_RULE,
    EXIT_BUFFER_RATIO,
    buffered_break,
    compute_market_gate,
    exit_buffer_level,
    format_market_gate_annotation,
    load_market_gate,
    market_gate_annotation,
    refresh_market_gate,
)


def test_exit_buffer_level_uses_098_ratio():
    assert EXIT_BUFFER_RATIO == 0.98
    assert exit_buffer_level(4.74) == 4.65
    assert exit_buffer_level(100.0) == 98.0


def test_buffered_break_requires_close_below_buffered_ma20():
    ma20 = 10.0
    # 4% under MA20 still above the 0.98 buffer line -> not a confirmed break
    assert buffered_break(9.85, ma20) is False
    # 3% under -> below 0.98*10 = 9.8 -> confirmed
    assert buffered_break(9.75, ma20) is True
    # still above the buffered line -> not confirmed
    assert buffered_break(9.81, ma20) is False
    # close below 9.8 -> confirmed
    assert buffered_break(9.79, ma20) is True
    # equality is not a strict break
    assert buffered_break(9.80, ma20) is False
    # invalid inputs are safe
    assert buffered_break(9.0, 0) is False
    assert buffered_break(None, ma20) is False


def test_market_gate_open_and_closed_annotation():
    rising = [100.0 + i for i in range(60)]
    gate = compute_market_gate(rising, as_of="2026-12-25")
    assert gate["available"] is True
    assert gate["gate_open"] is True
    assert gate["annotation"].startswith("🧭 大盘闸门：已到｜")
    assert "仅标注，不改变买卖建议" in gate["annotation"]
    assert ">" in gate["annotation"]

    falling = [200.0 - i for i in range(60)]
    gate = compute_market_gate(falling, as_of="2026-12-25")
    assert gate["gate_open"] is False
    assert gate["annotation"].startswith("🧭 大盘闸门：未到｜")
    assert "仅标注，不改变买卖建议" in gate["annotation"]
    assert "<" in gate["annotation"]


def test_market_gate_insufficient_data_is_annotated_not_blocking():
    gate = compute_market_gate([100.0, 101.0], as_of="2026-12-25")
    assert gate["available"] is False
    line = format_market_gate_annotation(gate)
    assert "数据不足" in line
    assert "仅标注，不改变买卖建议" in line


def test_refresh_and_load_market_gate_cache(tmp_path):
    cache = tmp_path / "market_gate.json"
    closes = [100.0 + i for i in range(70)]
    gate = refresh_market_gate(closes=closes, cache_path=cache, as_of="2026-12-25")
    assert gate["available"] is True
    assert cache.exists()
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert data["gate_open"] == gate["gate_open"]
    assert data["as_of"] == "2026-12-25"
    assert load_market_gate(cache_path=cache)["available"] is True
    line = market_gate_annotation(cache_path=cache)
    assert "大盘闸门" in line and "仅标注" in line


def test_missing_gate_cache_degrades_to_annotation(tmp_path):
    line = market_gate_annotation(cache_path=tmp_path / "missing.json")
    assert "大盘闸门" in line and "数据不足" in line
    assert load_market_gate(cache_path=tmp_path / "missing.json")["available"] is False


def test_unified_plan_markdown_includes_gate_annotation_only_when_given():
    from scripts import unified_plan as up

    plan = {"as_of": "2026-12-25", "is_rebalance_day": False,
            "tech_weight": 0.0, "bank_weight": 1.0,
            "bond_weight": 0.0, "cash_weight": 0.0}
    plain = up.render_markdown(plan, [])
    assert "大盘闸门" not in plain
    annotated = up.render_markdown(plan, [], market_gate="🧭 大盘闸门：未到｜仅标注，不改变买卖建议")
    assert "大盘闸门：未到" in annotated
    assert "今日执行清单" in annotated
    # annotation never suppresses the action lines
    actions = [{"code": "600036", "name": "招商银行", "action": "持仓保护",
                "quantity": 200, "stop": 42.5, "take_profit": 46.0,
                "basis": "非调仓日只做保护", "trigger": "持仓保护"}]
    annotated2 = up.render_markdown(plan, actions, market_gate="🧭 大盘闸门：未到｜仅标注")
    assert "招商银行" in annotated2 and "持仓保护" in annotated2


def test_trading_assistant_includes_gate_and_exit_buffer_rule(monkeypatch):
    import scripts.trading_assistant as ta

    monkeypatch.setattr(ta, "market_gate_annotation",
                        lambda: "🧭 大盘闸门：未到｜仅标注，不改变买卖建议")
    text = ta.build_trading_assistant_prompts(
        {"positions": [], "cash": 1000.0}, [], "2026-12-25")
    assert "大盘闸门：未到" in text
    assert "退出缓冲" in text
    assert "MA20×0.98" in text
    # gate annotation does not remove any existing guardrail
    for guard in ("假突破", "假下单", "当天买入又卖出"):
        assert guard in text
    monkeypatch.setattr(ta, "market_gate_annotation", lambda: "")
    plain = ta.build_trading_assistant_prompts({"positions": [], "cash": 1000.0}, [], "2026-12-25")
    assert "大盘闸门" not in plain


def test_prompts_embed_exit_buffer_rule():
    from src.analyzer import GeminiAnalyzer
    from src.agent import executor

    for prompt in (
        GeminiAnalyzer.LEGACY_DEFAULT_SYSTEM_PROMPT,
        GeminiAnalyzer.SYSTEM_PROMPT,
        executor.LEGACY_DEFAULT_AGENT_SYSTEM_PROMPT,
        executor.AGENT_SYSTEM_PROMPT,
    ):
        assert "MA20×0.98" in prompt
        assert "退出缓冲" in prompt or "2% 缓冲" in prompt
        assert "买入判断规则不变" in prompt
    assert EXIT_BUFFER_PROMPT_RULE in GeminiAnalyzer.SYSTEM_PROMPT


def test_format_prompt_shows_buffered_ma20_level():
    from types import SimpleNamespace
    from unittest.mock import patch
    from src.analyzer import GeminiAnalyzer

    with patch.object(GeminiAnalyzer, "_init_litellm", return_value=None):
        analyzer = GeminiAnalyzer()
    context = {
        "code": "003816",
        "stock_name": "中国广核",
        "date": "2026-12-25",
        "today": {"close": 4.78, "ma20": 4.74},
        "fundamental_context": {},
    }
    fake_cfg = SimpleNamespace(news_max_age_days=30, news_strategy_profile="medium")
    with patch("src.analyzer.get_config", return_value=fake_cfg):
        prompt = analyzer._format_prompt(context, "中国广核", news_context="")
    assert "MA20×0.98（退出缓冲线）" in prompt
    assert "4.65" in prompt
