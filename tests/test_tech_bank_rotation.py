import numpy as np
import pandas as pd

from scripts import tech_bank_rotation as tbr


def _frame(n=120, trend=0.01):
    idx = pd.date_range("2021-01-01", periods=n, freq="B")
    close = 10 * (1 + np.arange(n) * trend)
    return pd.DataFrame({"open": close, "close": close, "high": close,
                         "low": close, "volume": np.ones(n)}, index=idx)


def test_load_bars_drops_nonpositive_qfq_prices(monkeypatch):
    raw = pd.DataFrame({
        "日期": ["2021-01-04", "2021-01-05"],
        "开盘": [10.0, -1.0], "收盘": [10.0, -1.0],
        "最高": [11.0, 0.0], "最低": [9.0, -2.0], "成交量": [100, 100],
    })
    # CI akshare builds may not expose this endpoint at all; the stub supplies it.
    monkeypatch.setattr(tbr.ak, "stock_zh_a_hist",
                        lambda **kwargs: raw.copy(), raising=False)
    out = tbr.load_bars("000001", "20210101", "20210105")
    assert len(out) == 1
    assert out.index[0] == pd.Timestamp("2021-01-04")


def test_trade_cost_min_commission_and_stamp_duty():
    date = pd.Timestamp("2025-01-02")
    # 177 yuan notional: 0.1% would be 0.18, but real commission is 5.
    assert tbr.trade_cost(177, date, is_sell=False) == 5.0
    sell = tbr.trade_cost(177, date, is_sell=True)
    assert np.isclose(sell, 5.0 + 177 * 0.0005)
    old = tbr.trade_cost(10_000, pd.Timestamp("2022-01-02"), is_sell=True)
    assert np.isclose(old, 10.0 + 10.0)


def test_load_bars_routes_stock_codes_to_stock_api(monkeypatch):
    called = {}
    raw = pd.DataFrame({
        "日期": ["2021-01-04"], "开盘": [10.0], "收盘": [10.0],
        "最高": [10.0], "最低": [10.0], "成交量": [100],
    })
    monkeypatch.setattr(tbr.ak, "stock_zh_a_hist",
                        lambda **kwargs: (called.setdefault("stock", kwargs["symbol"]), raw.copy())[1],
                        raising=False)
    monkeypatch.setattr(tbr.ak, "fund_etf_hist_em",
                        lambda **kwargs: (called.setdefault("fund", kwargs["symbol"]), raw.copy())[1])
    tbr.load_bars("600036", "20210101", "20210105")
    tbr.load_bars("161116", "20210101", "20210105")
    assert called["stock"] == "600036"
    assert called["fund"] == "161116"


def test_macd_signal_rising_and_flat():
    rising = _frame()
    sig = tbr.macd_signal(rising["close"], 26, 52, 5)
    assert sig.iloc[-1] == 1.0
    flat = _frame(trend=0.0)
    assert tbr.macd_signal(flat["close"], 26, 52, 5).iloc[-1] == 0.0


def test_leg_returns_shift_signal_by_one_day():
    df = _frame()
    signal = pd.Series(0.0, index=df.index)
    signal.iloc[10:] = 1.0
    net, pos = tbr.leg_returns(df, signal, cost=0.0)
    assert pos.iloc[10] == 0.0
    assert pos.iloc[11] == 1.0
    assert np.isclose(net.iloc[11], df["open"].iloc[12] / df["open"].iloc[11] - 1)


def test_simulate_finite_capital_uses_integer_lots_and_no_leverage():
    idx = pd.date_range("2021-01-01", periods=80, freq="B")
    prices = {c: np.linspace(10 + i, 20 + i, len(idx))
              for i, c in enumerate(["600001", "600002", "000001", "000002"])}
    op = pd.DataFrame(prices, index=idx)
    cl = op * 1.01
    equity, shares, cash = tbr.simulate_finite_capital(
        op, cl, ["600001", "600002"], ["000001", "000002"],
        26, 52, 5, capital=10_000, lot_size=100, cost=0.001)
    assert all(v % 100 == 0 for v in shares.values())
    assert cash >= -1e-6
    assert len(equity) == len(idx) - 1
    assert equity.iloc[-1] > 0


