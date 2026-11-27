from scripts import rotation_lowfreq_backtest as rlb


def test_should_trade_ignores_small_drift():
    # 50k equity, 5% threshold: a 100-share drift worth 200 yuan is ignored.
    assert rlb.should_trade(target_value=5_200, current_value=5_000,
                            equity=50_000, threshold=0.05) is False
    assert rlb.should_trade(target_value=8_000, current_value=5_000,
                            equity=50_000, threshold=0.05) is True
