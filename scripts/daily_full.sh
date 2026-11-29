#!/usr/bin/env bash
# VPS 版每晚全量分析 (替代 GH Actions 00-daily-analysis.yml)
# cron: 周日~周四 北京时间 20:00 → 产出次日挂单计划 + 邮件/飞书推送
set -u
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs
LOGDATE=$(date +%Y%m%d)
LOG="logs/daily_full_${LOGDATE}.log"
echo "[$(date +%T)] daily full analysis start" >> "$LOG"

source .venv/bin/activate

# 加载 .env 所有变量到环境（供子进程使用）
set -a; source .env 2>/dev/null; set +a
FEISHU_SENDER="${FEISHU_SENDER:-$HOME/pi-plugins/feishu_send.py}"

# 自选股: 优先 watchlist.json, fallback 到 .env STOCK_LIST
STOCKS=""
if [ -f data/watchlist.json ]; then
  STOCKS=$(python3 -c "import json; print(','.join(json.load(open('data/watchlist.json'))))" 2>/dev/null)
fi
if [ -z "$STOCKS" ]; then
  STOCKS=$(grep '^STOCK_LIST=' .env 2>/dev/null | cut -d= -f2)
fi
# 合并持仓股: 持仓必须每次分析 (与自选去重)
HELD=$(set -a; source .env 2>/dev/null; set +a; python3 -c "
try:
    from src.services.portfolio_service import PortfolioService
    snap = PortfolioService().get_portfolio_snapshot(include_realtime=False)
    codes = [p['symbol'] for a in (snap.get('accounts') or []) for p in (a.get('positions') or []) if (p.get('quantity') or 0) > 0]
    print(','.join(codes))
except Exception:
    pass" 2>/dev/null)
if [ -n "$HELD" ]; then
  if [ -n "$STOCKS" ]; then STOCKS="$STOCKS,$HELD"; else STOCKS="$HELD"; fi
  STOCKS=$(python3 -c "print(','.join(dict.fromkeys('$STOCKS'.split(','))))" 2>/dev/null)
fi
# 先生成规则层目标（不依赖 LLM），把轮动目标并入分析池，避免“建议买入却没分析过”
timeout 600 python scripts/rotation_orders.py >> "$LOG" 2>&1
ROT_EXIT=$?
echo "[$(date +%T)] rotation orders exit $ROT_EXIT" >> "$LOG"
if [ "$ROT_EXIT" -ne 0 ]; then
  .venv/bin/python $FEISHU_SENDER "⚠️ DSA轮动目标生成失败 ($(date +%H:%M)) — 请查看 daily_full_${LOGDATE}.log" 2>> "$LOG"
fi
ROT_STOCKS=$(python3 -c "
import sys
sys.path.insert(0,'.')
from scripts.rotation_orders import load_rotation_target_codes
print(','.join(load_rotation_target_codes()) )" 2>/dev/null)
if [ -n "$ROT_STOCKS" ]; then
  # 轮动目标排在最前：LLM 运行时长上限到来时，优先保证可执行目标被分析。
  STOCKS="$ROT_STOCKS,$STOCKS"
  STOCKS=$(python3 -c "print(','.join(dict.fromkeys('$STOCKS'.split(','))))" 2>/dev/null)
fi
echo "[$(date +%T)] watchlist+rotation=$STOCKS" >> "$LOG"

# 第一轮: 大盘复盘
timeout 4500 python main.py --market-review --force-run --max-runtime 4440 --no-notify >> "$LOG" 2>&1
echo "[$(date +%T)] market-review exit $?" >> "$LOG"
# 第二轮: 自选股分析
timeout 3300 python main.py --stocks "$STOCKS" --no-market-review --force-run --max-runtime 3240 --no-notify >> "$LOG" 2>&1
echo "[$(date +%T)] full exit $?" >> "$LOG"
# 第三轮: AlphaSift 选股
timeout 3300 python scripts/alphasift_screen_and_analyze.py >> "$LOG" 2>&1
echo "[$(date +%T)] alphasift exit $?" >> "$LOG"
# 第四轮: 由交易助手据已生成的轮动目标生成每日挂单建议
timeout 600 python scripts/unified_plan.py >> "$LOG" 2>&1
UNIFIED_EXIT=$?
echo "[$(date +%T)] unified plan exit $UNIFIED_EXIT" >> "$LOG"
if [ "$UNIFIED_EXIT" -ne 0 ]; then
  .venv/bin/python $FEISHU_SENDER "⚠️ DSA一体化执行清单生成失败 ($(date +%H:%M)) — 请查看 daily_full_${LOGDATE}.log" 2>> "$LOG"
fi
timeout 300 python scripts/trading_assistant.py >> "$LOG" 2>&1
ASSISTANT_EXIT=$?
echo "[$(date +%T)] trading assistant exit $ASSISTANT_EXIT" >> "$LOG"
if [ "$ASSISTANT_EXIT" -ne 0 ]; then
  .venv/bin/python $FEISHU_SENDER "⚠️ DSA交易助手生成失败 ($(date +%H:%M)) — 请查看 daily_full_${LOGDATE}.log" 2>> "$LOG"
fi
timeout 300 python scripts/send_digest_email.py >> "$LOG" 2>&1
DIGEST_EXIT=$?
echo "[$(date +%T)] digest email exit $DIGEST_EXIT" >> "$LOG"
if [ "$DIGEST_EXIT" -ne 0 ]; then
  .venv/bin/python $FEISHU_SENDER "⚠️ DSA晚报发送失败 ($(date +%H:%M)) — 请查看 daily_full_${LOGDATE}.log" 2>> "$LOG"
fi
