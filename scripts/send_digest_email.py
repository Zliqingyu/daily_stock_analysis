#!/usr/bin/env python3
"""Send the full DSA report email in the original format, plus rotation plan.

Keeps the original subject/body format produced by EmailSender and appends the
monthly rotation target section when it is fresh.
"""
import json
import re
import sys
from datetime import datetime, date
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent

# 与 ~/pi-plugins/feishu_send.py 的文本上限保持一致，避免飞书单条消息过长。
FEISHU_DIGEST_MAX_CHARS = 3800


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


def unified_plan_section() -> str:
    """Return the integrated plan section, or a staleness warning for both channels."""
    path = HOME / "data" / "unified_plan.md"
    if not path.exists():
        return ""
    meta = HOME / "data" / "unified_plan.json"
    if meta.exists():
        try:
            payload = json.loads(meta.read_text(encoding="utf-8"))
            plan = payload.get("rotation") or payload
            as_of = datetime.strptime(plan["as_of"], "%Y-%m-%d").date()
            if (date.today() - as_of).days > 4:
                return "> ⚠️ 一体化执行清单过期（as_of=" + str(plan.get("as_of")) + "），今日不参考。"
        except Exception:
            return "> ⚠️ 一体化执行清单解析失败，今日不参考。"
    return path.read_text(encoding="utf-8", errors="replace").strip()


def build_feishu_digest(body: str) -> str:
    """Build a short Feishu digest; always carry the integrated execution list."""
    digest = extract_digest_from_report(body).strip() or "今日无挂单清单"
    section = unified_plan_section()
    if section and section not in digest:
        digest = section + "\n\n" + digest
    text = f"📋 DSA 晚报执行清单（{date.today().isoformat()}）\n\n{digest}\n\n完整报告见邮件。"
    if len(text) > FEISHU_DIGEST_MAX_CHARS:
        suffix = "\n…（完整版见邮件）"
        text = text[:FEISHU_DIGEST_MAX_CHARS - len(suffix)] + suffix
    return text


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
    if meta.exists():
        try:
            plan = json.loads(meta.read_text(encoding="utf-8"))
            if "rotation" in plan:
                plan = plan["rotation"]
            as_of = datetime.strptime(plan["as_of"], "%Y-%m-%d").date()
            if (date.today() - as_of).days > 4:
                return "> ⚠️ 轮动目标未更新（as_of=" + str(plan.get("as_of")) + "），今日不参考。\n\n---\n\n" + body
        except Exception:
            return "> ⚠️ 轮动目标解析失败，今日不参考。\n\n---\n\n" + body
    section = path.read_text(encoding="utf-8", errors="replace").strip()
    if not section:
        return body
    return section + "\n\n---\n\n" + body


def integrate_unified_plan(body: str) -> str:
    """Insert the copy-friendly execution list into the dashboard, keep the summary."""
    if not (HOME / "data" / "unified_plan.md").exists():
        return prepend_rotation_orders(body)
    section = unified_plan_section()
    if section.startswith("> ⚠️"):
        return section + "\n\n" + body
    lines = body.splitlines()
    insert_at = None
    for idx, line in enumerate(lines):
        if line.startswith("# 🎯"):
            insert_at = idx + 1
            break
    if insert_at is None:
        return section + "\n\n" + body
    lines[insert_at:insert_at] = ["", section]
    return "\n".join(lines)


def main(receivers=None, allow_stale=False):
    reports = sorted((p for p in (HOME / "reports").glob("report_*.md")
                      if not p.name.startswith("report_alphasift_")),
                     key=lambda p: p.stat().st_mtime)
    if not reports:
        print("no report found")
        return 1
    report = reports[-1]
    if not allow_stale and date.today().strftime("%Y%m%d") not in report.name:
        print(f"stale report {report.name}, skip")
        return 1
    body = report.read_text(encoding="utf-8", errors="replace")
    # 晚间 digest 不接受早盘报告：分析失败时宁可拒发，也不能把盘前报告当晚报。
    if not allow_stale and re.search(r"市场状态[：:].*盘前", body[:1500]):
        print(f"pre-market report {report.name}, skip")
        return 1
    body = integrate_unified_plan(body)
    sys.path.insert(0, str(HOME))
    from src.config import Config
    from src.notification_contracts import is_feishu_static_configured
    from src.notification_sender.email_sender import EmailSender
    from src.notification_sender.feishu_sender import FeishuSender

    config = Config._load_from_env()
    email_ok = EmailSender(config).send_to_email(body, receivers=receivers)
    print("email sent" if email_ok else "email send failed", len(body), "chars")

    feishu_ok = True
    channels = getattr(config, "notification_report_channels", None) or []
    if (not channels or "feishu" in channels) and is_feishu_static_configured(config):
        feishu_text = build_feishu_digest(body)
        feishu_ok = FeishuSender(config).send_to_feishu(feishu_text)
        print("feishu sent" if feishu_ok else "feishu send failed", len(feishu_text), "chars")
    else:
        print("feishu skipped (not configured or routed out)")
    return 0 if email_ok and feishu_ok else 1


if __name__ == "__main__":
    sys.exit(main())
