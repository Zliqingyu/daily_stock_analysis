#!/usr/bin/env python3
"""Build prompt-only trading assistant sections from DSA's own data.

This module never places orders. It produces three filled-in prompts
(portfolio risk, trade review, daily plan) plus DSA's hard guardrails so the
user can paste them into an LLM. Data comes from the same SQLite DB that
panel.py uses.
"""
import json
import sqlite3
import sys
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME))
DB = HOME / "data" / "stock_analysis.db"
from src.services.advisory_rules import market_gate_annotation  # noqa: E402

GUARDRAILS = """## DSA 硬规则（必须遵守，违反即作废）

1. **拒绝假突破**：收盘价突破关键位必须大于 1%，且成交量大于 5 日均量的 1.2 倍；否则只观察，不给买入。盘中触及不算突破。
2. **拒绝假下单**：买点距止损小于 3%、RR 小于 1.3、或现金不足一手（100 股）时，不出单。
3. **拒绝当天买入又卖出**：同一标的当天若买点和止损同时触发，两个信号全部作废并标记「冲突待人工确认」；止损触发后当天不再给买入；已有持仓的保护单与本日新买入单分开标注，不得混成一条。
4. 只做 A 股 / ETF 现货，不用杠杆、不做空、不自动下单。
5. **退出缓冲**：原有买卖规则不变，但跌破关键均线（如 MA20）确认退出时保留 2% 缓冲——以收盘价为准，需收盘低于 MA20×0.98 才算有效破位；未破缓冲前维持原建议。"""


def load_portfolio():
    sys.path.insert(0, str(HOME))
    from scripts.rotation_orders import current_holdings
    from src.services.portfolio_service import PortfolioService
    snap = PortfolioService().get_portfolio_snapshot(include_realtime=False)
    cash, _, _ = current_holdings()
    positions = []
    for account in snap.get("accounts") or []:
        for pos in account.get("positions") or []:
            if (pos.get("quantity") or 0) > 0:
                positions.append({
                    "symbol": pos.get("symbol"),
                    "quantity": pos.get("quantity"),
                    "avg_cost": pos.get("avg_cost"),
                    "last_price": pos.get("last_price"),
                    "market_value_base": pos.get("market_value_base"),
                })
    return {"positions": positions, "cash": cash}


def load_rotation_plan():
    path = HOME / "data" / "rotation_orders.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def load_unified_plan():
    path = HOME / "data" / "unified_plan.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        plan = payload.get("rotation") or {}
        plan["actions"] = payload.get("actions") or []
        return plan
    except Exception:
        return None


def load_trades(limit=20):
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT symbol, trade_date, side, quantity, price FROM portfolio_trades "
        "ORDER BY trade_date DESC, id DESC LIMIT ?", (limit,)
    ).fetchall()
    con.close()
    return [dict(r) for r in rows]


