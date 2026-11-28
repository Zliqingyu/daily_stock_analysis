#!/usr/bin/env python3
"""Turn the monthly rotation target into a daily order-watch list.

Research/advice only: writes data/rotation_orders.json and a markdown section;
never places orders or writes to the portfolio database.
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.rotation_lowfreq_backtest import (  # noqa: E402
    BOND_CODE, DEFAULT_BANK, DEFAULT_TECH, build_panel,
    compute_signal_inputs, vol_scale, VOL_WINDOW, ANNUALIZATION,
)
from src.services.cash_ledger import compute_cash_from_db  # noqa: E402

HOME = Path(__file__).resolve().parent.parent
DB = HOME / "data" / "stock_analysis.db"


def current_holdings():
    con = sqlite3.connect(DB)
    try:
        cash = compute_cash_from_db(con)
        rows = con.execute(
            "SELECT symbol, quantity FROM portfolio_positions "
            "WHERE account_id=1 AND quantity>0").fetchall()
        return cash, {code: float(qty) for code, qty in rows}
    finally:
        con.close()


def latest_target(op, cl, cl_qfq, tech, bank, capital, lot, max_pos,
                  target_vol, residual_to_bond):
    dif, dea, hist, mom = compute_signal_inputs(cl_qfq, tech, bank)
    i = len(op) - 1
    # Suggestion is written in the evening: use today's close signal and tell
    # the user to execute at the NEXT open.
    on = sorted([c for c in tech if dif[c].iloc[i] > dea[c].iloc[i]],
                key=lambda c: hist[c].iloc[i], reverse=True)[:max_pos]
    tech_w = sum(dif[c].iloc[i] > dea[c].iloc[i] for c in tech) / len(tech)
    basket = pd.concat([cl_qfq[c] for c in tech], axis=1).mean(axis=1)
    vol = basket.pct_change().rolling(VOL_WINDOW).std() * ANNUALIZATION ** 0.5
    scale = vol_scale(vol.iloc[i], target_vol) if target_vol else 1.0
    bond_w = tech_w * (1 - scale) if residual_to_bond else 0.0
    if residual_to_bond and bond_w > 0 and BOND_CODE not in op.columns:
        bond_w = 0.0
    bank_slots = max(0, min(len(bank), max_pos - len(on) - (1 if bond_w > 0 else 0)))
    bank_pick = sorted(bank, key=lambda c: mom[c].iloc[i], reverse=True)[:bank_slots]

    values = {c: 0.0 for c in op.columns}
    for c in on:
        values[c] = capital * tech_w * scale / len(on)
    for c in bank_pick:
        values[c] = capital * (1 - tech_w) / len(bank_pick)
    if bond_w > 0:
        values[BOND_CODE] = capital * bond_w

    target_shares = {}
    for code, value in values.items():
        px = op[code].iloc[i]
        target_shares[code] = int(value // (px * lot)) * lot if px > 0 else 0
    cash_w = 1 - sum(values.values()) / capital if capital else 0.0
    today = op.index[i]
    next_open = today + pd.tseries.offsets.BDay(1)
    is_rebalance = next_open.month != today.month
    return {
        "as_of": str(op.index[i].date()),
        "is_rebalance_day": is_rebalance,
        "tech_weight": round(tech_w * scale, 4),
        "bank_weight": round(1 - tech_w, 4),
        "bond_weight": round(bond_w, 4),
        "cash_weight": round(max(0, cash_w), 4),
        "tech_on": on,
        "target_shares": target_shares,
    }


def build_markdown(plan, current, prices, capital):
    lines = [
        "## 🔄 月度轮动目标仓位",
        f"- 基准日期：{plan['as_of']} 收盘",
        f"- 状态：**{'月度调仓日（明早开盘执行）' if plan['is_rebalance_day'] else '非调仓日，仅观察，不动作'}**",
        f"- 目标仓位：科技 {plan['tech_weight']:.1%} / 银行 {plan['bank_weight']:.1%} / "
        f"国债 {plan['bond_weight']:.1%} / 现金 {plan['cash_weight']:.1%}",
        "",
        "| 代码 | 当前股数 | 目标股数 | 差异 | 参考价 | 动作 |",
        "|---|---:|---:|---:|---:|---|",
    ]
    sells, buys = [], []
    for code, target in sorted(plan["target_shares"].items()):
        if target == 0 and current.get(code, 0) == 0:
            continue
        held = int(current.get(code, 0))
        delta = target - held
        px = float(prices.get(code, 0))
        action = "观察"
        if delta < 0:
            action = f"卖出 {-delta} 股"
            sells.append((code, -delta))
        elif delta > 0:
            action = f"买入 {delta} 股"
            buys.append((code, delta))
        lines.append(f"| {code} | {held} | {target} | {delta:+d} | {px:.3f} | {action} |")
    if not sells and not buys:
        lines.append("| — | — | — | — | — | 无调仓动作 |")
    lines += ["", "> 晚上看到的是当日收盘信号，按下一个交易日开盘价成交；"
              "非调仓日只观察，不据此交易。"]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--capital", type=float, default=0.0,
                   help="account equity; default reads cash+positions from DB")
    p.add_argument("--max-pos", type=int, default=12)
    p.add_argument("--target-vol", type=float, default=0.22)
    p.add_argument("--cash-residual", action="store_true",
                   help="leave VT residual in cash instead of 511260")
    args = p.parse_args()

    tech, bank = DEFAULT_TECH, DEFAULT_BANK
    codes = list(dict.fromkeys(tech + bank + [BOND_CODE]))
    op, cl, qfq = build_panel(codes, "20210101", "20261127")
    cash, current = current_holdings()
    prices = {c: float(cl[c].iloc[-1]) for c in codes}
    equity = args.capital or (cash + sum(current.get(c, 0) * prices.get(c, 0) for c in codes))
    plan = latest_target(op, cl, qfq, tech, bank, equity, 100,
                         args.max_pos, args.target_vol, not args.cash_residual)
    md = build_markdown(plan, current, prices, equity)

    out_dir = HOME / "data"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "rotation_orders.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "rotation_orders.md").write_text(md + "\n", encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
