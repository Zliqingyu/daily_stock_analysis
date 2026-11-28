#!/usr/bin/env bash
# 触价邮件提醒 — 盘中每2分钟轮询, 触达日报买卖位即发邮件
# cron: */2 9-15 * * 1-5  (交易时段过滤在脚本内)
set -u
cd "$(dirname "$0")/.." || exit 1
source .venv/bin/activate
set -a; source .env 2>/dev/null; set +a
# 触价提醒排除地址由 .env 的 PRICE_ALERT_EXCLUDE 配置
EXCLUDE="${PRICE_ALERT_EXCLUDE:-}"
if [ -n "$EXCLUDE" ]; then
  export EMAIL_RECEIVERS=$(printf '%s' "${EMAIL_RECEIVERS:-}" | tr ',' '\n' | grep -v "^${EXCLUDE}$" | paste -sd, -)
else
  export EMAIL_RECEIVERS="${EMAIL_RECEIVERS:-}"
fi
if [ -z "$EMAIL_RECEIVERS" ]; then
  echo "$(date '+%F %T') 触价提醒无收件人, 跳过" >> "logs/price_alert_$(date +%Y%m%d).log"
  exit 0
fi
python scripts/price_alert_email.py >> "logs/price_alert_$(date +%Y%m%d).log" 2>&1
