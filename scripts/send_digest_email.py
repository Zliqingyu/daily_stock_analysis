#!/usr/bin/env python3
"""Send the full DSA report email in the original format, plus rotation plan.

Keeps the original subject/body format produced by EmailSender and appends the
monthly rotation target section when it is fresh.
"""
import json
import sys
from datetime import datetime, date
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent


def extract_digest_from_report(text: str) -> str:
    if "挂单清单" in text:
        if "\n---\n" in text:
            return text.split("\n---\n", 1)[0].strip()
        if "# 🎯" in text:
            return text.split("# 🎯", 1)[0].strip()
        return text.strip()
    if "分析结果摘要" in text:
        part = text.split("分析结果摘要", 1)[1].split("\n## ", 1)[0]
        return "## 📊 分析结果摘要\n" + part.strip()
    return "今日无挂单清单"


def append_rotation_orders(digest: str) -> str:
    path = HOME / "data" / "rotation_orders.md"
    meta = HOME / "data" / "rotation_orders.json"
    if not path.exists():
        return digest
    if meta.exists():
        try:
            plan = json.loads(meta.read_text(encoding="utf-8"))
            if "rotation" in plan:
                plan = plan["rotation"]
            as_of = datetime.strptime(plan["as_of"], "%Y-%m-%d").date()
            if (date.today() - as_of).days > 4:
                return digest.rstrip() + "\n\n> ⚠️ 轮动目标未更新（as_of=" \
                    + str(plan.get("as_of")) + "），今日不参考。\n"
        except Exception:
            return digest.rstrip() + "\n\n> ⚠️ 轮动目标解析失败，今日不参考。\n"
    section = path.read_text(encoding="utf-8", errors="replace").strip()
    if not section:
        return digest
    return digest.rstrip() + "\n\n" + section + "\n"


def prepend_rotation_orders(body: str) -> str:
    """Put the integrated execution plan at the very top of the report email."""
    unified = HOME / "data" / "unified_plan.md"
    path = unified if unified.exists() else HOME / "data" / "rotation_orders.md"
    meta = HOME / "data" / "unified_plan.json" if unified.exists() else HOME / "data" / "rotation_orders.json"
    if not path.exists():
        return body
    header = "> 决策优先级：下方「分析结果摘要」只提供个股执行价位，不改变本段的组合目标仓位。\n\n"
    if meta.exists():
        try:
            plan = json.loads(meta.read_text(encoding="utf-8"))
            if "rotation" in plan:
                plan = plan["rotation"]
            as_of = datetime.strptime(plan["as_of"], "%Y-%m-%d").date()
            if (date.today() - as_of).days > 4:
                return header + "> ⚠️ 轮动目标未更新（as_of=" + str(plan.get("as_of")) + "），今日不参考。\n\n---\n\n" + body
        except Exception:
            return header + "> ⚠️ 轮动目标解析失败，今日不参考。\n\n---\n\n" + body
    section = path.read_text(encoding="utf-8", errors="replace").strip()
    if not section:
        return body
    return header + section + "\n\n---\n\n" + body


def integrate_unified_plan(body: str) -> str:
    """Put the single authoritative execution table inside the dashboard."""
    path = HOME / "data" / "unified_plan.md"
    meta = HOME / "data" / "unified_plan.json"
    if not path.exists():
        return body
    warning = ""
    if meta.exists():
        try:
            payload = json.loads(meta.read_text(encoding="utf-8"))
            plan = payload.get("rotation") or payload
            as_of = datetime.strptime(plan["as_of"], "%Y-%m-%d").date()
            if (date.today() - as_of).days > 4:
                warning = "> ⚠️ 一体化执行清单过期（as_of=" + str(plan.get("as_of")) + "），今日不参考。\n\n"
        except Exception:
            warning = "> ⚠️ 一体化执行清单解析失败，今日不参考。\n\n"
    section = path.read_text(encoding="utf-8", errors="replace").strip()
    if warning:
        return warning + body
    section = section.replace("## ✅ 一体化买卖执行清单（最高优先级）",
                              "## ✅ 今日执行清单（唯一权威）", 1)
    note = "> 下方「分析结果摘要」与个股详情只作为数据依据和执行价位参考，不作为独立买卖指令。\n\n"
    lines = body.splitlines()
    insert_at = None
    for idx, line in enumerate(lines):
        if line.startswith("# 🎯"):
            insert_at = idx + 1
            break
    if insert_at is None:
        for idx, line in enumerate(lines):
            if "分析结果摘要" in line:
                insert_at = idx
                break
    if insert_at is None:
        return section + "\n\n---\n\n" + note + body
    new_lines = lines[:insert_at] + ["", section, "", note.rstrip()] + lines[insert_at:]
    return "\n".join(new_lines)


def main(receivers=None):
    reports = sorted((p for p in (HOME / "reports").glob("report_*.md")
                      if not p.name.startswith("report_alphasift_")),
                     key=lambda p: p.stat().st_mtime)
    if not reports:
        print("no report found")
        return 1
    body = reports[-1].read_text(encoding="utf-8", errors="replace")
    body = integrate_unified_plan(body)
    sys.path.insert(0, str(HOME))
    from src.config import Config
    from src.notification_sender.email_sender import EmailSender
    ok = EmailSender(Config._load_from_env()).send_to_email(body, receivers=receivers)
    print("sent" if ok else "send failed", len(body), "chars")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
