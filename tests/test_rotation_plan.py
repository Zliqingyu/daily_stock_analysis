import numpy as np
import pandas as pd

from scripts import rotation_plan as rp


def test_build_plan_weights_and_integer_shares(monkeypatch):
    idx = pd.date_range("2021-01-01", periods=80, freq="B")
    prices = {c: np.linspace(10 + i, 20 + i, len(idx))
              for i, c in enumerate(["600001", "600002", "000001", "000002"])}
    op = pd.DataFrame(prices, index=idx)
    cl = op * 1.01
    monkeypatch.setattr(rp, "load_panel", lambda codes, start, end: (op, cl))

    plan = rp.build_plan(["600001", "600002"], ["000001", "000002"],
                         "20210101", "20210401", 26, 52, 5,
                         capital=10_000, lot_size=100)

    assert 0.0 <= plan["tech_weight"] <= 1.0
    assert abs(plan["tech_weight"] + plan["bank_weight"] - 1.0) < 1e-9
    assert all(v % 100 == 0 for v in plan["target_shares"].values())
    assert plan["estimated_cash"] >= 0
    assert plan["as_of"] == str(idx[-1].date())
