from src.core.pipeline import StockAnalysisPipeline


def test_non_held_context_forbids_sell_actions():
    context = StockAnalysisPipeline._portfolio_position_for(
        None, {"positions": {}}, "600021")
    assert context["held"] is False
    instruction = context["instruction"]
    assert "未持有" in instruction
    assert "不得" in instruction
    assert "卖出" in instruction and "减仓" in instruction
