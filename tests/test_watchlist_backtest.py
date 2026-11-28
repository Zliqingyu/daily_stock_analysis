import datetime
import subprocess
import sys
from pathlib import Path

from scripts.watchlist_backtest import cagr, trend_gate


def test_cagr_roundtrip():
    assert abs(cagr(2.0, 1.0) - 100.0) < 1e-6
    assert abs(cagr(4.0, 2.0) - 100.0) < 1e-6


def test_trend_gate_rejects_chop():
    # Flat prices => MA10 and MA30 equal, ATR zero => treat as chop.
    closes = [10.0] * 40
    assert trend_gate(closes, [10.0] * 40, [10.0] * 40) is False


def test_watchlist_backtest_passes_critical_flake8_checks():
    script = Path(__file__).resolve().parents[1] / "scripts" / "watchlist_backtest.py"
    result = subprocess.run(
        [sys.executable, "-m", "flake8", "--count", "--select=E9,F63,F7,F82", str(script)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
