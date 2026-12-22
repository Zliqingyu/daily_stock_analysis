import sys

import numpy as np
import pandas as pd

from scripts import rotation_lowfreq_backtest as rlb


def test_should_trade_ignores_small_drift():
    # 50k equity, 5% threshold: a 100-share drift worth 200 yuan is ignored.
    assert rlb.should_trade(target_value=5_200, current_value=5_000,
                            equity=50_000, threshold=0.05) is False
    assert rlb.should_trade(target_value=8_000, current_value=5_000,
                            equity=50_000, threshold=0.05) is True


def _panel(n=60, step=0.1, split_day=None):
    """Rising qfq close; raw equals qfq except a 2-for-1 split at split_day.

    Returns (open, raw_close, qfq_close) with open slightly below close so a
    same-day buy marks a positive return.
    """
    idx = pd.date_range("2021-01-01", periods=n, freq="B")
    qfq = pd.DataFrame({"A": 10.0 + step * np.arange(n)}, index=idx)
    raw = qfq.copy()
    if split_day is not None:
        raw.iloc[split_day:] = raw.iloc[split_day:] / 2.0
    return raw * 0.99, raw, qfq


def test_split_does_not_crash_marked_equity():
    # A 2-for-1 split halves raw prices; the adjusted share count must double
    # so the equity curve keeps following the qfq total-return series.
    op, raw, qfq = _panel(n=60, split_day=40)
    eq, trades = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                              0.05, 1, "W")
    assert trades >= 1
    rets = eq.pct_change().dropna()
    assert rets.min() > -0.05


def test_signal_uses_qfq_not_raw_gap():
    # Raw prices show a fake -50% trend break at the split; the qfq uptrend
    # is intact, so the position must not be dumped after the gap.
    op, raw, qfq = _panel(n=60, split_day=30)
    eq, trades = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                              0.05, 1, "W")
    assert trades == 1


def test_first_window_day_rebalances_with_warm_signals():
    # Signals are warmed up before the window, so the first window day must
    # already rebalance instead of skipping the first month.
    op, raw, qfq = _panel(n=60)
    start = op.index[40]
    eq, trades = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                              0.05, 1, "M", start=start)
    assert eq.index[0] == start
    assert trades >= 1
    assert eq.iloc[0] > 100_000


def test_daily_frequency_is_not_weekly():
    op, raw, qfq = _panel(n=60)
    _, daily = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                            0.0, 1, "D")
    _, weekly = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                             0.0, 1, "W")
    assert daily >= weekly


def test_vol_scale_bounds():
    assert rlb.vol_scale(0.10, 0.22) == 1.0
    assert rlb.vol_scale(0.88, 0.22) == 0.25
    assert rlb.vol_scale(0.0, 0.22) == 1.0
    assert rlb.vol_scale(None, 0.22) == 1.0
    assert 0.0 <= rlb.vol_scale(5.0, 0.22) <= 1.0


def test_vol_target_caps_tech_exposure():
    # With an unreachable vol target the tech sleeve scales to ~0: no buys.
    # The window starts after 40 warm days so realized vol is known.
    op, raw, qfq = _panel(n=60)
    start = op.index[40]
    eq_base, trades_base = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                                        0.05, 1, "W", start=start)
    eq_vt, trades_vt = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                                    0.05, 1, "W", start=start, target_vol=1e-6)
    assert trades_base >= 1
    assert trades_vt == 0


def test_vt_residual_routes_to_bond_when_available():
    op, raw, qfq = _panel(n=60)
    op["C"] = op["A"] / 10
    raw["C"] = raw["A"] / 10
    qfq["C"] = qfq["A"] / 10
    _, _ = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                           0.05, 3, "W", start=op.index[40],
                           target_vol=1e-6, residual_to_bond=True)
    # Bond leg only works with the real 511260 code present.
    op2, raw2, qfq2 = op.copy(), raw.copy(), qfq.copy()
    op2[rlb.BOND_CODE] = op["A"] / 10
    raw2[rlb.BOND_CODE] = raw["A"] / 10
    qfq2[rlb.BOND_CODE] = qfq["A"] / 10
    _, trades = rlb.simulate(op2, raw2, qfq2, ["A"], [], 100_000, 100,
                             0.05, 3, "W", start=op2.index[40],
                             target_vol=1e-6, residual_to_bond=True)
    assert trades >= 1


