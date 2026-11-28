from scripts.next_day_plan import extract_levels


def test_extract_levels_does_not_cross_lines_and_handles_qdii_name(tmp_path):
    report = tmp_path / "report.md"
    report.write_text(
        "🟡 **中国人寿(601628)**: 观望 | 评分 45 | 看空\n"
        "🟢 **平安银行(000001)**: 买入 | 评分 63 | 看多 | "
        "回落买入位：12.31元 全部止盈位：13.30元 清仓止损位：11.95元\n"
        "🟠 **华泰柏瑞中证韩交所中韩半导体ETF(QDII)(513310)**: 减仓 | 评分 26 | 看空 | "
        "减仓离场位：3.30-3.35 清仓止损位：3.15（跌破前低）\n",
        encoding="utf-8")
    rows = {r["code"]: r for r in extract_levels(str(report))}
    assert rows["601628"]["entry"] == 0
    assert rows["601628"]["stop"] == 0
    assert rows["000001"]["entry"] == 12.31
    assert rows["000001"]["stop"] == 11.95
    assert rows["513310"]["stop"] == 3.15
    assert rows["513310"]["tp"] == 3.30
