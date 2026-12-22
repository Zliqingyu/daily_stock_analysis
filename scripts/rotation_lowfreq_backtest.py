#!/usr/bin/env python3
"""Low-frequency spot rotation backtest with real A-share fees.

Monthly/weekly rebalance, min deviation, max position cap, 100-share lots.
Trades execute at raw (unadjusted) opens with real cash and lot sizing, while
the equity curve is marked with the qfq total-return series so dividends and
splits are included: held share counts are rescaled daily by the ratio of the
qfq/raw adjustment factors. Signals use qfq closes to avoid fake ex-rights
gaps. Optional adverse slippage shifts buy/sell fills by --slippage-bps.
When the bear-gate series is unavailable, rebalances are frozen (tri-state
pd.NA), not assumed bullish. Research only: no orders, no daily-flow link.
"""
import argparse
import json
import sys
from pathlib import Path

import akshare as ak
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.tech_bank_rotation import (  # noqa: E402
    _retry, ema, load_bars, trade_cost,
)

DEFAULT_TECH = ["002371", "600460", "002049", "603986", "300661",
                "603501", "600584", "002156"]
DEFAULT_BANK = ["601166", "600036", "000001", "601288", "600028", "601857",
                "601398", "601939", "601988", "601328", "600016", "601088",
                "600900", "601998"]
DEFAULT_THRESHOLD = 0.03
WARMUP_DAYS = 180
VOL_WINDOW = 20
ANNUALIZATION = 252
BOND_CODE = "511260"

# Unavailable gate data must never be read as "not a bear market".  A missing
# value means the rebalance decision is unknown: freeze it until data returns.
GATE_POLICY = "freeze"


def gate_is_unknown(value):
    """True for pd.NA/NaN gate values; ordinary bool values behave as before."""
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def should_trade(target_value, current_value, equity, threshold):
    # Opening a target from cash and clearing a target to cash are always
    # allowed; the band only filters rebalancing between non-zero weights.
    if current_value <= 0 and target_value > 0:
        return True
    if target_value <= 0 and current_value > 0:
        return True
    return abs(target_value - current_value) > threshold * equity


def vol_scale(realized_vol, target_vol):
    """Tech-sleeve scale min(1, target/realized); 1.0 when vol is unknown."""
    if realized_vol is None or not realized_vol > 0:
        return 1.0
    return float(min(1.0, target_vol / realized_vol))


def compute_signal_inputs(cl_qfq, tech, bank):
    """MACD and momentum inputs must come from qfq closes: raw prices fake
    trend breaks at ex-rights gaps."""
    dif = {c: ema(cl_qfq[c], 26) - ema(cl_qfq[c], 52) for c in tech}
    dea = {c: ema(dif[c], 5) for c in tech}
    hist = {c: dif[c] - dea[c] for c in tech}
    mom = {c: cl_qfq[c] / cl_qfq[c].shift(20) - 1 for c in bank}
    return dif, dea, hist, mom


def build_panel(codes, start, end):
    """Aligned raw open/close plus qfq close panels, indexed on raw trade days.

    Loads WARMUP_DAYS of extra history before `start` so the first rebalance
    of the backtest window uses warmed-up signals.
    """
    warm = (pd.Timestamp(start) - pd.Timedelta(days=WARMUP_DAYS)).strftime("%Y%m%d")
    opens, closes, qfq = {}, {}, {}
    for code in codes:
        raw = load_bars(code, warm, end, adjust="")
        opens[code] = raw["open"]
        closes[code] = raw["close"]
        qfq[code] = load_bars(code, warm, end, adjust="qfq")["close"]
    op = pd.concat(opens, axis=1).dropna(how="all").ffill()
    cl = pd.concat(closes, axis=1).reindex(op.index).ffill()
    cl_qfq = pd.concat(qfq, axis=1).reindex(op.index).ffill()
    return op, cl, cl_qfq


def _fetch_csi300():
    """CSI300 daily bars from Eastmoney, falling back to Sina."""
    try:
        df = ak.stock_zh_index_daily_em(symbol="sh000300")
        if df is None or df.empty:
            raise ValueError("empty eastmoney response")
        return df
    except Exception as exc:
        print(f"WARN CSI300 eastmoney failed ({exc}); trying sina",
              file=sys.stderr)
        df = ak.stock_zh_index_daily(symbol="sh000300")
        if df is None or df.empty:
            raise RuntimeError("sina returned no CSI300 rows")
        return df


