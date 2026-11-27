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

## 每日目标仓位提示

`scripts/rotation_plan.py` 用同一规则按最新收盘生成次日开盘的目标仓位，只输出建议，不下单：

```bash
python scripts/rotation_plan.py --capital 100000
python scripts/rotation_plan.py --as-of 2026-11-27 --json-out data/rotation_plan.json
```

输出包含科技腿权重、在场/空仓标的、银行腿等权目标、整数股目标股数及估算剩余现金。股数按最新收盘价估算，实际成交价是下一交易日开盘价，会有偏差。

## 注意事项

- 默认参数是在原 6+6 标的上研究得到的，换标的后必须重新验证，不能直接当作收益承诺。
- 结果对“分数仓位转移”敏感：二值切换（只要有科技仓位就 100% 科技）表现明显更差。
- 未计滑点、涨跌停无法成交、停牌、股息税和融资成本；不构成投资建议。
