# 科技/银行避险轮动研究脚本

`scripts/tech_bank_rotation.py` 是一个**纯研究**脚本，不下单、不接入日报或策略主流程。

## 方法

- 科技腿：默认 6 只半导体股，逐股按 MACD(26,52,5) 判断仓位（DIF > DEA 持有，否则空仓）。
- 银行腿：默认 6 只银行/两油股，等权买入持有。
- 资金调度：科技腿实际空出的比例转入银行腿；权重每日按收盘信号计算，次日开盘成交。
- 成本：单边 0.1%，同时计入个股换仓和两腿间资金转移。
- 数据：akshare 前复权日线，可用 `--start` / `--end` 调整。

## 用法

```bash
python scripts/tech_bank_rotation.py
python scripts/tech_bank_rotation.py --tech-codes 688981,002371 \
  --bank-codes 601166,600036 --fast 26 --slow 52 --signal 5 \
  --json-out /tmp/rotation.json
```

输出全期、2021-2024 训练段、2025-2026 测试段的年化与最大回撤，以及平均科技仓位。

## 有限资金模式

默认输出是分数仓位、无限可分的理想化结果。加 `--capital` 后改用整数手模拟：

```bash
python scripts/tech_bank_rotation.py --start 20160101 --capital 100000 --lot-size 100 \
  --tech-codes 002371,600460,002049,603986,300661,603501,600584,002156 \
  --bank-codes 601166,600036,000001,601288,600028,601857,601398,601939,601988,601328,600016,601088,600900,601998
```

该模式按 100 股整数倍下单、买不起就少买、剩余留现金、不加杠杆，输出 `finite full/train/test` 三档年化与期末现金。

## 费用与数据口径

- 有限资金模式默认按 A 股真实费用：佣金 `max(5 元, 成交额 × 0.1%)` 双边，卖出印花税 2023-08-28 前 0.1%、之后 0.05%。
- `--adjust ''` 使用未复权价，适合严格的 point-in-time 回测；默认 `qfq` 含未来分红/拆分因子，只适合粗略研究。
- 分数仓位模式中的 `tech_net` 已经是按 `1/N` 加权后的篮内收益，不再乘 `tech_weight`，避免重复缩放。

## 低换手现实版

`scripts/rotation_lowfreq_backtest.py` 加入月度/周度调仓、最小偏离阈值和最多持仓数，默认月度、5% 阈值、最多 12 只、真实费用：

```bash
python scripts/rotation_lowfreq_backtest.py --freq M --threshold 0.05 --max-pos 12
```

价格口径是"原始价成交、前复权估值"：

- 买卖按**未复权开盘价**成交（真实现金、100 股整数手），信号（MACD、20 日动量、20 日已实现波动）全部用**前复权收盘**计算，避免除权日假跳空。
- 持股数每日按 qfq/原始的复权因子比例调整（factor_t = qfq_close_t / raw_close_t，shares_t = shares_{t-1} × factor_t / factor_{t-1}），净值 = 调整后股数 × 原始收盘，分红/拆分因此计入总回报。
- 停牌/缺失收盘按最后已知收盘前向填充估值，持仓绝不按零计价。
- 面板额外加载窗口前 180 个自然日做信号预热，回测窗口**第一个交易日即调仓**。
- 调仓日先卖后买，买入按可用现金截断，日内不会出现负现金。

### 可选波动率目标叠加（VT）

加 `--vol-target` 后科技腿按 `min(1, 目标波动 / 20日已实现波动)` 缩放（用前复权科技篮子日收益、年化 252），缩出去的部分转入 511260 国债 ETF（`--cash-residual` 可改回留现金），银行腿不变；目标波动默认 0.22，可用 `--target-vol` 覆盖：

```bash
python scripts/rotation_lowfreq_backtest.py --vol-target              # VT22
python scripts/rotation_lowfreq_backtest.py --vol-target --target-vol 0.15
```

当前主策略默认：月度调仓、目标波动 0.22、最多 12 只持仓（科技 8 只等权约 12.5%/只，银行按名额补足），VT 缩出的资金转入 511260 国债 ETF（基金免印花税）。另加沪深300 熊市闸门：收盘同时低于 MA200 与 MA120 时科技腿清零，资金转入银行腿。主配置回测（2021-01-01 ~ 2026-11-27，5 万本金）：CAGR **27.07%** / 最大回撤 **−13.86%** / **494 笔**（多轮 bug 修复后复跑值）。关掉闸门可用 `--no-market-gate` 复现旧基线 18.54% / −13.15% / 560 笔；旧版“残差留现金 + 上限 10”需再加 `--max-pos 10 --cash-residual` 才是 18.84% / −13.66% / 542 笔。

## 每日目标仓位提示

`scripts/rotation_plan.py` 用同一规则按最新收盘生成次日开盘的目标仓位，只输出建议，不下单：

```bash
python scripts/rotation_plan.py --capital 100000
python scripts/rotation_plan.py --as-of 2026-11-27 --json-out data/rotation_plan.json
python scripts/rotation_orders.py --force-rebalance   # 手动触发一次可执行调仓，不必等月末
```

输出包含科技腿权重、在场/空仓标的、银行腿等权目标、整数股目标股数及估算剩余现金。目标股数按**信号日开盘价**整手化，表格参考价显示最新收盘价，实际按下一交易日开盘成交，存在一天口径差。

## 一体化执行清单

`scripts/unified_plan.py` 把月度轮动目标、日报价位、当前持仓现金和 DSA 硬规则合成一张买卖执行清单，输出到 `data/unified_plan.md/.json`，并放在邮件最前面。执行口径固定为**次日开盘价**：日报价位只用于风险校验和盘中保护，不作为延迟成交的理由。该执行层对照测试脚本为 `/tmp/unified_backtest.py`（临时研究文件）。

## 每日挂单清单接入

`scripts/rotation_orders.py` 按当前持仓和现金计算目标仓位，并把「目标股数 / 当前股数 / 差异 / 买卖动作」写入 `data/rotation_orders.md`。`daily_full.sh` 先生成轮动目标，再生成一体化执行清单，`trading_assistant.py` 和 `send_digest_email.py` 都读取同一份 unified_plan，邮件数量不变。

晚上 20:00 生成目标，使用**当日收盘信号**，按**下一个交易日开盘价**执行。月末最后一个交易日的邮件标注为「月度调仓日（明早开盘执行）」，其它交易日标注为「非调仓日，仅观察，不动作」——这样晚上就能看到目标并挂单。盘中触价邮件读取同一份轮动目标：调仓日只提示目标股买卖价位，非调仓日只做持仓止损/止盈保护，轮动外持仓只保护不加仓。原策略文件已备份在 `backup/pre_rotation/`，标签 `pre-rotation-strategy` 指向迁移前提交。

## 注意事项

- 默认参数是在原 6+6 标的上研究得到的，换标的后必须重新验证，不能直接当作收益承诺。
- 结果对“分数仓位转移”敏感：二值切换（只要有科技仓位就 100% 科技）表现明显更差。
- 未计滑点、涨跌停无法成交、股息税和融资成本；停牌日按最后已知收盘估值、无法调仓。qfq 复权因子含未来分红信息（严格 point-in-time 回测不可用此口径成交价）。不构成投资建议。
