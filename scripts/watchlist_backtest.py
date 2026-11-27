#!/usr/bin/env python3
"""Backtest multiple long-only strategies on the full DSA watchlist.

Data comes from akshare qfq daily bars (works for A-share stocks, ETFs and
LOFs). No API key required. This module only researches; it never trades.
"""
import json
import statistics
import sys
from datetime import datetime
from pathlib import Path

import akshare as ak

HOME = Path(__file__).resolve().parent.parent
CODES = ["513310", "600021", "003035", "160644", "003816", "501018", "161116"]
START, END = "20210101", "20261127"


def cagr(final_equity: float, years: float) -> float:
    if years <= 0:
        return 0.0
    return (final_equity ** (1 / years) - 1) * 100


def sma(values, n):
    if len(values) < n:
        return None
    return sum(values[-n:]) / n


def atr(highs, lows, closes, n=14):
    if len(closes) < n + 1:
        return 0.0
    trs = []
    for i in range(len(closes) - n, len(closes)):
        trs.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]),
                       abs(lows[i] - closes[i - 1])))
    return sum(trs) / n


def rsi(closes, n=14):
    if len(closes) < n + 1:
        return 50.0
    gains = losses = 0.0
    for i in range(len(closes) - n, len(closes)):
        ch = closes[i] - closes[i - 1]
        if ch > 0:
            gains += ch
        else:
            losses -= ch
    if losses == 0:
        return 100.0
    return 100 - 100 / (1 + (gains / n) / (losses / n))


def trend_gate(closes, highs, lows) -> bool:
    """MA10/MA30 uptrend gate with ATR chop filter."""
    ma10, ma30 = sma(closes, 10), sma(closes, 30)
    if ma10 is None or ma30 is None or len(closes) < 36:
        return False
    a = atr(highs, lows, closes)
    if a <= 0 or abs(ma10 - ma30) < 0.2 * a:
        return False
    ma10_5 = sum(closes[-15:-5]) / 10
    ma30_5 = sum(closes[-35:-5]) / 30
    return ma10 > ma30 and ma10 >= ma10_5 and ma30 >= ma30_5 * 0.99


def load(code):
    if code[0] in "56" or len(code) == 5:
        df = ak.fund_etf_hist_em(symbol=code, period="daily",
                                 start_date=START, end_date=END, adjust="qfq")
    else:
        df = ak.stock_zh_a_hist(symbol=code, period="daily",
                                start_date=START, end_date=END, adjust="qfq")
    rows = []
    for _, r in df.iterrows():
        rows.append({
            "date": str(r["日期"]), "open": float(r["开盘"]),
            "close": float(r["收盘"]), "high": float(r["最高"]),
            "low": float(r["最低"]), "volume": float(r.get("成交量", 0)),
        })
    return rows


