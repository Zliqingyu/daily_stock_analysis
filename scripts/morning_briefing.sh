#!/usr/bin/env bash
# VPS 早盘 briefing — 只跑持仓 + AlphaSift，不跑自选
# cron: 周一~周五 北京时间 08:35 (开盘前)
set -u
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs
LOGDATE=$(date +%Y%m%d)
LOG="logs/morning_briefing_${LOGDATE}.log"
echo "[$(date +%T)] morning briefing start" >> "$LOG"

source .venv/bin/activate

# 加载 .env 所有变量到环境（供子进程使用）
set -a; source .env 2>/dev/null; set +a
export DSA_SKIP_TRADE_PLAN=1  # 晨报不生成挂单清单, 只在晚盘出

# 第一轮: 持仓 + AlphaSift 选股（不跑自选 watchlist）
timeout 3300 python scripts/morning_holdings_alpha.py >> "$LOG" 2>&1
echo "[$(date +%T)] morning holdings+alpha exit $?" >> "$LOG"

# WATCHDOG: 早报结束时验证报告 + 真实投递标记, 缺任一条件才飞书告警
# 报告先落盘再推送, 只看文件存在会漏掉 SMTP/飞书失败; 只扫描本轮日志避免误判
RUN_START=$(grep -n 'morning briefing start' "$LOG" 2>/dev/null | tail -1 | cut -d: -f1)
DELIVERY_OK=0
if [ -n "$RUN_START" ] && tail -n +"$RUN_START" "$LOG" | grep -q -m1 -E '邮件发送成功|App Bot 消息发送成功'; then
  DELIVERY_OK=1
fi
REPORT_TODAY=$(ls -t reports/ 2>/dev/null | grep -c "$LOGDATE" || true)
if [ "$REPORT_TODAY" -eq 0 ] || [ "$DELIVERY_OK" -eq 0 ]; then
  REASON=""
  [ "$REPORT_TODAY" -eq 0 ] && REASON="报告未生成"
  [ "$DELIVERY_OK" -eq 0 ] && REASON="${REASON:+$REASON; }未检测到真实投递标记"
  echo "[$(date +%T)] WATCHDOG: 早报推送未确认 ($REASON)" >> "$LOG"
  .venv/bin/python /home/kos/pi-plugins/feishu_send.py "⚠️ DSA早报推送失败 ($(date +%H:%M)) — ${REASON:-推送状态未知}, 请查看 morning_briefing_${LOGDATE}.log 或等我补推" 2>> "$LOG"
fi

# ETF 双动量轮动信号卡片 (上游 etf_rotation 移植, 失败不阻塞主报)
echo "[$(date +%T)] etf rotation signal start" >> "$LOG"
timeout 600 python scripts/etf_rotation_signal.py >> "$LOG" 2>&1
echo "[$(date +%T)] etf rotation signal exit $?" >> "$LOG"
