from scripts import rotation_orders as ro
from scripts import send_digest_email as sd


def test_append_rotation_orders(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "rotation_orders.md").write_text("## rotation\n- tech 20%", encoding="utf-8")
    monkeypatch.setattr(sd, "HOME", tmp_path)
    out = sd.append_rotation_orders("## 挂单清单\n- buy A")
    assert "挂单清单" in out
    assert "rotation" in out


def test_rotation_section_is_first_in_email(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "rotation_orders.md").write_text("## 轮动目标", encoding="utf-8")
    (data / "rotation_orders.json").write_text(
        '{"as_of": "' + __import__("datetime").date.today().isoformat() + '"}',
        encoding="utf-8")
    monkeypatch.setattr(sd, "HOME", tmp_path)
    out = sd.prepend_rotation_orders("# 决策仪表盘\n正文")
    assert out.index("轮动目标") < out.index("决策仪表盘")
    assert "决策优先级" in out


def test_append_rotation_orders_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "HOME", tmp_path)
    assert sd.append_rotation_orders("digest") == "digest"


def test_manual_rebalance_forces_executable_plan():
    plan = ro.apply_manual_rebalance({"is_rebalance_day": False})
    assert plan["is_rebalance_day"] is True
    assert plan["manual_rebalance"] is True


def test_latest_target_returns_weights_and_shares():
    import pandas as pd
    import numpy as np

    idx = pd.date_range("2021-01-01", periods=70, freq="B")
    qfq = pd.DataFrame({"T": 10 + np.arange(70) * 0.1,
                        "B": 5 + np.arange(70) * 0.01,
                        ro.BOND_CODE: 100 + np.arange(70) * 0.01}, index=idx)
    op = qfq.copy()
    plan = ro.latest_target(op, op, qfq, ["T"], ["B"], 100_000, 100,
                            3, 0.22, True)
    assert 0 <= plan["tech_weight"] <= 1
    assert 0 <= plan["bank_weight"] <= 1
    assert 0 <= plan["bond_weight"] <= 1
    assert plan["tech_weight"] + plan["bank_weight"] + plan["bond_weight"] <= 1.0001
    assert all(v % 100 == 0 for v in plan["target_shares"].values())