def test_missing_close_forward_filled_not_zero():
    op, raw, qfq = _panel(n=60)
    cl = raw.copy()
    cl.iloc[45] = np.nan  # suspension day
    eq, trades = rlb.simulate(op, cl, qfq, ["A"], [], 100_000, 100,
                              0.05, 1, "W")
    assert trades >= 1
    assert eq.notna().all()
    assert (eq > 0).all()
    # the suspended day is marked at the last known close, not at zero
    assert eq.iloc[45] > 0.9 * eq.iloc[44]


def test_qfq_restatement_is_scale_invariant(monkeypatch):
    """A uniform qfq restatement must not change any rotation decision.

    MACD sign is exactly invariant; momentum/vol use pct-change ratios that
    differ only by float rounding, so compare them with a numeric tolerance.
    Signal computation is deliberately left untouched.
    """
    op, raw, qfq = _panel(n=60)
    qfq2 = qfq * 1.37
    dif1, dea1, _, mom1 = rlb.compute_signal_inputs(qfq, ["A"], ["A"])
    dif2, dea2, _, mom2 = rlb.compute_signal_inputs(qfq2, ["A"], ["A"])
    assert (dif1["A"] > dea1["A"]).equals(dif2["A"] > dea2["A"])
    pd.testing.assert_series_equal(mom2["A"], mom1["A"], check_exact=False, atol=1e-10)
    vol1 = qfq["A"].pct_change().rolling(rlb.VOL_WINDOW).std()
    vol2 = qfq2["A"].pct_change().rolling(rlb.VOL_WINDOW).std()
    pd.testing.assert_series_equal(vol2, vol1, check_exact=False, atol=1e-10)

    # Scale the whole price/capital panel (the qfq restatement case) and use
    # proportional fees so lot rounding and the 5-yuan minimum do not muddy
    # the comparison.  Buy/sell decisions and returns must be identical.
    monkeypatch.setattr(rlb, "trade_cost",
                        lambda value, day, is_sell, stamp_exempt=False: abs(value) * 0.001)
    eq1, trades1 = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                                0.05, 1, "W")
    eq2, trades2 = rlb.simulate(op * 1.37, raw * 1.37, qfq2, ["A"], [],
                                137_000, 100, 0.05, 1, "W")
    assert trades1 == trades2 > 0
    np.testing.assert_allclose(eq2.to_numpy() / eq1.to_numpy(), 1.37, rtol=1e-9)


def test_slippage_bps_shifts_buy_and_sell_fills(monkeypatch):
    monkeypatch.setattr(rlb, "trade_cost",
                        lambda value, day, is_sell, stamp_exempt=False: 0.0)
    idx = pd.date_range("2021-01-01", periods=3, freq="B")
    op = pd.DataFrame({"A": [10.0] * 3}, index=idx)
    cl = op.copy()
    qfq = op.copy()
    dif = pd.Series([1.0, 0.0, 0.0], index=idx)
    dea = pd.Series([0.0, 1.0, 1.0], index=idx)
    monkeypatch.setattr(
        rlb, "compute_signal_inputs",
        lambda closes, tech, bank: ({"A": dif}, {"A": dea}, {"A": dif - dea}, {}))

    base, base_trades = rlb.simulate(
        op, cl, qfq, ["A"], [], 10_000, 100, 0.0, 1, "D")
    slipped, slip_trades = rlb.simulate(
        op, cl, qfq, ["A"], [], 10_000, 100, 0.0, 1, "D", slippage_bps=100)

    assert base_trades == 2 and slip_trades == 2
    # Day 0 buys at 10.00 vs 10.10; day 1 sells at 10.00 vs 9.90.
    assert base.iloc[0] == 10_000.0
    assert slipped.iloc[0] == 9_910.0
    assert base.iloc[1] == 10_000.0
    assert slipped.iloc[1] == 9_820.0


def test_gate_failure_freezes_rebalances(monkeypatch, capsys):
    def boom(**kwargs):
        raise RuntimeError("akshare down")

    # CI akshare builds may not expose these endpoints at all; stubs supply them.
    monkeypatch.setattr(rlb.ak, "stock_zh_index_daily_em", boom, raising=False)
    monkeypatch.setattr(rlb.ak, "stock_zh_index_daily", boom, raising=False)
    op, raw, qfq = _panel(n=60)
    gate = rlb.load_market_bear(op.index, "20260301")
    assert str(gate.dtype) == "boolean"
    assert gate.isna().all()
    assert "freeze" in capsys.readouterr().err

    eq, trades = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                              0.05, 1, "W", market_bear=gate)
    assert trades == 0  # no buys, no forced switch, no sells on frozen dates
    assert (eq.to_numpy() == 100_000.0).all()


