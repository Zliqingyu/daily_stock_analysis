#!/usr/bin/env python3
"""Build one integrated execution plan: rotation target + DSA price levels.

Reads:
  - data/rotation_orders.json (portfolio decision, highest priority)
  - latest report_*.md (entry / stop / take-profit levels)
  - portfolio DB (read-only holdings and cash)

Writes data/unified_plan.json and data/unified_plan.md. Advice only; no orders.
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME))
sys.path.insert(0, str(HOME / "scripts"))

from scripts.next_day_plan import extract_levels  # noqa: E402
from src.services.cash_ledger import compute_cash_from_db  # noqa: E402
from src.services.plan_lock import validate_plan  # noqa: E402

DB = HOME / "data" / "stock_analysis.db"


def latest_report():
    reports = sorted((p for p in (HOME / "reports").glob("report_*.md")
                      if not p.name.startswith("report_alphasift_")),
                     key=lambda p: p.stat().st_mtime)
    return reports[-1] if reports else None


def load_account():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        cash = compute_cash_from_db(con, account_id=1)
        rows = con.execute(
            "SELECT symbol, quantity, last_price FROM portfolio_positions "
            "WHERE account_id=1 AND quantity>0").fetchall()
        return cash, {c: {"qty": float(q), "price": float(px or 0)} for c, q, px in rows}
    finally:
        con.close()


def build_plan(rotation, levels, cash, holdings, max_actions=12):
    targets = rotation.get("target_shares") or {}
    rebalance = bool(rotation.get("is_rebalance_day"))
    level_map = {l["code"]: l for l in levels}
    actions = []
    for code in sorted(set(targets) | set(holdings)):
        held = int(holdings.get(code, {}).get("qty", 0))
        target = int(targets.get(code, 0))
        delta = target - held
        lvl = level_map.get(code, {})
        price = float(holdings.get(code, {}).get("price") or 0)
        entry = float(lvl.get("entry") or price or 0)
        stop = float(lvl.get("stop") or 0)
        tp = float(lvl.get("tp") or 0)
        warnings = validate_plan(entry, stop, tp) if entry and stop and tp else []

        if rebalance and delta < 0:
            action, qty = "卖出", -delta
            trigger = f"次日开盘价执行（报告参考止盈 {tp:.2f}）" if tp else "次日开盘价执行"
            basis = "月度轮动目标减仓"
        elif rebalance and delta > 0:
            action, qty = "买入", delta
            trigger = f"次日开盘价执行（报告买入参考 {entry:.2f}，不挂限价等回落）" if entry else "次日开盘价执行"
            basis = "月度轮动目标加仓"
            affordable = int(max(0, cash * 0.95 // (entry * 100))) * 100 if entry else 0
            qty = min(qty, affordable)
            if warnings:
                qty = 0
                basis = "点位不满足硬规则，暂缓：" + "; ".join(warnings)
        elif held > 0 and (stop or tp):
            action, qty = "持仓保护", held
            trigger = f"止损 {stop or '—'} / 止盈 {tp or '—'}"
            basis = "非调仓日只做保护"
        else:
            continue
        if qty <= 0 and action in ("买入", "卖出"):
            continue
        actions.append({
            "code": code, "name": lvl.get("name", ""), "action": action,
            "quantity": int(qty), "entry": entry, "trigger": trigger, "stop": stop,
            "take_profit": tp, "basis": basis,
            "invalid_if": "Stop 触发当日不再买入同股；止损后 30 天冷却" if action == "买入" else "计划点位失效则人工确认",
        })
        if len(actions) >= max_actions:
            break
    return actions


def render_markdown(plan, actions):
    lines = [
        "## ✅ 一体化买卖执行清单（最高优先级）",
        f"- 基准日期：{plan.get('as_of', '')} 收盘",
        f"- 状态：**{'月度调仓日' if plan.get('is_rebalance_day') else '非调仓日，仅持仓保护'}**"
        + ("（手动触发）" if plan.get("manual_rebalance") else ""),
        f"- 组合目标：科技 {plan.get('tech_weight', 0):.1%} / 银行 {plan.get('bank_weight', 0):.1%} / "
        f"国债 {plan.get('bond_weight', 0):.1%} / 现金 {plan.get('cash_weight', 0):.1%}",
        "",
        "| 代码 | 名称 | 动作 | 股数 | 触发价 | 止损 | 止盈 | 依据 | 作废条件 |",
        "|---|---|---|---:|---|---|---|---|---|",
    ]
    if not actions:
        lines.append("| — | — | 无执行动作 | — | — | — | — | 目标与持仓一致或点位不合格 | — |")
    for a in actions:
        lines.append(
            f"| {a['code']} | {a['name']} | {a['action']} | {a['quantity']} | {a['trigger']} | "
            f"{a['stop'] or '—'} | {a['take_profit'] or '—'} | {a['basis']} | {a['invalid_if']} |")
    lines += ["", "> 回测结论：调仓按次日开盘执行收益最高；挂限价等回落或日内择时均会明显拉低收益。"
              "日报价位只用于风险校验和盘中保护，不作为延迟成交的理由。"]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rotation", default=str(HOME / "data" / "rotation_orders.json"))
    p.add_argument("--json-out", default=str(HOME / "data" / "unified_plan.json"))
    p.add_argument("--md-out", default=str(HOME / "data" / "unified_plan.md"))
    args = p.parse_args()

    rot_path = Path(args.rotation)
    if not rot_path.exists():
        print("no rotation plan, skip")
        return 1
    plan = json.loads(rot_path.read_text(encoding="utf-8"))
    report = latest_report()
    levels = extract_levels(str(report)) if report else []
    cash, holdings = load_account()
    equity = cash + sum(h["qty"] * h["price"] for h in holdings.values())
    actions = build_plan(plan, levels, cash, holdings)
    md = render_markdown(plan, actions)
    Path(args.json_out).write_text(json.dumps(
        {"rotation": plan, "equity": equity, "actions": actions},
        ensure_ascii=False, indent=2), encoding="utf-8")
    Path(args.md_out).write_text(md + "\n", encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
