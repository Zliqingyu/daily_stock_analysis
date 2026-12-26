#!/usr/bin/env python3
"""Turn the monthly rotation target into a daily order-watch list.

Research/advice only: writes data/rotation_orders.json and a markdown section;
never places orders or writes to the portfolio database.
"""
import argparse
import json
from datetime import date, datetime
import os
import sqlite3
import sys
from pathlib import Path

import akshare as ak
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.rotation_lowfreq_backtest import (  # noqa: E402
    BOND_CODE, DEFAULT_BANK, DEFAULT_TECH, DEFAULT_THRESHOLD, build_panel,
    compute_signal_inputs, vol_scale, should_trade, load_market_bear,
    gate_is_unknown, GATE_POLICY, VOL_WINDOW, ANNUALIZATION,
)
from src.services.cash_ledger import compute_cash_from_db  # noqa: E402

HOME = Path(__file__).resolve().parent.parent
DB = HOME / "data" / "stock_analysis.db"

# A plan written in the evening is executed at the next open.  Size targets
# against a slightly worse price so an adverse gap does not spend the reserved
# cash; the realised position is then naturally a little light when the open
# is lower than the buffered price.
def _gap_bps(value):
    parsed = float(value)
    if not 0 <= parsed < 10000:
        raise ValueError(f"{value} outside [0, 10000)")
    return parsed


try:
    GAP_BUFFER_BPS = _gap_bps(os.getenv("DSA_ROTATION_GAP_BUFFER_BPS", "50"))
except (TypeError, ValueError):
    print("WARN invalid DSA_ROTATION_GAP_BUFFER_BPS; using default 50",
          file=sys.stderr)
    GAP_BUFFER_BPS = 50.0
FREEZE_STATUS = "闸门不可用，冻结调仓"


def rotation_plan_is_fresh(plan, max_age_days=4):
    """True when the plan has a parseable as_of within max_age_days."""
    try:
        as_of = datetime.strptime(plan["as_of"], "%Y-%m-%d").date()
    except (KeyError, TypeError, ValueError):
        return False
    return (date.today() - as_of).days <= max_age_days


def rotation_target_codes(plan, max_age_days=4):
    """Buy candidates from a fresh, executable plan; empty for stale/frozen data.

    A frozen gate keeps the previous plan's target_shares verbatim, so those
    codes are not new buy candidates and must not reach the morning briefing.
    """
    try:
        if not isinstance(plan, dict) or plan.get("gate_status"):
            return []
        if not rotation_plan_is_fresh(plan, max_age_days):
            return []
        return [c for c, q in (plan.get("target_shares") or {}).items() if q > 0]
    except (AttributeError, KeyError, TypeError, ValueError):
        return []


