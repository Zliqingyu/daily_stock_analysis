#!/usr/bin/env python3
"""Select the latest usable daily report for scripts that run on other days.

The evening report is generated Sunday-Thursday, while price alerts also run
Friday and Monday.  Those days must use the last trading day's report instead
of silently skipping, but must never use a stale one.
"""
import re
from datetime import date, datetime
from pathlib import Path

REPORT_MAX_AGE_DAYS = 4
_REPORT_DATE = re.compile(r"report_(\d{8})")


def latest_report(reports_dir, today=None, max_age_days=REPORT_MAX_AGE_DAYS):
    """Return the most recently dated non-alphasift report within max_age_days."""
    today = today or date.today()
    candidates = []
    for path in Path(reports_dir).glob("report_*.md"):
        if path.name.startswith("report_alphasift_"):
            continue
        match = _REPORT_DATE.search(path.name)
        if not match:
            continue
        try:
            report_date = datetime.strptime(match.group(1), "%Y%m%d").date()
        except ValueError:
            continue
        if report_date <= today:
            candidates.append((report_date, path))
    if not candidates:
        return None
    report_date, path = max(candidates, key=lambda item: (item[0], item[1].stat().st_mtime))
    if (today - report_date).days > max_age_days:
        return None
    return path
