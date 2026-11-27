import datetime

from scripts.watchlist_backtest import cagr, trend_gate


def test_cagr_roundtrip():
    assert abs(cagr(2.0, 1.0) - 100.0) < 1e-6
    assert abs(cagr(4.0, 2.0) - 100.0) < 1e-6


def test_trend_gate_rejects_chop():
    # Flat prices => MA10 and MA30 equal, ATR zero => treat as chop.
    closes = [10.0] * 40
    assert trend_gate(closes, [10.0] * 40, [10.0] * 40) is False
