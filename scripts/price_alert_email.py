#!/usr/bin/env python3
"""触价邮件提醒 — 盘中轮询实时价, 触达日报买卖位即发邮件 (2026-11-17 v3)

定位 (Nathaniel 定): 盘中提醒只做一件事 —— 报告"日报挂单计划的价位被触达了"。
方向和操作以日报计划为唯一权威, 本脚本不叠加任何自己的分析 (v2 的 MA 破位
卖出层已删除, 它会与日报的加仓建议打架)。

价位 (来自每日日报 extract_levels):
  回落买入位 → 触达 = 可挂单买入 (含股数建议: 5%风险预算/止损距离, 上限现金30%)
  清仓止损位 → 触达 = 计划止损 (持仓则提示按计划止损处理)
  全部止盈位 → 触达 = 计划止盈
防重复: ~/.price_alert_state.json 每日每码每价位只发一次
cron: */2 9-15 * * 1-5 (时段过滤在脚本内: 09:30-11:30 / 13:00-15:00)
用法: python3 scripts/price_alert_email.py [--dry] [--force]"""
import json
import os
import sys
from datetime import datetime, timedelta, date
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME))
sys.path.insert(0, str(HOME / "scripts"))

from scripts import report_freshness  # noqa: E402
from scripts.rotation_lowfreq_backtest import DEFAULT_THRESHOLD  # noqa: E402

LOG = HOME / "logs" / f"price_alert_{datetime.now():%Y%m%d}.log"
STATE = os.path.expanduser("~/.price_alert_state.json")
ACTION_LOCKS = HOME / "data" / "action_locks.json"
LOCK_PATH = HOME / "data" / "plan_locks.json"
DRY = "--dry" in sys.argv
FORCE = "--force" in sys.argv

# 空仓只认“买入”；已持仓时，持有/持仓保护/加仓也允许在回落买入位提醒加仓。
BUY_ACTIONS = ("", "买入")
ADD_ACTIONS = ("加仓", "持有", "持仓保护")


def allow_entry_alert(action, held_qty):
    if action in BUY_ACTIONS:
        return True
    return bool(held_qty) and action in ADD_ACTIONS


def log(msg):
    with open(LOG, "a") as f:
        f.write(f"[{datetime.now():%H:%M:%S}] {msg}\n")


