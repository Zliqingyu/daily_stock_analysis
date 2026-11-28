"""Regression tests for daily report selection on days without a new report."""

import os
from datetime import date, timedelta

import pytest

from scripts import price_alert_email as pa
from scripts import unified_plan as up


def _write_report(tmp_path, days_ago, *, prefix="report_"):
    reports = tmp_path / "reports"
    reports.mkdir(exist_ok=True)
    day = date.today() - timedelta(days=days_ago)
    path = reports / f"{prefix}{day:%Y%m%d}.md"
    path.write_text("body", encoding="utf-8")
    return path


@pytest.mark.parametrize("module", [pa, up])
def test_latest_report_uses_most_recent_dated_report_on_non_report_day(tmp_path, monkeypatch, module):
    """Friday/Monday alerts must use the last trading day's report, not skip."""
    old = _write_report(tmp_path, 5)
    recent = _write_report(tmp_path, 4)
    # mtime deliberately contradicts the filename date: date must win.
    os.utime(old, (2_000_000_000, 2_000_000_000))
    os.utime(recent, (1_000_000_000, 1_000_000_000))
    monkeypatch.setattr(module, "HOME", tmp_path)

    assert module.latest_report() == recent


@pytest.mark.parametrize("module", [pa, up])
def test_latest_report_rejects_report_older_than_four_days(tmp_path, monkeypatch, module):
    _write_report(tmp_path, 5)
    monkeypatch.setattr(module, "HOME", tmp_path)

    assert module.latest_report() is None


@pytest.mark.parametrize("module", [pa, up])
def test_latest_report_ignores_alphasift_and_future_reports(tmp_path, monkeypatch, module):
    _write_report(tmp_path, 1, prefix="report_alphasift_")
    _write_report(tmp_path, -1)
    monkeypatch.setattr(module, "HOME", tmp_path)

    assert module.latest_report() is None