def build_trading_assistant_prompts(portfolio, trades, today, rotation=None):
    positions = portfolio.get("positions") or []
    cash = portfolio.get("cash") or 0
    rotation = rotation or {}
    rotation_text = json.dumps(rotation, ensure_ascii=False) if rotation else "无月度轮动目标，按原 DSA 个股挂单执行"
    header = [f"# DSA 交易助手 · {today}\n"]
    gate_line = market_gate_annotation()
    if gate_line:
        header.append(gate_line + "\n")
    parts = header + [GUARDRAILS, ""]
    parts.append("## 0. 月度轮动目标仓位（最高优先级）\n")
    parts.append(f"```json\n{rotation_text}\n```\n")
    if rotation.get("gate_status"):
        parts.append(f"注意：{rotation['gate_status']}，本清单只保留持仓保护，"
                     "不得产生任何调仓买卖单；")
    elif "actions" in rotation:
        parts.append("注意：actions 数组是唯一权威买卖清单；")
    parts.append("其它个股分析只提供执行价位。"
                 "is_rebalance_day=false 时该表仅用于观察，不产生任何买卖单；"
                 "只有 true 或手动触发且偏离超过阈值时才按目标股数调仓。"
                 "若上方标注闸门冻结，则今日只输出持仓保护，不产生任何调仓买卖单。\n")

    parts.append("## 1. 持仓风控经理（Prompt）\n")
    parts.append("```text\n你是 DSA 的持仓风控经理。分析以下 A 股持仓，只做现货、不加杠杆：")
    parts.append(f"持仓：{json.dumps(positions, ensure_ascii=False)}")
    parts.append(f"可用现金：{cash:.2f} 元")
    parts.append(f"月度轮动目标仓位：{rotation_text}")
    parts.append("""要求：
1. 集中度：单一标的>30%、单板块>50% 分别告警；
2. 相关性：银行/红利/同主题持仓合并计算敞口；
3. 压力测试：所有持仓同时跌 20% 时的账户损失金额和比例；
4. 再平衡：每只标的目标仓位、建议买入/卖出股数（100股整数）、保留现金比例；
5. 输出一页执行清单，按优先级排序，并标明是否与 DSA 硬规则冲突。
""")
    parts.append("```\n")

    parts.append("## 2. 交易复盘分析器（Prompt）\n")
    parts.append("```text\n你是 DSA 的交易复盘分析器。复盘以下最近交易：")
    parts.append(json.dumps(trades, ensure_ascii=False))
    parts.append("""要求：
1. 找出反复错误：追高、止损太晚、持仓过短/过长、同一股票反复止损后又买回；
2. 找出错过机会：卖出后继续上涨的标的；
3. 找出行为偏差：亏损单是否死扛、盈利单是否过早卖出；
4. 输出 3 条可量化规则，必须带具体数字阈值，例如「单笔风险不超过账户1%」「买点距止损不足3%不出手」「30天内同一股票止损后不重复买入」。
不要写鸡汤，只输出规则。
""")
    parts.append("```\n")

    parts.append("## 3. 每日交易计划（Prompt）\n")
    parts.append("```text\n")
    parts.append(f"你是 DSA 的 A 股交易计划助手。今天是 {today}。结合 DSA 夜报的买入位/止损位/止盈位和以下持仓：")
    parts.append(f"持仓：{json.dumps(positions, ensure_ascii=False)}")
    parts.append(f"可用现金：{cash:.2f} 元")
    parts.append(f"月度轮动目标仓位（决定买什么、买多少）：{rotation_text}")
    parts.append("""生成带时间点的执行清单：
- 09:15-09:25 盘前：确认隔夜消息，核对挂单价，剔除与硬规则冲突的单；
- 09:30-10:00 开盘：只处理价格到位且赔率达标的标的，不追高；
- 10:00-11:30 盘中：只在缩量回踩/放量确认时加仓，突破需满足 1%+1.2倍量能；
- 13:00-14:30 午后：复核持仓风险，触发止损则当天不再买入同股；
- 14:30-15:00 收盘：记录当日执行与偏差，不临时改规则。
输出为清单格式，每条写「时间 / 标的 / 动作 / 触发条件 / 作废条件」。
""")
    parts.append("```\n")
    return "\n".join(parts)


def main():
    from datetime import datetime
    today = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        datetime.strptime(today, "%Y-%m-%d")
    except ValueError:
        today = datetime.now().strftime("%Y-%m-%d")
    from scripts.rotation_orders import rotation_plan_is_fresh

    portfolio = load_portfolio()
    trades = load_trades()
    unified = load_unified_plan()
    unified_actions = []
    if unified and not rotation_plan_is_fresh(unified):
        print(f"WARN: unified rotation plan as_of={unified.get('as_of')} is stale, ignoring")
        unified_actions = unified.get("actions") or []
        unified = None
    # A stale unified plan must not block a fresh standalone rotation plan.
    rotation = unified or load_rotation_plan()
    if rotation and unified_actions and "actions" not in rotation:
        # Keep the already-filtered action list from the unified plan; without
        # it the assistant prompt could suggest buys the execution plan blocked.
        rotation = dict(rotation)
        rotation["actions"] = unified_actions
        rotation["gate_status"] = "执行清单过期，仅保留行动作参考，禁止新增调仓买卖单"
    if rotation and not rotation_plan_is_fresh(rotation):
        print(f"WARN: rotation plan as_of={rotation.get('as_of')} is stale, ignoring")
        rotation = None
    text = build_trading_assistant_prompts(portfolio, trades, today, rotation)
    out = HOME / "reports" / f"trading_assistant_{today.replace('-', '')}.md"
    out.write_text(text, encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