def run_strategy(rows, name):
    closes = [r["close"] for r in rows]
    highs = [r["high"] for r in rows]
    lows = [r["low"] for r in rows]
    vols = [r["volume"] for r in rows]
    equity, pos, entry, stop = 1.0, False, None, None
    trades = 0
    start = 35
    years = (datetime.strptime(rows[-1]["date"], "%Y-%m-%d") -
             datetime.strptime(rows[start]["date"], "%Y-%m-%d")).days / 365.25

    if name == "buy_hold":
        return cagr(closes[-1] / closes[start], years), 1

    def buy(i, px, sl=None):
        nonlocal equity, pos, entry, stop, trades
        if not pos:
            pos, entry, stop = True, px, sl
            trades += 1

    def sell(px):
        nonlocal equity, pos, entry, stop
        if pos:
            equity *= px / entry
            pos, entry, stop = False, None, None

    for i in range(start, len(rows) - 1):
        c, h, l = closes[i], highs[i], lows[i]
        next_c = rows[i + 1]["open"]
        if name in ("ma_cross", "ma_cross_gated", "ma_cross_atr", "ma_cross_gated_atr"):
            m10, m30 = sma(closes[:i+1], 10), sma(closes[:i+1], 30)
            p10, p30 = sma(closes[:i], 10), sma(closes[:i], 30)
            gated = "gated" in name
            use_atr = "atr" in name
            if not pos and m10 > m30 and p10 <= p30:
                if not gated or trend_gate(closes[:i+1], highs[:i+1], lows[:i+1]):
                    sl = next_c - 2 * atr(highs[:i+1], lows[:i+1], closes[:i+1]) if use_atr else None
                    buy(i + 1, next_c, sl)
            elif pos:
                trail = stop
                if use_atr and trail is not None:
                    trail = max(trail, c - 2 * atr(highs[:i+1], lows[:i+1], closes[:i+1]))
                if trail is not None and l <= trail:
                    sell(trail)
                elif m10 < m30 and p10 >= p30:
                    sell(next_c)
        elif name == "gated_pullback":
            m20 = sma(closes[:i+1], 20)
            a = atr(highs[:i+1], lows[:i+1], closes[:i+1])
            if not pos and trend_gate(closes[:i+1], highs[:i+1], lows[:i+1]):
                if m20 and l <= m20 * 1.01 and c >= m20 * 0.96 and rsi(closes[:i+1]) < 45:
                    buy(i + 1, next_c, next_c - 2 * a)
            elif pos:
                if l <= stop or c >= entry + 2 * (entry - stop):
                    sell(stop if l <= stop else c)
        elif name == "gated_breakout":
            a = atr(highs[:i+1], lows[:i+1], closes[:i+1])
            prev_high = max(highs[max(0, i-20):i])
            avg_vol = sum(vols[max(0, i-5):i]) / min(5, i)
            if not pos and trend_gate(closes[:i+1], highs[:i+1], lows[:i+1]):
                if c > prev_high * 1.01 and (avg_vol == 0 or vols[i] > avg_vol * 1.2):
                    buy(i + 1, next_c, next_c - 2 * a)
            elif pos:
                if l <= stop or c < sma(closes[:i+1], 10):
                    sell(stop if l <= stop else c)
        elif name == "rsi_trend":
            m50, m200 = sma(closes[:i+1], 50), sma(closes[:i+1], 200)
            if not pos and rsi(closes[:i+1]) < 30 and m200 and c > m200:
                buy(i + 1, next_c)
            elif pos and (rsi(closes[:i+1]) > 60 or (m50 and c < m50)):
                sell(next_c)
    if pos:
        equity *= closes[-1] / entry
    return cagr(equity, years), trades


STRATEGIES = ["buy_hold", "ma_cross", "ma_cross_gated", "ma_cross_atr",
              "ma_cross_gated_atr", "gated_pullback", "gated_breakout", "rsi_trend"]


def main():
    results = {}
    for code in CODES:
        try:
            rows = load(code)
            results[code] = {name: run_strategy(rows, name) for name in STRATEGIES}
        except Exception as exc:
            print(code, "ERR", str(exc)[:80], file=sys.stderr)
    print(f"{'strategy':<18}{'avg/yr':>9}{'median':>9}{'worst':>9}{'best':>9}{'profitable':>12}")
    for name in STRATEGIES:
        vals = [results[c][name][0] for c in results]
        if not vals:
            continue
        print(f"{name:<18}{statistics.mean(vals):>8.2f}%{statistics.median(vals):>8.2f}%"
              f"{min(vals):>8.2f}%{max(vals):>8.2f}%"
              f"{sum(1 for v in vals if v > 0)}/{len(vals):>8}")
    print("\nper-symbol:")
    for code in results:
        print(code, " ".join(f"{n}={results[code][n][0]:.1f}%/{results[code][n][1]}t" for n in STRATEGIES))

    out = HOME / "data" / "watchlist_multi_backtest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "start": START, "end": END, "source": "akshare qfq",
        "results": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nsaved {out}")


if __name__ == "__main__":
    main()
