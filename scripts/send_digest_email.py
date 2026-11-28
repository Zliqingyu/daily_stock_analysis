#!/usr/bin/env python3
"""Send one short email containing only the order lists.

The full DSA report stays on disk; this script extracts the 挂单清单 block
before the decision dashboard and mails only that block.
"""
import json
import os
import smtplib
from datetime import datetime, date
import sys
from email.mime.text import MIMEText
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


def load_env():
    env = {}
    path = HOME / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.strip().split("=", 1)
                env.setdefault(k, v.strip().strip('"').strip("'"))
    return env


def smtp_host(sender: str) -> str:
    domain = sender.split("@")[-1].lower() if "@" in sender else ""
    if "qq.com" in domain:
        return "smtp.qq.com"
    if "163.com" in domain:
        return "smtp.163.com"
    if "gmail.com" in domain:
        return "smtp.gmail.com"
    return "smtp.163.com"


def main():
    reports = sorted((p for p in (HOME / "reports").glob("report_*.md")
                      if not p.name.startswith("report_alphasift_")),
                     key=lambda p: p.stat().st_mtime)
    if not reports:
        print("no report found")
        return 1
    digest = extract_digest_from_report(reports[-1].read_text(encoding="utf-8", errors="replace"))
    digest = append_rotation_orders(digest)
    env = load_env()
    sender = env.get("EMAIL_SENDER", "")
    password = env.get("EMAIL_PASSWORD", "")
    receivers = [r.strip() for r in env.get("EMAIL_RECEIVERS", "").split(",") if r.strip()]
    if not sender or not password or not receivers:
        print("email config incomplete")
        return 1
    msg = MIMEText(digest, "plain", "utf-8")
    msg["Subject"] = f"DSA 挂单清单 {reports[-1].stem.replace('report_', '')}"
    msg["From"] = sender
    msg["To"] = ",".join(receivers)
    with smtplib.SMTP_SSL(smtp_host(sender), 465, timeout=20) as server:
        server.login(sender, password)
        server.sendmail(sender, receivers, msg.as_string())
    print("sent", len(digest), "chars")
    return 0


if __name__ == "__main__":
    sys.exit(main())