def load_rotation_target_codes(path=None):
    path = Path(path) if path else HOME / "data" / "rotation_orders.json"
    try:
        return rotation_target_codes(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return []


def next_trading_day(today):
    """Next A-share trading session after `today`; BDay fallback on network failure."""
    try:
        cal = ak.tool_trade_date_hist_sina()
        dates = pd.to_datetime(cal["trade_date"])
        future = dates[dates > pd.Timestamp(today)]
        if len(future):
            return future.iloc[0]
    except Exception:
        pass
    return pd.Timestamp(today) + pd.tseries.offsets.BDay(1)


def active_account_cash(con):
    """Cash ledger replay per active account; the helper only handles one id."""
    ids = [int(row[0]) for row in con.execute(
        "SELECT id FROM portfolio_accounts WHERE is_active=1 ORDER BY id")]
    return {aid: compute_cash_from_db(con, aid) for aid in ids}


def current_account_cash():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        return active_account_cash(con)
    finally:
        con.close()


def current_holdings():
    """Aggregate holdings and cash across all active accounts.

    Positions are merged by numeric code (non-A-share symbols keep their
    canonical uppercase symbol): quantities and market values sum, and the
    representative last price is the value-weighted average so the downstream
    `qty * price` accounting stays intact.  Non-A-share holdings are not
    rotation targets but must still count toward equity.
    """
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        cash = sum(active_account_cash(con).values())
        rows = con.execute(
            "SELECT p.symbol, p.quantity, p.last_price FROM portfolio_positions p "
            "JOIN portfolio_accounts a ON a.id=p.account_id "
            "WHERE a.is_active=1 AND p.quantity>0").fetchall()
        holdings, values = {}, {}
        for symbol, qty, px in rows:
            code = "".join(c for c in str(symbol or "") if c.isdigit())
            if not code:
                code = str(symbol or "").strip().upper()
            if not code:
                continue
            qty, px = float(qty), float(px or 0)
            holdings[code] = holdings.get(code, 0.0) + qty
            values[code] = values.get(code, 0.0) + qty * px
        last_prices = {code: values[code] / qty if qty else 0.0
                       for code, qty in holdings.items()}
        return cash, holdings, last_prices
    finally:
        con.close()


def latest_target(op, cl, cl_qfq, tech, bank, capital, lot, max_pos,
                  target_vol, residual_to_bond, market_bear=None,
                  frozen_targets=None, gap_buffer_bps=None, current_shares=None):
    """Build the target plan; tri-state gate NA freezes it instead of trading.

    `frozen_targets` is the previous plan's target shares (or the current
    holdings on a first run) and is kept verbatim when the gate is unknown.
    """
    dif, dea, hist, mom = compute_signal_inputs(cl_qfq, tech, bank)
    i = len(op) - 1
    gate_unknown = gate_is_unknown(market_bear.iloc[i]) if market_bear is not None else False
    if gate_unknown:
        # No new tech entry, no forced bank switch: keep the last executable
        # target (or the current holdings) and mark the plan as frozen.
        frozen_targets = frozen_targets or {}
        shares = {c: int(frozen_targets.get(c, 0)) for c in op.columns}
        values = {c: q * float(cl[c].iloc[i]) for c, q in shares.items()}
        total = sum(values.values())
        denom = float(capital or 0.0)
        return {
            "as_of": str(op.index[i].date()),
            "is_rebalance_day": False,
            "tech_weight": round(sum(values.get(c, 0.0) for c in tech) / denom, 4) if denom else 0.0,
            "bank_weight": round(sum(values.get(c, 0.0) for c in bank) / denom, 4) if denom else 0.0,
            "bond_weight": round(values.get(BOND_CODE, 0.0) / denom, 4) if denom else 0.0,
            "cash_weight": round(max(0.0, 1 - total / denom), 4) if denom else 0.0,
            "tech_on": [],
            "market_bear": None,
            "gate_status": FREEZE_STATUS,
            "gate_policy": GATE_POLICY,
            "target_shares": shares,
            "target_values": {c: round(v, 2) for c, v in values.items()},
            "reference_prices": {c: float(cl[c].iloc[i]) for c in op.columns},
        }
    # Suggestion is written in the evening: use today's close signal and tell
    # the user to execute at the NEXT open.
    on = sorted([c for c in tech if dif[c].iloc[i] > dea[c].iloc[i]],
                key=lambda c: hist[c].iloc[i], reverse=True)[:max_pos]
    tech_w = sum(dif[c].iloc[i] > dea[c].iloc[i] for c in tech) / len(tech)
    bear = bool(market_bear is not None and market_bear.iloc[i])
    if bear:
        on, tech_w = [], 0.0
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

    buffer = 1.0 + float(GAP_BUFFER_BPS if gap_buffer_bps is None else gap_buffer_bps) / 1e4
    current_shares = current_shares or {}
    target_shares = {}
    for code, value in values.items():
        raw = float(cl[code].iloc[i])
        if raw <= 0:
            target_shares[code] = 0
            continue
        # The gap reserve protects new/increased buys only.  Sizing a reduction
        # at a buffered price would turn a small trim into an oversized sell.
        held = float(current_shares.get(code, 0) or 0)
        px = raw * buffer if value / raw > held else raw
        target_shares[code] = int(value // (px * lot)) * lot
    cash_w = 1 - sum(values.values()) / capital if capital else 0.0
    today = op.index[i]
    is_rebalance = next_trading_day(today).month != today.month
    return {
        "as_of": str(op.index[i].date()),
        "is_rebalance_day": is_rebalance,
        "tech_weight": round(tech_w * scale, 4),
        "bank_weight": round(1 - tech_w, 4),
        "bond_weight": round(bond_w, 4),
        "cash_weight": round(max(0, cash_w), 4),
        "tech_on": on,
        "market_bear": bear,
        "target_shares": target_shares,
        "target_values": {c: round(v, 2) for c, v in values.items()},
        "reference_prices": {c: float(cl[c].iloc[i]) for c in op.columns},
    }


def apply_manual_rebalance(plan):
    """Force the current plan to be executable without waiting for month-end."""
    plan["is_rebalance_day"] = True
    plan["manual_rebalance"] = True
    return plan


def build_markdown(plan, current, prices, equity, threshold, outside, last_prices):
    status = plan.get("gate_status") or (
        "月度调仓日（明早开盘执行）" if plan["is_rebalance_day"] else "非调仓日，仅观察，不动作")
    lines = [
        "## 🔄 月度轮动目标仓位",
        f"- 基准日期：{plan['as_of']} 收盘",
        f"- 状态：**{status}**",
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
        ideal = float((plan.get("target_values") or {}).get(code, target * px))
        if (plan["is_rebalance_day"] and not plan.get("gate_status") and delta
                and should_trade(ideal, held * px, equity, threshold)):
            if delta < 0:
                action = f"卖出 {-delta} 股"
                sells.append((code, -delta))
            else:
                action = f"买入 {delta} 股"
                buys.append((code, delta))
        elif delta:
            action = "观察（非调仓日或低于阈值）"
        lines.append(f"| {code} | {held} | {target} | {delta:+d} | {px:.3f} | {action} |")
    if not sells and not buys:
        lines.append("| — | — | — | — | — | 无调仓动作 |")
    if outside:
        lines += ["", "### 轮动外持仓（本计划不管理）", "",
                  "| 代码 | 股数 | 参考价 | 市值 |", "|---|---:|---:|---:|"]
        for code, qty in sorted(outside.items()):
            px = float(last_prices.get(code, 0) or prices.get(code, 0) or 0)
            lines.append(f"| {code} | {int(qty)} | {px:.3f} | {qty * px:,.0f} |")
    if plan.get("gate_status"):
        lines += ["", f"> {FREEZE_STATUS}：沿用上次目标/当前持仓，今日不调仓；"
                  f"闸门策略 {plan.get('gate_policy', GATE_POLICY)}。"]
    else:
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
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.add_argument("--end", default=pd.Timestamp.now().strftime("%Y%m%d"))
    p.add_argument("--force-rebalance", action="store_true",
                   help="treat this run as an executable rebalance regardless of calendar")
    def _gap_arg(value):
        try:
            return _gap_bps(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from exc

    p.add_argument("--gap-buffer-bps", type=_gap_arg, default=None,
                   help=f"adverse-price buffer for target sizing "
                        f"(default {GAP_BUFFER_BPS}, env DSA_ROTATION_GAP_BUFFER_BPS)")
    args = p.parse_args()

    try:
        from src.services.advisory_rules import refresh_market_gate
        refresh_market_gate()
    except Exception as exc:  # gate annotation is best-effort, never blocks the plan
        print(f"WARN market gate refresh failed: {exc}", file=sys.stderr)
    tech, bank = DEFAULT_TECH, DEFAULT_BANK
    codes = list(dict.fromkeys(tech + bank + [BOND_CODE]))
    op, cl, qfq = build_panel(codes, "20210101", args.end)
    cash, current, last_prices = current_holdings()
    prices = {c: float(cl[c].iloc[-1]) for c in codes}
    outside = {c: q for c, q in current.items() if c not in codes}
    outside_value = sum(q * float(last_prices.get(c, 0) or 0) for c, q in outside.items())
    equity = args.capital or (cash + sum(current.get(c, 0) * prices.get(c, 0) for c in codes)
                              + outside_value)
    deploy_equity = max(0.0, equity - outside_value)
    out_dir = HOME / "data"
    out_dir.mkdir(parents=True, exist_ok=True)
    old_path = out_dir / "rotation_orders.json"
    prev = None
    if old_path.exists():
        try:
            loaded = json.loads(old_path.read_text(encoding="utf-8"))
            prev = loaded if isinstance(loaded, dict) else None
        except Exception:
            pass
    bear = load_market_bear(op.index, args.end)
    # Freeze on an unknown gate: inherit the last executable target (or the
    # current holdings on a first run) so no trade is suggested by stale data.
    frozen_targets = (prev or {}).get("target_shares") or current
    plan = latest_target(op, cl, qfq, tech, bank, deploy_equity, 100,
                         args.max_pos, args.target_vol, not args.cash_residual,
                         market_bear=bear, frozen_targets=frozen_targets,
                         gap_buffer_bps=args.gap_buffer_bps,
                         current_shares=current)
    if plan.get("gate_status"):
        print(f"WARN {FREEZE_STATUS} ({GATE_POLICY}): gate data unavailable or "
              "history insufficient; keeping previous target/holdings",
              file=sys.stderr)
    elif not args.force_rebalance and (prev or {}).get("manual_rebalance") \
            and prev.get("as_of") == plan["as_of"]:
        plan = apply_manual_rebalance(plan)
    elif args.force_rebalance:
        plan = apply_manual_rebalance(plan)
    plan["equity"] = round(deploy_equity, 2)
    plan["total_equity"] = round(equity, 2)
    plan["threshold"] = args.threshold
    plan["accounts"] = [
        {"id": aid, "cash": amount} for aid, amount in current_account_cash().items()]
    md = build_markdown(plan, current, prices, plan["equity"], args.threshold,
                        outside, last_prices)

    (out_dir / "rotation_orders.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "rotation_orders.md").write_text(md + "\n", encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