def test_gate_falls_back_to_sina(monkeypatch):
    def em_boom(**kwargs):
        raise RuntimeError("eastmoney down")

    idx = pd.date_range("2018-01-01", periods=900, freq="B")
    sina_df = pd.DataFrame({
        "date": idx,
        "close": np.linspace(5000.0, 3000.0, len(idx)),
    })
    monkeypatch.setattr(rlb.ak, "stock_zh_index_daily_em", em_boom, raising=False)
    monkeypatch.setattr(
        rlb.ak, "stock_zh_index_daily", lambda **kwargs: sina_df, raising=False)

    op, _, _ = _panel(n=60)
    gate = rlb.load_market_bear(op.index, "20260301")
    assert str(gate.dtype) == "boolean"
    assert gate.notna().any()
    assert bool(gate.dropna().all())  # steadily declining index -> bear


def test_normal_gate_series_keeps_legacy_behaviour():
    op, raw, qfq = _panel(n=60)
    args = (op, raw, qfq, ["A"], [], 100_000, 100, 0.05, 1, "W")
    eq_none, trades_none = rlb.simulate(*args)
    eq_false, trades_false = rlb.simulate(
        *args, market_bear=pd.Series(False, index=op.index))
    eq_true, trades_true = rlb.simulate(
        *args, market_bear=pd.Series(True, index=op.index))
    assert trades_none == trades_false > 0
    pd.testing.assert_series_equal(eq_none, eq_false)
    assert trades_true == 0


def test_short_index_history_freezes_gate(monkeypatch, capsys):
    idx = pd.date_range("2021-01-01", periods=60, freq="B")
    short = pd.DataFrame({"date": idx, "close": [3000.0] * len(idx)})
    monkeypatch.setattr(rlb.ak, "stock_zh_index_daily_em",
                        lambda **kwargs: short, raising=False)
    gate = rlb.load_market_bear(idx, "20210331")
    assert gate.isna().all()
    assert "unknown" in capsys.readouterr().err


def test_stale_gate_tail_is_unknown(monkeypatch):
    idx = pd.date_range("2026-10-01", periods=40, freq="B")
    source = pd.DataFrame({"date": idx[:-10], "close": [3000.0] * (len(idx) - 10)})
    monkeypatch.setattr(rlb.ak, "stock_zh_index_daily_em",
                        lambda **kwargs: source, raising=False)
    gate = rlb.load_market_bear(idx, "20261130")
    assert gate.iloc[-10:].isna().all()


def test_negative_slippage_is_clamped():
    op, raw, qfq = _panel(n=60)
    _, baseline = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                               0.05, 1, "W", slippage_bps=0)
    _, negative = rlb.simulate(op, raw, qfq, ["A"], [], 100_000, 100,
                               0.05, 1, "W", slippage_bps=-100)
    assert baseline == negative


def test_default_threshold_tightens_rebalance_band():
    # The 8-tech/14-bank revalidation kept the other defaults and moved the
    # minimum deviation band from 5% to 3%.
    assert rlb.DEFAULT_THRESHOLD == 0.03
    assert rlb.should_trade(51_600, 50_000, 50_000, rlb.DEFAULT_THRESHOLD) is True
    assert rlb.should_trade(51_600, 50_000, 50_000, 0.05) is False


def test_cli_uses_revalidated_default_threshold(monkeypatch):
    """The CLI default, not a stale 5% literal, reaches simulate()."""
    seen = {}
    idx = pd.date_range("2021-01-01", periods=2, freq="YE")
    frame = pd.DataFrame({"A": [1.0, 1.0]}, index=idx)

    def fake_build_panel(codes, start, end):
        return frame, frame, frame

    def fake_simulate(op, cl, cl_qfq, tech, bank, capital, lot, threshold,
                      max_pos, freq, **kwargs):
        seen["threshold"] = threshold
        return pd.Series([50_000.0, 55_000.0], index=idx), 1

    monkeypatch.setattr(rlb, "build_panel", fake_build_panel)
    monkeypatch.setattr(rlb, "load_market_bear", lambda index, end: None)
    monkeypatch.setattr(rlb, "simulate", fake_simulate)
    monkeypatch.setattr(sys, "argv", ["rotation_lowfreq_backtest.py"])
    rlb.main()
    assert seen["threshold"] == rlb.DEFAULT_THRESHOLD == 0.03
