#!/usr/bin/env python3
"""Research-only tech/bank rotation backtest.

The tech leg holds a basket of semiconductor stocks gated by a MACD trend
filter. Capital not used by the tech leg is rotated into an equal-weight bank
/dividend basket. Signals are computed at close t and executed at open t+1.

This script never places orders and is not wired into the daily analysis flow.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import akshare as ak
import numpy as np
import pandas as pd

DEFAULT_TECH = ["688981", "002371", "603501", "300661", "688012", "600460"]
DEFAULT_BANK = ["601166", "600036", "000001", "601288", "600028", "601857"]
MIN_COMMISSION = 5.0
STAMP_CHANGE = pd.Timestamp("2023-08-28")

# Eastmoney resets connections for minutes at a time. After this many failed
# codes in one process, skip it for the rest of the run instead of paying the
# timeout for every remaining symbol.
_EM_FAILURES = 0
_EM_MAX_FAILURES = 3


def _retry(fn, attempts: int = 3, delay: float = 1.0):
    """Call fn with exponential backoff and re-raise the last error."""
    last_exc = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if i + 1 < attempts:
                time.sleep(delay * (2 ** i))
    raise last_exc


def _exchange_symbol(code: str) -> str:
    if code.startswith(("4", "8")):
        return "bj" + code
    if code.startswith(("6", "5", "9")):
        return "sh" + code
    return "sz" + code


def _fetch_eastmoney(code, start, end, adjust, is_fund):
    if is_fund:
        return ak.fund_etf_hist_em(symbol=code, period="daily",
                                   start_date=start, end_date=end, adjust=adjust)
    return ak.stock_zh_a_hist(symbol=code, period="daily",
                              start_date=start, end_date=end, adjust=adjust)


def _fetch_tencent(code, start, end, adjust):
    return ak.stock_zh_a_hist_tx(symbol=_exchange_symbol(code), start_date=start,
                                 end_date=end, adjust=adjust, timeout=20)


def _fetch_sina(code, start, end, adjust, is_fund):
    symbol = _exchange_symbol(code)
    if is_fund:
        df = ak.fund_etf_hist_sina(symbol=symbol).copy()
        df["date"] = pd.to_datetime(df["date"])
        mask = ((df["date"] >= pd.to_datetime(start))
                & (df["date"] <= pd.to_datetime(end)))
        return df.loc[mask]
    return ak.stock_zh_a_daily(symbol=symbol, start_date=start,
                               end_date=end, adjust=adjust)


def load_bars(code: str, start: str, end: str, adjust: str = "qfq") -> pd.DataFrame:
    global _EM_FAILURES

    is_fund = len(code) == 5 or code[0] in "15"
    errors = []
    df = pd.DataFrame()

    if _EM_FAILURES < _EM_MAX_FAILURES:
        try:
            df = _retry(lambda: _fetch_eastmoney(code, start, end, adjust, is_fund),
                        attempts=2)
        except Exception as exc:
            _EM_FAILURES += 1
            errors.append(f"eastmoney: {exc}")
            print(f"[rotation] {code} eastmoney failed: {exc}", file=sys.stderr)
    else:
        errors.append("eastmoney: skipped after repeated failures")

    if df is None or df.empty:
        sources = (
            ("tencent", lambda: _fetch_tencent(code, start, end, adjust)),
            ("sina", lambda: _fetch_sina(code, start, end, adjust, is_fund)),
        )
        for name, fetch in sources:
            try:
                df = _retry(fetch, attempts=3)
            except Exception as exc:
                errors.append(f"{name}: {exc}")
                continue
            if df is not None and not df.empty:
                print(f"[rotation] {code} fell back to {name}", file=sys.stderr)
                break

    if df is None or df.empty:
        raise RuntimeError(
            f"load_bars({code}) failed from all sources: {'; '.join(errors)}")

    df = df.rename(columns={"日期": "date", "开盘": "open", "收盘": "close",
                            "最高": "high", "最低": "low", "成交量": "volume"})
    required = ("date", "open", "high", "low", "close", "volume")
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(
            f"load_bars({code}) missing columns {missing}: {list(df.columns)}")
    # Long qfq history can contain non-positive adjusted prices after large
    # corporate actions; those bars produce infinite returns and must be dropped.
    df = df[(df["open"] > 0) & (df["close"] > 0)].copy()
    df["date"] = pd.to_datetime(df["date"])
    return df.set_index("date").sort_index()


def trade_cost(value: float, date, is_sell: bool, rate: float = 0.001,
               min_commission: float = MIN_COMMISSION,
               stamp_exempt: bool = False) -> float:
    """A-share commission (min 5 yuan) plus stamp duty on sells.

    ETFs and LOFs are stamp-duty exempt; A-share stocks are not.
    """
    commission = max(min_commission, abs(value) * rate)
    stamp_rate = 0.001 if pd.Timestamp(date) < STAMP_CHANGE else 0.0005
    stamp = 0.0 if stamp_exempt or not is_sell else abs(value) * stamp_rate
    return commission + stamp


def ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def macd_signal(close: pd.Series, fast: int, slow: int, signal: int) -> pd.Series:
    dif = ema(close, fast) - ema(close, slow)
    dea = ema(dif, signal)
    return (dif > dea).astype(float)


def leg_returns(df: pd.DataFrame, signal: pd.Series, cost: float):
    """Return (net return series, executed position series)."""
    px = df["open"]
    pos = signal.shift(1).reindex(px.index).fillna(0.0)
    forward = px.pct_change(fill_method=None).shift(-1)
    net = pos * forward - cost * pos.diff().abs().fillna(0.0)
    return net, pos


def basket_returns(codes, start, end, signal_fn, cost, adjust="qfq"):
    nets, positions = [], []
    for code in codes:
        df = load_bars(code, start, end, adjust=adjust)
        net, pos = leg_returns(df, signal_fn(df), cost)
        nets.append(net.rename(code))
        positions.append(pos.rename(code))
    return pd.concat(nets, axis=1).mean(axis=1), pd.concat(positions, axis=1).mean(axis=1)


def build_rotation(tech_codes, bank_codes, start, end, fast, slow, signal, cost,
                   adjust="qfq"):
    def tech_signal(df):
        return macd_signal(df["close"], fast, slow, signal)

    def bank_signal(df):
        return pd.Series(1.0, index=df.index)

    tech_net, tech_weight = basket_returns(tech_codes, start, end, tech_signal, cost, adjust)
    # An empty bank leg keeps the unused sleeve in cash instead of crashing.
    if bank_codes:
        bank_net, _ = basket_returns(bank_codes, start, end, bank_signal, cost, adjust)
    else:
        bank_net = pd.Series(0.0, index=tech_net.index)
    idx = tech_net.index.intersection(bank_net.index)
    tech_net, tech_weight = tech_net.loc[idx], tech_weight.loc[idx]
    bank_net = bank_net.loc[idx]
    bank_weight = 1.0 - tech_weight
    turnover = (tech_weight.diff().abs() + bank_weight.diff().abs()).fillna(0.0)
    # tech_net is already the 1/N-weighted basket return: off names contribute
    # zero and leave cash inside the sleeve. Multiplying by tech_weight again
    # would apply the on-fraction twice.
    rotation = tech_net + bank_weight * bank_net - cost * turnover
    return pd.DataFrame({
        "tech_net": tech_net,
        "bank_net": bank_net,
        "tech_weight": tech_weight,
        "bank_weight": bank_weight,
        "rotation_net": rotation,
    }).dropna()


def summarize(returns: pd.Series):
    if len(returns) < 30:
        return {"cagr": None, "maxdd": None, "days": int(len(returns))}
    equity = (1 + returns).cumprod()
    years = (returns.index[-1] - returns.index[0]).days / 365.25
    cagr = (equity.iloc[-1] ** (1 / years) - 1) * 100 if years > 0 else None
    maxdd = ((equity / equity.cummax()) - 1).min() * 100
    return {"cagr": round(float(cagr), 2) if cagr is not None else None,
            "maxdd": round(float(maxdd), 2), "years": round(years, 2)}


def load_panel(codes, start, end, adjust="qfq"):
    """Aligned open/close panel; qfq bars with non-positive prices are dropped."""
    opens, closes = {}, {}
    for code in codes:
        df = load_bars(code, start, end, adjust=adjust)
        opens[code] = df["open"]
        closes[code] = df["close"]
    op = pd.concat(opens, axis=1).dropna()
    cl = pd.concat(closes, axis=1).reindex(op.index)
    return op, cl


def simulate_finite_capital(op, cl, tech_codes, bank_codes, fast, slow,
                            signal, capital, lot_size, cost, real_fees=True):
    """Integer-lot, no-leverage simulation with leftover cash kept as cash."""
    codes = list(op.columns)
    tech_signals = {c: macd_signal(cl[c], fast, slow, signal) for c in tech_codes}
    shares = {c: 0 for c in codes}
    cash = float(capital)
    equity_path = []

    for i in range(1, len(op)):
        equity = equity_path[-1] if equity_path else float(capital)
        tech_on = [c for c in tech_codes if tech_signals[c].iloc[i - 1] == 1]
        target = {c: equity / len(tech_codes) if c in tech_on else 0.0
                  for c in tech_codes}
        bank_share = (1 - len(tech_on) / len(tech_codes)) / len(bank_codes) if bank_codes else 0.0
        for c in bank_codes:
            target[c] = equity * bank_share

        for c in codes:
            px = op[c].iloc[i]
            desired = int(target[c] // (px * lot_size)) * lot_size
            delta = desired - shares[c]
            if delta > 0:
                # Trim buys so cash, including fees, never goes negative.
                while delta > 0:
                    fee = (trade_cost(delta * px, op.index[i], False)
                           if real_fees else delta * px * cost)
                    if delta * px + fee <= cash:
                        break
                    delta -= lot_size
                else:
                    fee = 0.0
            if delta:
                if delta < 0:
                    fee = (trade_cost(abs(delta) * px, op.index[i], True)
                           if real_fees else abs(delta) * px * cost)
                cash -= delta * px + fee
                shares[c] += delta
        equity_path.append(cash + sum(shares[c] * cl[c].iloc[i] for c in codes))

    return pd.Series(equity_path, index=op.index[1:]), shares, cash


def summarize_equity(equity: pd.Series, start, end):
    return summarize(equity.loc[start:end].pct_change().dropna())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tech-codes", default=",".join(DEFAULT_TECH))
    p.add_argument("--bank-codes", default=",".join(DEFAULT_BANK))
    p.add_argument("--start", default="20210101")
    p.add_argument("--end", default="20261127")
    p.add_argument("--fast", type=int, default=26)
    p.add_argument("--slow", type=int, default=52)
    p.add_argument("--signal", type=int, default=5)
    p.add_argument("--cost", type=float, default=0.001)
    p.add_argument("--adjust", choices=["qfq", ""], default="qfq",
                   help="qfq includes future corporate actions; use empty string for strict point-in-time")
    p.add_argument("--capital", type=float, default=0.0,
                   help="initial capital for integer-lot simulation; 0 disables it")
    p.add_argument("--lot-size", type=int, default=100)
    p.add_argument("--json-out", default="")
    args = p.parse_args()

    tech = [c.strip() for c in args.tech_codes.split(",") if c.strip()]
    bank = [c.strip() for c in args.bank_codes.split(",") if c.strip()]
    panel = build_rotation(tech, bank, args.start, args.end,
                           args.fast, args.slow, args.signal, args.cost, args.adjust)
    full = summarize(panel["rotation_net"])
    train = summarize(panel["rotation_net"].loc["2021-01-01":"2024-12-31"])
    test = summarize(panel["rotation_net"].loc["2025-01-01":])

    print(f"tech={','.join(tech)}")
    print(f"bank={','.join(bank)}")
    print(f"MACD({args.fast},{args.slow},{args.signal}) cost={args.cost:.4f}/side")
    print(f"full   CAGR={full['cagr']}%  maxDD={full['maxdd']}%")
    print(f"train  CAGR={train['cagr']}%  maxDD={train['maxdd']}%")
    print(f"test   CAGR={test['cagr']}%  maxDD={test['maxdd']}%")
    print(f"avg tech weight={panel['tech_weight'].mean():.3f}")

    if args.capital > 0:
        op, cl = load_panel(tech + bank, args.start, args.end, args.adjust)
        equity, shares, cash = simulate_finite_capital(
            op, cl, tech, bank, args.fast, args.slow, args.signal,
            args.capital, args.lot_size, args.cost)
        cf = summarize_equity(equity, args.start, args.end)
        ctr = summarize_equity(equity, "2021-01-01", "2024-12-31")
        cte = summarize_equity(equity, "2025-01-01", args.end)
        print(f"finite capital={args.capital:.0f} lot={args.lot_size} "
              f"fees=min5+stamp adjust={args.adjust or 'raw'}")
        print(f"finite full  CAGR={cf['cagr']}%  maxDD={cf['maxdd']}%")
        print(f"finite train CAGR={ctr['cagr']}%  maxDD={ctr['maxdd']}%")
        print(f"finite test  CAGR={cte['cagr']}%  maxDD={cte['maxdd']}%")
        print(f"final equity={equity.iloc[-1]:.2f} cash={cash:.2f}")

    if args.json_out:
        out = {"full": full, "train": train, "test": test,
               "avg_tech_weight": float(panel["tech_weight"].mean())}
        if args.capital > 0:
            out["finite_capital"] = {"full": cf, "train": ctr, "test": cte}
        Path(args.json_out).write_text(
            json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"saved {args.json_out}")


if __name__ == "__main__":
    main()