def load_market_bear(index, end):
    """CSI300 bear flag: close below both MA200 and MA120, point-in-time.

    Returns a nullable boolean series.  Dates before the rolling windows are
    warm, or when the upstream fetch fails, are pd.NA ("unknown") rather than
    False: under GATE_POLICY="freeze" consumers skip those rebalances instead
    of silently assuming a bull market.
    """
    try:
        df = _retry(_fetch_csi300, attempts=3)
        df["date"] = pd.to_datetime(df["date"])
        close = df.set_index("date")["close"].astype(float).sort_index()
        ma200 = close.rolling(200).mean()
        ma120 = close.rolling(120).mean()
        bear = ((close < ma200) & (close < ma120)).where(
            ma200.notna() & ma120.notna())
        # Short history is an unknown regime, never a bullish all-False one.
        # No forward fill: any date absent from the index feed is unknown.
        series = bear.reindex(index).astype("float").astype("boolean")
        unknown = int(series.isna().sum())
        if unknown:
            print(f"WARN market gate unknown on {unknown}/{len(series)} dates; "
                  f"{GATE_POLICY}: rebalances frozen", file=sys.stderr)
        return series
    except Exception as exc:
        print(f"WARN market gate unavailable ({exc}); {GATE_POLICY}: "
              "rebalances frozen", file=sys.stderr)
        return pd.Series(pd.NA, index=index, dtype="boolean")


