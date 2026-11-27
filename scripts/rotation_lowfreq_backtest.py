#!/usr/bin/env python3
"""Low-frequency spot rotation backtest with real A-share fees.

Monthly/weekly rebalance, min deviation, max position cap, 100-share lots.
Research only: no orders, no integration with the daily flow.
"""
import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.tech_bank_rotation import load_bars, macd_signal, ema, trade_cost  # noqa: E402

DEFAULT_TECH = ["002371", "600460", "002049", "603986", "300661",
                "603501", "600584", "002156"]
DEFAULT_BANK = ["601166", "600036", "000001", "601288", "600028", "601857",
                "601398", "601939", "601988", "601328", "600016", "601088",
                "600900", "601998"]


def should_trade(target_value, current_value, equity, threshold):
    return abs(target_value - current_value) > threshold * equity


def build_panel(codes, start, end, adjust):
    opens, closes = {}, {}
    for code in codes:
        df = load_bars(code, start, end, adjust=adjust)
        opens[code] = df["open"]
        closes[code] = df["close"]
    op = pd.concat(opens, axis=1).dropna().loc[start:end]
    return op, pd.concat(closes, axis=1).reindex(op.index)


def simulate(op, cl, tech, bank, capital, lot, threshold, max_pos, freq, adjust):
    dif = {c: ema(cl[c], 26) - ema(cl[c], 52) for c in tech}
    dea = {c: ema(dif[c], 5) for c in tech}
    hist = {c: dif[c] - dea[c] for c in tech}
    mom = {c: cl[c] / cl[c].shift(20) - 1 for c in bank}
    shares = {c: 0 for c in op.columns}
    cash = float(capital)
    equity = float(capital)
    curve, trades = [], 0
    period_key = None

    for i in range(1, len(op)):
        date = op.index[i]
        if freq == "M":
            key = (date.year, date.month)
        else:
            key = (date.isocalendar().year, date.isocalendar().week)
        do_rebalance = key != period_key
        period_key = key

        if do_rebalance:
            on = [c for c in tech if dif[c].iloc[i - 1] > dea[c].iloc[i - 1]]
            on = sorted(on, key=lambda c: hist[c].iloc[i - 1], reverse=True)[:max_pos]
            tech_w = sum(dif[c].iloc[i - 1] > dea[c].iloc[i - 1] for c in tech) / len(tech)
            bank_slots = max(0, min(len(bank), max_pos - len(on)))
            bank_pick = sorted(bank, key=lambda c: mom[c].iloc[i - 1],
                               reverse=True)[:bank_slots]
            target = {c: 0.0 for c in op.columns}
            for c in on:
                target[c] = equity * tech_w / len(on) if on else 0.0
            for c in bank_pick:
                target[c] = equity * (1 - tech_w) / len(bank_pick) if bank_pick else 0.0

            for c in op.columns:
                px = op[c].iloc[i]
                want = int(target[c] // (px * lot)) * lot
                if not should_trade(target[c], shares[c] * px, equity, threshold):
                    continue
                delta = want - shares[c]
                if delta:
                    fee = trade_cost(abs(delta) * px, date, delta < 0)
                    cash -= delta * px + fee
                    shares[c] = want
                    trades += 1
        equity = cash + sum(shares[c] * cl[c].iloc[i] for c in op.columns)
        curve.append(equity)

    return pd.Series(curve, index=op.index[1:]), trades


def summarize(equity, capital):
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    cagr = ((equity.iloc[-1] / capital) ** (1 / years) - 1) * 100
    dd = ((equity / equity.cummax()) - 1).min() * 100
    return {"cagr": round(cagr, 2), "maxdd": round(dd, 2),
            "final": round(equity.iloc[-1], 2), "years": round(years, 2)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tech", default=",".join(DEFAULT_TECH))
    p.add_argument("--bank", default=",".join(DEFAULT_BANK))
    p.add_argument("--capital", type=float, default=50_000)
    p.add_argument("--lot", type=int, default=100)
    p.add_argument("--threshold", type=float, default=0.05)
    p.add_argument("--max-pos", type=int, default=10)
    p.add_argument("--freq", choices=["M", "W"], default="M")
    p.add_argument("--adjust", default="", choices=["", "qfq"])
    p.add_argument("--start", default="20210101")
    p.add_argument("--end", default="20261127")
    p.add_argument("--json-out", default="")
    args = p.parse_args()

    tech = [c.strip() for c in args.tech.split(",") if c.strip()]
    bank = [c.strip() for c in args.bank.split(",") if c.strip()]
    op, cl = build_panel(tech + bank, args.start, args.end, args.adjust)
    eq, trades = simulate(op, cl, tech, bank, args.capital, args.lot,
                          args.threshold, args.max_pos, args.freq, args.adjust)
    summary = summarize(eq, args.capital)
    summary["trades"] = trades
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
