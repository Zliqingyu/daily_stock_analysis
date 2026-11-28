#!/usr/bin/env python3
"""Generate the next-open target allocation from the tech/bank rotation rule.

Research/advice helper only: it never places orders. It reads qfq daily bars,
computes the MACD trend state at the latest close, and prints the tech/bank
target weights plus integer-lot share targets for a given account size.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.tech_bank_rotation import (
    DEFAULT_BANK,
    DEFAULT_TECH,
    load_panel,
    macd_signal,
)


def build_plan(tech, bank, start, end, fast, slow, signal, capital, lot_size, as_of=None):
    op, cl = load_panel(tech + bank, start, end)
    if as_of:
        op = op.loc[:as_of]
        cl = cl.loc[:as_of]
    if len(cl) < slow + 5:
        raise ValueError("not enough bars for MACD warmup")
    date = cl.index[-1]
    states = {c: float(macd_signal(cl[c], fast, slow, signal).iloc[-1]) for c in tech}
    tech_on = [c for c, s in states.items() if s == 1.0]
    tech_weight = len(tech_on) / len(tech)
    bank_weight = 1.0 - tech_weight

    plan = {
        "as_of": str(date.date()),
        "macd": {"fast": fast, "slow": slow, "signal": signal},
        "tech_weight": round(tech_weight, 4),
        "bank_weight": round(bank_weight, 4),
        "tech_on": tech_on,
        "tech_off": [c for c in tech if c not in tech_on],
        "pricing_note": "share targets use the latest close as a proxy; execute at next open",
    }

    if capital > 0:
        targets = {}
        for c in tech_on:
            px = float(cl[c].iloc[-1])
            targets[c] = int((capital / len(tech)) // (px * lot_size)) * lot_size
        bank_each = capital * bank_weight / len(bank)
        for c in bank:
            px = float(cl[c].iloc[-1])
            targets[c] = int(bank_each // (px * lot_size)) * lot_size
        plan["capital"] = capital
        plan["lot_size"] = lot_size
        plan["target_shares"] = targets
        plan["estimated_cash"] = round(
            capital - sum(targets[c] * float(cl[c].iloc[-1]) for c in targets), 2)
    return plan


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tech-codes", default=",".join(DEFAULT_TECH))
    p.add_argument("--bank-codes", default=",".join(DEFAULT_BANK))
    p.add_argument("--start", default="20210101")
    p.add_argument("--end", default=pd.Timestamp.now().strftime("%Y%m%d"))
    p.add_argument("--as-of", default="")
    p.add_argument("--fast", type=int, default=26)
    p.add_argument("--slow", type=int, default=52)
    p.add_argument("--signal", type=int, default=5)
    p.add_argument("--capital", type=float, default=0.0)
    p.add_argument("--lot-size", type=int, default=100)
    p.add_argument("--json-out", default="data/rotation_plan.json")
    args = p.parse_args()

    tech = [c.strip() for c in args.tech_codes.split(",") if c.strip()]
    bank = [c.strip() for c in args.bank_codes.split(",") if c.strip()]
    plan = build_plan(tech, bank, args.start, args.end, args.fast, args.slow,
                      args.signal, args.capital, args.lot_size, args.as_of or None)

    print(f"as of {plan['as_of']} close:")
    print(f"  tech target = {plan['tech_weight']:.1%}  ({', '.join(plan['tech_on']) or 'none'})")
    print(f"  bank target = {plan['bank_weight']:.1%}  ({len(bank)} names equal weight)")
    if "target_shares" in plan:
        for code, shares in plan["target_shares"].items():
            print(f"  {code}: {shares} shares")
        print(f"  estimated cash = {plan['estimated_cash']:.2f}")

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"saved {out}")


if __name__ == "__main__":
    main()