def simulate(op, cl, cl_qfq, tech, bank, capital, lot, threshold, max_pos,
             freq, start=None, target_vol=None, residual_to_bond=True,
             market_bear=None, slippage_bps=0.0):
    """Integer-lot, real-fee simulation.

    Executes at raw opens (real cash, 100-share lots) and marks equity with
    raw closes while rescaling overnight shares daily by the qfq/raw factor
    ratio (factor_t = qfq_close_t / raw_close_t), so the curve carries
    dividends and splits without distorting execution prices. Missing closes
    (suspensions) are forward-filled: a held position is never marked at zero.
    Negative slippage is clamped to zero for deterministic research runs.
    """
    if not tech:
        raise ValueError("tech list must not be empty")
    cl = cl.ffill()
    cl_qfq = cl_qfq.ffill()
    slippage = max(0.0, float(slippage_bps or 0.0)) / 1e4
    factor = (cl_qfq / cl).ffill().fillna(1.0)
    dif, dea, hist, mom = compute_signal_inputs(cl_qfq, tech, bank)
    realized_vol = None
    if tech:
        basket = pd.concat([cl_qfq[c] for c in tech], axis=1).mean(axis=1)
        realized_vol = basket.pct_change().rolling(VOL_WINDOW).std() \
            * ANNUALIZATION ** 0.5
    shares = {c: 0 for c in op.columns}
    cash = float(capital)
    equity = float(capital)
    curve, trades = [], 0
    period_key = None
    begin = 1
    if start is not None:
        begin = max(1, op.index.searchsorted(pd.Timestamp(start)))

    for i in range(begin, len(op)):
        date = op.index[i]
        # Corporate-action adjustment applies to shares held overnight; shares
        # bought at today's open already trade at post-action prices.
        for c in op.columns:
            if shares[c]:
                shares[c] *= factor[c].iloc[i] / factor[c].iloc[i - 1]
        if freq == "D":
            key = date
        elif freq == "M":
            key = (date.year, date.month)
        else:
            key = (date.isocalendar().year, date.isocalendar().week)
        do_rebalance = key != period_key
        period_key = key

        # An unknown gate (fetch failure or insufficient index history) freezes
        # this rebalance: period_key is consumed, holdings stay untouched and
        # no tech entry or forced bank switch is emitted for this date.
        gate_unknown = False
        if do_rebalance and market_bear is not None:
            try:
                gate_unknown = gate_is_unknown(market_bear.iloc[i - 1])
            except (IndexError, KeyError):
                gate_unknown = True

        if do_rebalance and not gate_unknown:
            j = i - 1
            on = [c for c in tech if dif[c].iloc[j] > dea[c].iloc[j]]
            on = sorted(on, key=lambda c: hist[c].iloc[j], reverse=True)[:max_pos]
            tech_w = sum(dif[c].iloc[j] > dea[c].iloc[j] for c in tech) / len(tech)
            scale = 1.0
            if market_bear is not None and market_bear.iloc[j]:
                on, tech_w = [], 0.0
            elif target_vol is not None and realized_vol is not None:
                scale = vol_scale(realized_vol.iloc[j], target_vol)
            bond_w = tech_w * (1 - scale) if residual_to_bond else 0.0
            if residual_to_bond and bond_w > 0 and BOND_CODE not in op.columns:
                bond_w = 0.0  # caller did not provide the bond leg; keep as cash
            bank_slots = max(0, min(len(bank), max_pos - len(on) - (1 if bond_w > 0 else 0)))
            bank_pick = sorted(bank, key=lambda c: mom[c].iloc[j],
                               reverse=True)[:bank_slots]
            target = {c: 0.0 for c in op.columns}
            for c in on:
                target[c] = equity * tech_w * scale / len(on)
            for c in bank_pick:
                target[c] = equity * (1 - tech_w) / len(bank_pick)
            if bond_w > 0:
                target[BOND_CODE] = equity * bond_w

            wants = {}
            for c in op.columns:
                # Targets are share counts at the unshifted open; slippage is a
                # fill-price effect only, so it must not shrink trim targets.
                px = op[c].iloc[i]
                wants[c] = int(target[c] // (px * lot)) * lot if px > 0 else 0
            # Sells first so buys never overdraw the cash account.
            for c in op.columns:
                px = op[c].iloc[i]
                sell_px = px * (1 - slippage)
                if wants[c] < shares[c] and should_trade(
                        target[c], shares[c] * px, equity, threshold):
                    delta = wants[c] - shares[c]
                    fee = trade_cost(abs(delta) * sell_px, date, True,
                                     stamp_exempt=(c == BOND_CODE))
                    cash -= delta * sell_px + fee
                    shares[c] = wants[c]
                    trades += 1
            for c in op.columns:
                px = op[c].iloc[i]
                buy_px = px * (1 + slippage)
                delta = wants[c] - shares[c]
                if delta <= 0 or not should_trade(
                        target[c], shares[c] * px, equity, threshold):
                    continue
                # Cap buys by available cash so the account stays solvent.
                while delta > 0 and delta * buy_px + trade_cost(
                        delta * buy_px, date, False,
                        stamp_exempt=(c == BOND_CODE)) > cash:
                    delta -= lot
                if delta <= 0:
                    continue
                fee = trade_cost(delta * buy_px, date, False,
                                 stamp_exempt=(c == BOND_CODE))
                cash -= delta * buy_px + fee
                shares[c] += delta
                trades += 1
        equity = cash + sum(shares[c] * cl[c].iloc[i] for c in op.columns
                            if shares[c] and pd.notna(cl[c].iloc[i]))
        curve.append(equity)

    return pd.Series(curve, index=op.index[begin:]), trades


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
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.add_argument("--max-pos", type=int, default=12)
    p.add_argument("--freq", choices=["M", "W"], default="M")
    p.add_argument("--no-vol-target", dest="vol_target", action="store_false",
                   default=True, help="disable the volatility-target overlay")
    p.add_argument("--target-vol", type=float, default=0.22,
                   help="annualized target volatility")
    p.add_argument("--cash-residual", dest="residual_to_bond", action="store_false",
                   default=True, help="leave the VT-scaled residual in cash "
                                      "instead of routing it to 511260")
    p.add_argument("--no-market-gate", dest="market_gate", action="store_false",
                   default=True, help="disable the CSI300 MA200/MA120 bear gate")
    def _slippage(value):
        parsed = float(value)
        if not 0 <= parsed < 10000:
            raise argparse.ArgumentTypeError("slippage must be in [0, 10000)")
        return parsed

    p.add_argument("--slippage-bps", type=_slippage, default=0.0,
                   help="basis points of adverse execution vs the raw open: "
                        "buys fill at open*(1+bps/1e4), sells at open*(1-bps/1e4)")
    p.add_argument("--start", default="20210101")
    p.add_argument("--end", default="20261127")
    p.add_argument("--json-out", default="")
    args = p.parse_args()

    tech = [c.strip() for c in args.tech.split(",") if c.strip()]
    bank = [c.strip() for c in args.bank.split(",") if c.strip()]
    panel_codes = list(dict.fromkeys(tech + bank + ([BOND_CODE] if args.residual_to_bond else [])))
    op, cl, cl_qfq = build_panel(panel_codes, args.start, args.end)
    bear = load_market_bear(op.index, args.end) if args.market_gate else None
    eq, trades = simulate(op, cl, cl_qfq, tech, bank, args.capital, args.lot,
                          args.threshold, args.max_pos, args.freq,
                          start=args.start,
                          target_vol=args.target_vol if args.vol_target else None,
                          residual_to_bond=args.residual_to_bond,
                          market_bear=bear, slippage_bps=args.slippage_bps)
    summary = summarize(eq, args.capital)
    summary["trades"] = trades
    summary["vol_target"] = args.target_vol if args.vol_target else None
    summary["residual_to_bond"] = args.residual_to_bond
    summary["market_gate"] = args.market_gate
    summary["gate_policy"] = GATE_POLICY if args.market_gate else "disabled"
    summary["slippage_bps"] = args.slippage_bps
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
