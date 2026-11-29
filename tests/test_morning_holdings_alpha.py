import json
from datetime import date, timedelta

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


def test_frozen_rotation_targets_are_ignored(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "rotation_orders.json").write_text(
        json.dumps({
            "as_of": date.today().isoformat(),
            "gate_status": "闸门不可用，冻结调仓",
            "target_shares": {"600016": 200, "601288": 100},
        }),
        encoding="utf-8")
    monkeypatch.setattr(mh, "ROOT", tmp_path)
    assert mh.load_rotation_targets() == []


def test_alpha_picks_need_fresh_timestamp(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    picks = tmp_path / "data" / "alpha_latest_picks.txt"
    monkeypatch.setattr(mh, "ALPHA_PICKS", picks)

    picks.write_text(
        f"600036,601288\n# updated: {date.today():%Y-%m-%d %H:%M}\n", encoding="utf-8")
    assert mh.load_alpha_picks() == ["600036", "601288"]

    picks.write_text(
        f"600036\n# updated: {date.today() - timedelta(days=5):%Y-%m-%d %H:%M}\n",
        encoding="utf-8")
    assert mh.load_alpha_picks() == []

    picks.write_text("600036\n", encoding="utf-8")
    assert mh.load_alpha_picks() == []

    picks.write_text("600036\n# updated: not-a-date\n", encoding="utf-8")
    assert mh.load_alpha_picks() == []