def test_simulate_finite_capital_caps_buys_by_cash_including_fees(monkeypatch):
    codes = [f"60000{i}" for i in range(6)]
    idx = pd.date_range("2025-01-01", periods=5, freq="B")
    # Every target wants 200 shares at 10 (2000 each); six 5-yuan minimum
    # commissions overspend the 12000 budget unless the last buy is trimmed.
    op = pd.DataFrame(10.0, index=idx, columns=codes)
    cl = op * 1.02
    monkeypatch.setattr(
        tbr, "macd_signal",
        lambda close, fast, slow, signal: pd.Series(1.0, index=close.index),
    )

    equity, shares, cash = tbr.simulate_finite_capital(
        op, cl, codes, [], 26, 52, 5,
        capital=12_000, lot_size=100, cost=0.001)

    assert cash >= 0
    assert all(s % 100 == 0 for s in shares.values())
    assert [shares[c] for c in codes] == [200] * 5 + [100]
    assert abs(cash - 970.0) < 1e-9
    assert equity.iloc[-1] > 0


def test_simulate_finite_capital_charges_trade_fees_once(monkeypatch):
    idx = pd.date_range("2021-01-01", periods=3, freq="B")
    op = pd.DataFrame({"600001": [10.0, 10.0, 10.0]}, index=idx)
    monkeypatch.setattr(
        tbr, "macd_signal",
        lambda close, fast, slow, signal: pd.Series(1.0, index=close.index),
    )
    calls = []

    def fake_cost(value, day, is_sell):
        calls.append((float(value), bool(is_sell)))
        return 7.0

    monkeypatch.setattr(tbr, "trade_cost", fake_cost)
    capital = 10_000.0
    _, shares, cash = tbr.simulate_finite_capital(
        op, op * 1.02, ["600001"], [], 26, 52, 5,
        capital=capital, lot_size=100, cost=0.001)

    assert calls
    assert shares["600001"] == 900
    # One executed buy of 9000 notional pays the 7-yuan fee exactly once.
    assert abs(cash - (capital - 9_000 - 7.0)) < 1e-6


def test_simulate_finite_capital_without_bank_leg_keeps_cash():
    idx = pd.date_range("2021-01-01", periods=80, freq="B")
    prices = {c: np.linspace(10 + i, 20 + i, len(idx))
              for i, c in enumerate(["600001", "600002"])}
    op = pd.DataFrame(prices, index=idx)

    equity, shares, cash = tbr.simulate_finite_capital(
        op, op * 1.01, ["600001", "600002"], [],
        26, 52, 5, capital=10_000, lot_size=100, cost=0.001)

    assert set(shares) == {"600001", "600002"}
    assert cash >= -1e-6
    assert equity.iloc[-1] > 0


def test_build_rotation_without_bank_leg_leaves_uninvested_weight(monkeypatch):
    frames = {c: _frame(trend=0.01) for c in ["600001", "600002"]}
    monkeypatch.setattr(tbr, "load_bars",
                        lambda code, start, end, **kwargs: frames[code].copy())

    panel = tbr.build_rotation(["600001", "600002"], [],
                               "20210101", "20210131", 26, 52, 5, 0.001)

    assert (panel["tech_weight"] + panel["bank_weight"] == 1.0).all()
    assert (panel["bank_net"] == 0.0).all()


def test_build_rotation_weights_and_no_lookahead(monkeypatch):
    frames = {c: _frame(trend=0.01 if c.startswith("6") else 0.0)
              for c in ["600001", "600002", "000001", "000002"]}
    monkeypatch.setattr(tbr, "load_bars",
                        lambda code, start, end, **kwargs: frames[code].copy())
    panel = tbr.build_rotation(["600001", "600002"], ["000001", "000002"],
                               "20210101", "20210131", 26, 52, 5, 0.001)
    assert (panel["tech_weight"] + panel["bank_weight"] == 1.0).all()
    assert panel["tech_weight"].between(0, 1).all()
    expected = (panel["tech_net"]
                + panel["bank_weight"] * panel["bank_net"]
                - 0.001 * (panel["tech_weight"].diff().abs()
                           + panel["bank_weight"].diff().abs()).fillna(0.0))
    assert np.allclose(panel["rotation_net"], expected.dropna())
