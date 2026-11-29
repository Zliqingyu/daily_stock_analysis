from datetime import date
from types import SimpleNamespace
from unittest import mock

import pytest

from scripts import send_digest_email as sd


TODAY = date.today().isoformat()


def _config(*, feishu=True, channels=None):
    return SimpleNamespace(
        email_sender="sender@example.com",
        email_password="password",
        email_receivers=None,
        feishu_webhook_url=None,
        feishu_app_id="app-id" if feishu else None,
        feishu_app_secret="app-secret" if feishu else None,
        feishu_chat_id="chat-id" if feishu else None,
        notification_report_channels=channels or [],
    )


@pytest.fixture
def digest_home(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "unified_plan.md").write_text(
        "## 📊 今日执行清单\n| 600036 | 买入 | 100 |\n", encoding="utf-8")
    (data / "unified_plan.json").write_text(
        '{"as_of": "' + TODAY + '"}', encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / ("report_" + TODAY.replace("-", "") + ".md")).write_text(
        "# 📋 挂单清单\n- 招行：买入 100 股\n\n---\n\n"
        "# 🎯 决策仪表盘\n\n## 📊 分析结果摘要\n🟢 招行：买入\n\n"
        "---\n\n完整报告独有内容 FULL_REPORT_MARKER\n",
        encoding="utf-8")
    monkeypatch.setattr(sd, "HOME", tmp_path)
    return tmp_path


def _patch_senders(config):
    return (
        mock.patch("src.config.Config._load_from_env", return_value=config),
        mock.patch("src.notification_sender.email_sender.EmailSender.send_to_email",
                   return_value=True),
        mock.patch("src.notification_sender.feishu_sender.FeishuSender.send_to_feishu",
                   return_value=True),
    )


def test_evening_digest_sends_both_email_and_feishu(digest_home):
    patches = _patch_senders(_config())
    with patches[0], patches[1] as email_send, patches[2] as feishu_send:
        assert sd.main() == 0

    email_send.assert_called_once()
    feishu_send.assert_called_once()
    email_body = email_send.call_args.args[0]
    assert "今日执行清单" in email_body
    assert "FULL_REPORT_MARKER" in email_body

    feishu_text = feishu_send.call_args.args[0]
    assert "执行清单" in feishu_text
    assert "完整分析见邮件" in feishu_text
    assert "招行：买入 100 股" not in feishu_text
    assert "FULL_REPORT_MARKER" not in feishu_text
    assert len(feishu_text) <= sd.FEISHU_DIGEST_MAX_CHARS


def test_feishu_digest_always_includes_execution_plan(digest_home):
    """Feishu always carries the integrated plan, never the LLM report body."""
    patches = _patch_senders(_config())
    with patches[0], patches[1], patches[2] as feishu_send:
        assert sd.main() == 0

    text = feishu_send.call_args.args[0]
    assert "今日执行清单" in text
    assert "| 600036 | 买入 | 100 |" in text
    assert "🟢 招行：买入" not in text


def test_stale_plan_warning_reaches_feishu(digest_home):
    plan = digest_home / "data" / "unified_plan.json"
    plan.write_text('{"as_of": "2026-01-01"}', encoding="utf-8")
    patches = _patch_senders(_config())
    with patches[0], patches[1], patches[2] as feishu_send:
        assert sd.main() == 0
    assert "过期" in feishu_send.call_args.args[0]


def test_premarket_report_is_not_sent_as_evening_digest(digest_home):
    report = digest_home / "reports" / ("report_" + TODAY.replace("-", "") + ".md")
    report.write_text(
        "# 🎯 决策仪表盘\n\n市场状态：A股 · 盘前\n\n## 📊 分析结果摘要\n🟢 招行：买入\n",
        encoding="utf-8")
    patches = _patch_senders(_config())
    with patches[0], patches[1] as email_send, patches[2] as feishu_send:
        assert sd.main() == 1
    email_send.assert_not_called()
    feishu_send.assert_not_called()


def test_feishu_digest_includes_plan_when_order_block_is_missing(digest_home):
    report = digest_home / "reports" / ("report_" + TODAY.replace("-", "") + ".md")
    report.write_text(
        "# 🎯 决策仪表盘\n\n## 📊 分析结果摘要\n🟢 招行：买入\n\n"
        "---\n\nFULL_REPORT_MARKER\n", encoding="utf-8")

    patches = _patch_senders(_config())
    with patches[0], patches[1], patches[2] as feishu_send:
        assert sd.main() == 0

    assert "今日执行清单" in feishu_send.call_args.args[0]
    assert "| 600036 | 买入 | 100 |" in feishu_send.call_args.args[0]
    assert "🟢 招行：买入" not in feishu_send.call_args.args[0]


def test_long_feishu_digest_is_truncated(digest_home):
    report = digest_home / "reports" / ("report_" + TODAY.replace("-", "") + ".md")
    (digest_home / "data" / "unified_plan.md").write_text(
        "## 📊 今日执行清单\n" + ("| 600036 | 买入 | 100 |\n" * 400), encoding="utf-8")

    patches = _patch_senders(_config())
    with patches[0], patches[1], patches[2] as feishu_send:
        assert sd.main() == 0

    text = feishu_send.call_args.args[0]
    assert len(text) <= sd.FEISHU_DIGEST_MAX_CHARS
    assert text.endswith("…（完整版见邮件）")


def test_feishu_failure_keeps_email_and_reports_failure(digest_home):
    patches = _patch_senders(_config())
    with patches[0], patches[1] as email_send, \
            mock.patch("src.notification_sender.feishu_sender.FeishuSender.send_to_feishu",
                       return_value=False) as feishu_send:
        assert sd.main() == 1

    email_send.assert_called_once()
    feishu_send.assert_called_once()


@pytest.mark.parametrize("config", [
    _config(feishu=False),
    _config(channels=["email"]),
])
def test_feishu_skipped_when_unconfigured_or_routed_out(digest_home, config):
    patches = _patch_senders(config)
    with patches[0], patches[1] as email_send, patches[2] as feishu_send:
        assert sd.main() == 0

    email_send.assert_called_once()
    feishu_send.assert_not_called()