def plus_days(day_text: str, days: int) -> str:
    return (datetime.strptime(day_text, "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")


def in_trading_hours(now):
    if now.weekday() >= 5:
        return False
    hm = now.hour * 100 + now.minute
    return 930 <= hm <= 1130 or 1300 <= hm <= 1500


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def save_state(state):
    cutoff = (datetime.now().date() - timedelta(days=7)).isoformat()
    trimmed = {k: v for k, v in state.items() if k >= cutoff}
    with open(STATE, "w") as f:
        json.dump(trimmed, f, ensure_ascii=False)


def load_rotation_plan():
    """最近一次晚间轮动目标；过期则忽略，避免盘中用僵尸计划。"""
    path = HOME / "data" / "rotation_orders.json"
    try:
        plan = json.load(open(path, encoding="utf-8"))
        as_of = datetime.strptime(plan["as_of"], "%Y-%m-%d").date()
        if (datetime.now().date() - as_of).days > 4:
            log(f"轮动计划过期 as_of={plan['as_of']}, 盘中按原挂单逻辑")
            return None
        return plan
    except Exception:
        return None


def load_unified_levels():
    """触价点位优先来自一体化执行清单；过期或缺失则回退日报 extract_levels。"""
    path = HOME / "data" / "unified_plan.json"
    try:
        payload = json.load(open(path, encoding="utf-8"))
        plan = payload.get("rotation") or {}
        as_of = datetime.strptime(plan["as_of"], "%Y-%m-%d").date()
        if (datetime.now().date() - as_of).days > 4:
            return None
        levels = []
        for a in payload.get("actions") or []:
            levels.append({
                "code": a["code"], "name": a.get("name", ""),
                "entry": float(a.get("entry") or 0),
                "stop": float(a.get("stop") or 0),
                "tp": float(a.get("take_profit") or 0),
                "unified_action": a.get("action", ""),
            })
        return levels
    except Exception:
        return None


def rotation_scope(plan, held):
    """返回 (是否调仓日, 可买集合, 可卖/减仓集合, 轮动外持仓集合)。"""
    if not plan:
        return None, set(), set(), set()
    from scripts.rotation_lowfreq_backtest import should_trade
    targets = plan.get("target_shares") or {}
    target_values = plan.get("target_values") or {}
    reference_prices = plan.get("reference_prices") or {}
    equity = float(plan.get("equity") or 0)
    threshold = float(plan.get("threshold", DEFAULT_THRESHOLD))
    # A frozen plan may still carry a stale is_rebalance_day from an older
    # writer; freeze must suppress intraday rotation trades too.
    rebalance = bool(plan.get("is_rebalance_day")) and not plan.get("gate_status")
    def qty(c):
        pos = held.get(c) or {}
        return int(pos.get("qty", 0) or 0) if isinstance(pos, dict) else int(pos or 0)

    def allowed(c, t):
        ref = float(reference_prices.get(c, 0))
        ideal = float(target_values.get(c, t * ref))
        current = qty(c) * ref
        return should_trade(ideal, current, equity, threshold)
    buy = {c for c, t in targets.items() if t > qty(c) and allowed(c, t)} if rebalance else set()
    sell = {c for c, t in targets.items() if t < qty(c) and allowed(c, t)} if rebalance else set()
    outside = {c for c in held if c not in targets}
    return rebalance, buy, sell, outside


def latest_report():
    return report_freshness.latest_report(HOME / "reports")


def tencent_quotes(codes):
    codes = [c for c in dict.fromkeys(codes) if c]
    out = {}
    if not codes:
        return out
    full = ",".join(
        (c if c.startswith(("sh", "sz", "bj")) else
         f"bj{c}" if c.startswith(("4", "8", "92")) else
         f"sz{c}" if c.startswith(("123", "127", "128")) else
         f"sh{c}" if c.startswith(("11", "12", "13", "5", "6", "9")) else f"sz{c}")
        for c in codes)
    import urllib.request
    req = urllib.request.Request(f"https://qt.gtimg.cn/q={full}", headers={"User-Agent": "Mozilla/5.0"})
    try:
        payload = urllib.request.urlopen(req, timeout=8).read().decode("gbk").strip()
    except Exception as exc:
        log(f"行情拉取失败: {exc}")
        return out
    for line in payload.split(";"):
        if "=" not in line:
            continue
        p = line.split("~")
        if len(p) > 3:
            k = p[0].split("=")[0][-8:]
            sym = k[2:] if k[:2] in ("sh", "sz", "bj") else k
            try:
                out[sym] = {"price": float(p[3]), "name": p[1]}
            except ValueError:
                pass
    return out


def portfolio():
    """(持仓{sym:{qty,cost}}, 可用现金) — 持仓来自PortfolioService, 现金来自事件重放"""
    from src.services.portfolio_service import PortfolioService
    from scripts.rotation_orders import current_holdings
    snap = PortfolioService().get_portfolio_snapshot(include_realtime=False)
    # Same all-active-account cash source as rotation/unified plans.
    cash, _, _ = current_holdings()
    held = {}
    for a in (snap.get("accounts") or []):
        for p in (a.get("positions") or []):
            if (p.get("quantity") or 0) > 0:
                held[p["symbol"]] = {"qty": p.get("quantity") or 0, "cost": p.get("avg_cost") or 0}
    return held, cash


def main():
    from next_day_plan import extract_levels
    from src.services.plan_lock import (
        action_lock_blocks_buy, alert_decisions, apply_locks_to_levels,
        filter_levels_for_locking, load_locks, position_size_guard,
        prune_stale_locks, save_locks, validate_plan,
    )

    now = datetime.now()
    today = now.date().isoformat()
    if not in_trading_hours(now) and not FORCE:
        return 0
    report = latest_report()
    if not report:
        log("无日报文件, 跳过")
        return 0
    levels = extract_levels(str(report))
    unified_levels = load_unified_levels()
    if unified_levels:
        levels = unified_levels
        log(f"触价点位来自一体化执行清单: {len(levels)}条")
    try:
        from src.services.portfolio_service import PortfolioService
        _snap = PortfolioService().get_portfolio_snapshot(include_realtime=False)
        held_codes = {
            str(p["symbol"]).strip()
            for account in (_snap.get("accounts") or [])
            for p in (account.get("positions") or [])
            if (p.get("quantity") or 0) > 0
        }
    except Exception:
        held_codes = None
    if held_codes is not None:
        levels = filter_levels_for_locking(levels, held_codes)
    # Lock the exit plan: stop may only move up, target may never move down.
    locks = load_locks(str(LOCK_PATH))
    before = {l["code"]: (l.get("stop"), l.get("tp")) for l in levels}
    levels, locks = apply_locks_to_levels(levels, locks)
    if held_codes is not None:
        locks = prune_stale_locks(locks, held_codes)
    if not DRY:
        save_locks(str(LOCK_PATH), locks)
    for l in levels:
        old = before.get(l["code"])
        if old and old != (l.get("stop"), l.get("tp")):
            log(f"计划锁定 {l['code']}: 止损/止盈保持 {l.get('stop')}/{l.get('tp')} "
                f"(日报建议 {old[0]}/{old[1]})")
        warnings = validate_plan(l.get("entry", 0), l.get("stop", 0), l.get("tp", 0))
        if warnings:
            log(f"点位校验 {l['code']}: {'; '.join(warnings)}")
    held, cash = portfolio()
    rotation = load_rotation_plan()
    rebalance, rot_buy, rot_sell, rot_outside = rotation_scope(rotation, held)
    tag = "[轮动调仓]" if rebalance else "[持仓保护]"
    if rotation:
        log(f"轮动过滤: as_of={rotation.get('as_of')} rebalance={rebalance} "
            f"buy={','.join(sorted(rot_buy)) or '-'} sell={','.join(sorted(rot_sell)) or '-'} "
            f"outside={','.join(sorted(rot_outside)) or '-'}")

    quote_codes = {l["code"] for l in levels}
    quote_codes |= set(held)
    quotes = tencent_quotes(quote_codes)
    equity = cash + sum(
        held[sym]["qty"] * quotes[sym]["price"]
        for sym in held if sym in quotes
    )

    state = load_state()
    action_locks = load_locks(str(ACTION_LOCKS))
    day = state.setdefault(today, {})
    if FORCE:
        for k in list(day):
            day[k] = {}
    triggers = []

    for l in levels:
        code = l["code"]
        q = quotes.get(code)
        if not q:
            continue
        px = q["price"]
        st = day.setdefault(code, {})
        nm = f"{q.get('name')}({code})" if q.get("name") else f"{l.get('name')}({code})"
        held_qty = held.get(code, {}).get("qty")

        dec = alert_decisions(l, px, st, is_add=bool(held_qty))
        if rotation and code not in rot_buy and dec["buy"]:
            log(f"轮动过滤 {code}: 非调仓日或非目标股, 抑制买入提醒")
            dec = dict(dec)
            dec["buy"] = False
            dec["reason"] = "轮动目标外"

        # 止损优先：一旦触发，当天该码不再出买入提醒，并撤销先前提示。
        if dec["stop"]:
            q_txt = f"持仓 {held_qty:,}股 — 按计划止损处理" if held_qty else "该信号作废, 勿接"
            if st.get("add"):
                prior = "；今日加仓提醒作废"
            elif st.get("entry"):
                prior = "；今日买入位提醒作废"
            else:
                prior = ""
            triggers.append(
                f"{tag} 🔴 止损位触达 | {nm} 现价 {px:.2f} < 计划止损位 {l['stop']:.2f}\n"
                f"   → {q_txt}{prior}")
            st["stop"] = True
            action_locks[code] = {"action": "卖出", "until": plus_days(today, 30)}

        # 回落买入位: 触达、赔率达标且不在卖出冷却期才提醒
        if action_lock_blocks_buy(action_locks, code, today) and dec["buy"]:
            log(f"方向锁定 {code}: 止损后30天冷却，抑制买入提醒")
            st["suppressed_buy"] = True

        action = l.get("unified_action", "")
        entry_ok = allow_entry_alert(action, held_qty)
        position_too_big = False
        if (dec["buy"] and entry_ok and held_qty and equity > 0
                and held_qty * px >= equity * 0.30):
            position_too_big = True
            log(f"加仓拦截 {code}: 现有持仓 {held_qty * px:.0f} 已达总权益30%")
            st["suppressed_buy"] = True

        if (dec["buy"] and entry_ok and not position_too_big
                and not st.get("stop") and not action_lock_blocks_buy(action_locks, code, today)):
            size_warnings = position_size_guard(l["entry"], l["stop"], cash, equity)
            if size_warnings:
                log(f"仓位拦截 {code}: {'; '.join(size_warnings)}")
                st["suppressed_buy"] = True
            else:
                is_add = bool(held_qty)
                if held_qty:
                    qty_txt = f"已持仓 {held_qty:,}股, 加仓数量按你的资金计划执行"
                elif l.get("stop", 0) > 0 and l["entry"] > l["stop"]:
                    budget = cash * 0.05
                    lots = int(budget / (l["entry"] - l["stop"]) // 100) * 100
                    cap = int(cash * 0.3 / l["entry"] // 100) * 100
                    lots = min(lots, cap)
                    qty_txt = f"风险预算建议 {lots}股" if lots >= 100 else "资金不足一手风险预算, 自行斟酌"
                else:
                    qty_txt = "挂单买入"
                label = "加仓位触达" if is_add else "买入位触达"
                triggers.append(
                    f"{tag} 🟢 {label} | {nm} 现价 {px:.2f} ≤ 计划买入位 {l['entry']:.2f}\n"
                    f"   → 可挂单{'加仓' if is_add else '买入'} ({qty_txt}; "
                    f"计划止损 {l.get('stop', 0) or '—'} / 止盈 {l.get('tp', 0) or '—'})")
                st["entry"] = True
                if is_add:
                    st["add"] = True
                action_locks[code] = {"action": "买入", "until": plus_days(today, 3)}
        elif dec["reason"] and not st.get("suppressed_buy") and l.get("entry", 0) > 0 and px <= l["entry"]:
            log(f"买入提醒抑制 {code}: {dec['reason']}")
            st["suppressed_buy"] = True

        # 全部止盈位: 触达 = 计划止盈
        if l.get("tp", 0) > 0 and not st.get("tp") and px >= l["tp"] and (not rotation or code in held):
            q_txt = f"持仓 {held_qty:,}股 — 按计划止盈处理" if held_qty else ""
            triggers.append(
                f"{tag} 🎯 止盈位触达 | {nm} 现价 {px:.2f} ≥ 计划止盈位 {l['tp']:.2f}\n"
                f"   → {q_txt}")
            st["tp"] = True

    if DRY:
        if triggers:
            log(f"[DRY] 触发 {len(triggers)} 条(不发送不落状态):\n" + "\n".join(f"- {t}" for t in triggers))
        else:
            log(f"[DRY] 轮询: {len(levels)}价位/{len(held)}持仓, 无触发")
        return 0

    if not triggers:
        log(f"轮询: {len(levels)}价位/{len(held)}持仓, 无触发")
        return 0
    body = "\n".join(f"- {t}" for t in triggers)
    log(f"触发 {len(triggers)} 条:\n" + body)
    try:
        from src.config import Config
        from src.notification_sender.email_sender import EmailSender
        ok = EmailSender(Config._load_from_env()).send_to_email(
            body, subject=f"📈 触价提醒 ({now:%H:%M}) {len(triggers)}条")
    except Exception as e:
        log(f"邮件发送异常: {e}")
        return 1
    if not ok:
        log("邮件发送失败, 本轮状态未落盘, 下轮重试")
        return 1
    save_locks(str(ACTION_LOCKS), action_locks)
    save_state(state)
    log("邮件发送: 成功")
    return 0


if __name__ == "__main__":
    sys.exit(main())
