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
import re
import sys
from datetime import date, datetime
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME))
sys.path.insert(0, str(HOME / "scripts"))

from scripts import report_freshness  # noqa: E402
from scripts.next_day_plan import extract_levels  # noqa: E402
from scripts.rotation_lowfreq_backtest import (  # noqa: E402
    DEFAULT_THRESHOLD, should_trade,
)
from scripts.rotation_orders import current_holdings  # noqa: E402
from src.services.plan_lock import (  # noqa: E402
    action_lock_blocks_buy, apply_locks_to_levels, load_locks,
    requires_technical_levels, validate_plan,
)
from src.services.advisory_rules import market_gate_annotation  # noqa: E402

DB = HOME / "data" / "stock_analysis.db"
LOCK_PATH = HOME / "data" / "plan_locks.json"
ACTION_LOCKS_PATH = HOME / "data" / "action_locks.json"


def latest_report():
    return report_freshness.latest_report(HOME / "reports")


def load_account():
    """Use the rotation plan's all-account aggregation as the single source."""
    cash, holdings, prices = current_holdings()
    return cash, {c: {"qty": qty, "price": float(prices.get(c) or 0)}
                  for c, qty in holdings.items()}


def build_plan(rotation, levels, cash, holdings, max_actions=None):
    targets = rotation.get("target_shares") or {}
    target_values = rotation.get("target_values") or {}
    reference_prices = rotation.get("reference_prices") or {}
    # Frozen plans are protection-only even if an older file says rebalance.
    rebalance = bool(rotation.get("is_rebalance_day")) and not rotation.get("gate_status")
    threshold = float(rotation.get("threshold", DEFAULT_THRESHOLD))
    locks = load_locks(str(LOCK_PATH))
    action_locks = load_locks(str(ACTION_LOCKS_PATH))
    # The plan is executed at the next open, so cooldown locks must be
    # evaluated at execution time (today), never at a future/bogus as_of.
    lock_day = date.today().isoformat()
    levels, _ = apply_locks_to_levels(levels, locks)
    level_map = {l["code"]: l for l in levels}
    equity = float(rotation.get("equity") or (cash + sum(h["qty"] * h["price"] for h in holdings.values())))
    pending_sell_cash = sum(
        (int(holdings.get(c, {}).get("qty", 0)) - int(t)) * float(holdings.get(c, {}).get("price") or 0)
        for c, t in targets.items()
        if int(holdings.get(c, {}).get("qty", 0)) > int(t)
        and should_trade(float(target_values.get(c, int(t) * float(holdings.get(c, {}).get("price") or 0))),
                         int(holdings.get(c, {}).get("qty", 0)) * float(holdings.get(c, {}).get("price") or 0),
                         equity, threshold)) * 0.99
    available_cash = cash + pending_sell_cash
    actions = []
    for code in sorted(set(targets) | set(holdings)):
        held = int(holdings.get(code, {}).get("qty", 0))
        outside = code not in targets
        target = int(targets.get(code, 0))
        delta = target - held
        lvl = level_map.get(code, {})
        price = float(holdings.get(code, {}).get("price") or 0)
        entry = float(lvl.get("entry") or price or reference_prices.get(code, 0) or 0)
        stop = float(lvl.get("stop") or 0)
        tp = float(lvl.get("tp") or 0)
        # Every executable target must carry both protective levels.  When the
        # LLM did not cover a rotation candidate, derive technical ATR levels.
        technical = False
        if requires_technical_levels(entry, stop, tp):
            # Anchor ATR to the same entry used for validation/display, so the
            # derived stop/target stay on the correct side of that entry.
            levels = atr_levels(code, entry)
            if levels:
                if stop <= 0:
                    stop = levels[0]
                if tp <= 0:
                    tp = levels[1]
                technical = True
        # Validate the FINAL levels so a technical fill cannot leave a stale
        # "missing level" warning or bypass the report's hard rules.
        warnings = validate_plan(entry, stop, tp, require_tp=False) if (stop or tp) else []
        if (stop or tp) and not (0 < stop < entry < tp):
            warnings.append("点位方向不成立（止损低于买入价且止盈高于买入价）")
        val_px = price or entry
        budget_px = float(reference_prices.get(code) or entry or 0)
        ideal = float(target_values.get(code, target * val_px))

        if outside or (not rebalance and held > 0):
            if not held or not (stop or tp):
                continue
            action, qty, trigger, basis = "持仓保护", held, "持仓保护", "轮动外持仓只做保护" if outside else "非调仓日只做保护"
        elif rebalance and delta < 0:
            if not should_trade(ideal, held * val_px, equity, threshold):
                if held and (stop or tp):
                    action, qty, trigger, basis = "持仓保护", held, "持仓保护", "低于阈值，保留止损止盈"
                else:
                    continue
            else:
                action, qty, trigger, basis = "卖出", -delta, "次日开盘价执行", "月度轮动目标减仓"
        elif rebalance and held > 0 and delta == 0 and (stop or tp):
            action, qty, trigger, basis = "持仓保护", held, "持仓保护", "目标未变，保留止损止盈"
        elif rebalance and delta > 0:
            if ideal and not should_trade(ideal, held * val_px, equity, threshold):
                if held and (stop or tp):
                    action, qty, trigger, basis = "持仓保护", held, "持仓保护", "低于阈值，保留止损止盈"
                else:
                    continue
            else:
                action, qty, trigger, basis = "买入", delta, "次日开盘价执行", "月度轮动目标加仓"
            if action == "买入" and action_lock_blocks_buy(action_locks, code, lock_day):
                action, qty = "暂缓", delta
                basis = "卖出锁定30天冷却期内，禁止买入"
            elif action == "买入" and not entry:
                action, qty = "暂缓", delta
                basis = "缺参考价，按目标股数人工执行"
            elif action == "买入" and (stop <= 0 or tp <= 0):
                action, qty = "暂缓", delta
                basis = "缺止损/止盈点位，按目标股数人工执行"
            elif action == "买入" and warnings:
                action, qty = "暂缓", delta
                basis = "点位不满足硬规则：" + "; ".join(warnings)
            elif action == "买入":
                affordable = int(max(0, available_cash) * 0.95 // (budget_px * 100)) * 100 if budget_px else 0
                if affordable <= 0:
                    action, qty = "暂缓", delta
                    basis = "资金不足一手"
                else:
                    qty = min(qty, affordable)
                    available_cash -= qty * budget_px
        else:
            continue
        if qty <= 0 and action not in ("暂缓",):
            continue
        actions.append({
            "code": code, "name": lvl.get("name", ""), "action": action,
            "quantity": int(qty), "entry": entry, "trigger": trigger, "stop": stop,
            "take_profit": tp,
            "basis": basis + ("（技术保护位(ATR)）" if technical else ""),
            "invalid_if": "Stop 触发当日不再买入同股；止损后 30 天冷却" if action == "买入" else "计划点位失效则人工确认",
        })
        if max_actions and len(actions) >= max_actions:
            break
    return actions


def render_markdown(plan, actions, market_gate: str = ""):
    status = plan.get("gate_status") or (
        "月度调仓日" if plan.get("is_rebalance_day") else "非调仓日，仅持仓保护")
    lines = [
        "## 📊 今日执行清单",
        "",
        f"状态：{status}"
        + ("（手动触发）" if plan.get("manual_rebalance") and not plan.get("gate_status") else ""),
        f"组合目标：科技 {plan.get('tech_weight', 0):.1%} / 银行 {plan.get('bank_weight', 0):.1%} / "
        f"国债 {plan.get('bond_weight', 0):.1%} / 现金 {plan.get('cash_weight', 0):.1%}",
        *([market_gate] if market_gate else []),
        "",
    ]
    if not actions:
        lines.append("今日无执行动作")
    for a in actions:
        emoji = {"买入": "🟢", "卖出": "🔴", "减仓": "🔴"}.get(a["action"], "🟡")
        name = a.get("name") or a["code"]
        trigger = f"触发价 {a['trigger']} | " if a["action"] != "持仓保护" else ""
        lines.append(
            f"{emoji} **{name}({a['code']})**: {a['action']} | {a['quantity']}股 | "
            f"{trigger}止损 {a['stop'] or '—'} | 止盈 {a['take_profit'] or '—'} | "
            f"{a['basis']}")
    return "\n".join(lines)


def atr_levels(code, reference_price=0.0):
    """ATR technical stop/take-profit in quote units for a code."""
    try:
        from src.notification import NotificationService
        return NotificationService._technical_levels(code, reference_price)
    except Exception:
        return None


def fallback_levels_from_report(report, codes, known):
    """Recover stop/take-profit levels for low-score holdings from detail text."""
    if not report:
        return []
    text = Path(report).read_text(encoding="utf-8", errors="replace")
    out = []
    for code in codes:
        if code in known:
            continue
        starts = [m.start() for m in re.finditer(re.escape(code), text)]
        if not starts:
            continue
        pos = starts[-1]
        end = text.find("\n## ", pos)
        seg = text[pos: end if end != -1 else len(text)]
        name_match = re.search(r"##\s+[^\n]*?([^\s#*]+)\s*\(" + re.escape(code) + r"\)", text)
        stop_match = (re.search(r"清仓止损位[：:]?\s*([\d.]+)", seg)
                      or re.search(r"([\d.]+)\s*止损位", seg)
                      or re.search(r"跌破\s*([\d.]+)", seg))
        price = 0.0
        if hasattr(codes, "get"):
            price = float((codes.get(code) or {}).get("price") or 0)
        technical = atr_levels(code, price)
        stop = float(stop_match.group(1)) if stop_match else 0.0
        tp = 0.0
        if technical:
            atr_stop, atr_tp = technical
            if stop <= 0:
                stop = atr_stop
            if atr_tp > max(stop, price):
                tp = atr_tp
        if stop <= 0:
            continue
        out.append({"code": code, "name": name_match.group(1) if name_match else code,
                    "entry": 0.0, "stop": stop, "tp": tp})
    return out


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
    try:
        as_of = datetime.strptime(plan["as_of"], "%Y-%m-%d").date()
        if (date.today() - as_of).days > 4:
            print(f"rotation plan stale as_of={plan['as_of']}, skip")
            return 1
    except Exception:
        print("rotation plan as_of invalid, skip")
        return 1
    report = latest_report()
    levels = extract_levels(str(report)) if report else []
    cash, holdings = load_account()
    levels += fallback_levels_from_report(report, holdings, {l["code"] for l in levels})
    equity = cash + sum(h["qty"] * h["price"] for h in holdings.values())
    actions = build_plan(plan, levels, cash, holdings)
    gate_annotation = market_gate_annotation()
    md = render_markdown(plan, actions, market_gate=gate_annotation)
    Path(args.json_out).write_text(json.dumps(
        {"rotation": plan, "equity": equity, "actions": actions,
         "market_gate": gate_annotation},
        ensure_ascii=False, indent=2), encoding="utf-8")
    Path(args.md_out).write_text(md + "\n", encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
