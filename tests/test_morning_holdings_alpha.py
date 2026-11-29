import json
from datetime import date
from pathlib import Path

from scripts import morning_holdings_alpha as mh


def test_load_rotation_targets(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "rotation_orders.json").write_text(
        json.dumps({"as_of": date.today().isoformat(), "target_shares": {"600016": 200, "600036": 0, "601288": 100}}),
        encoding="utf-8")
    monkeypatch.setattr(mh, "ROOT", tmp_path)
    assert mh.load_rotation_targets() == ["600016", "601288"]



def test_stale_rotation_targets_are_ignored(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "rotation_orders.json").write_text(
        json.dumps({"as_of": "2026-01-01", "target_shares": {"600016": 200}}),
        encoding="utf-8")
    monkeypatch.setattr(mh, "ROOT", tmp_path)
    assert mh.load_rotation_targets() == []
