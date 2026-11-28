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
