# 赛道一：ETHUSDT BBW RSI CCI Reversion Agent

这是一个用于 GetAgent / MuleRun Studio 的 Crypto 合约交易 Playbook。策略目标是在 ETHUSDT 5 分钟级别识别布林带外侧的短期极端波动，并结合 RSI、CCI、EMA 和超级趋势过滤，输出可回测、可实盘接入的交易信号。

## 策略说明

核心逻辑是均值回归：

- 当价格跌破布林带下轨，同时 RSI 和 CCI 显示超卖，并且满足 EMA / Supertrend 过滤时，允许开多。
- 当价格突破布林带上轨，同时 RSI 和 CCI 显示超买，并且满足 EMA / Supertrend 过滤时，允许开空。
- 5m Supertrend 参与开仓投票，15m Supertrend 作为方向过滤，减少逆大周期趋势交易。
- 止盈和止损使用固定涨跌幅，默认 1.6% / 1.6%。

## 默认配置

| 参数 | 值 |
|---|---:|
| 标的 | ETHUSDT |
| 市场 | USDT 合约 |
| K 线周期 | 5m |
| 方向 | 多空双开 |
| 初始资金 | 100 USDT |
| 单次保证金 | 5 USDT |
| 单次名义价值 | 250 USDT |
| 杠杆 | 50x |
| 止盈 | 1.6% |
| 止损 | 1.6% |
| 回测窗口 | 30 天 |

## 开多条件

需要满足 5 个投票条件：

1. `bbw(10,2) <= bbw(14,2)`
2. `close < bollinger_bands_lower(14,2,2)`
3. `rsi(14) < 30`
4. `ema(close,12) < ema(close,48)`
5. `cci(14) < -90`
6. 5m Supertrend 方向投票
7. 15m Supertrend 方向过滤

## 开空条件

需要满足 5 个投票条件：

1. `bbw(10,2) <= bbw(14,2)`
2. `close > bollinger_bands_upper(14,2,2)`
3. `rsi(14) > 70`
4. `ema(close,12) > ema(close,48)`
5. `cci(14) > 90`
6. 5m Supertrend 方向投票
7. 15m Supertrend 方向过滤

## 文件结构

```text
playbook/
  manifest.yaml          # GetAgent Playbook manifest
  backtest.yaml          # Backtest spec
  src/                   # Strategy source code
dist/
  *.tar.gz               # Uploadable GetAgent package
reports/
  backtest_30d.md        # One-month sandbox backtest report
```

## 回测结果

最近一次 30 天 GetAgent sandbox 回测：

- Run ID: `pbrun-c491bf7de542`
- 时间范围：2026-05-26 20:40 ~ 2026-06-24 21:20（北京时间）
- 净收益：`+25.02 USDT`
- 收益率：`+25.02%`
- 最大回撤：`7.33%`
- 胜率：`83.33%`
- 交易次数：`12`
- 手续费估算：`3.48 USDT`

完整说明见 [reports/backtest_30d.md](reports/backtest_30d.md)。

## 复现方式

1. 在 GetAgent / MuleRun Studio 上传 `dist/ethusdt-bbw-rsi-cci-reversion-30d-upload-0.3.2.tar.gz`。
2. 或直接上传 `playbook/` 目录内容作为 Playbook 包。
3. 运行 sandbox backtest。

本仓库不包含实盘收益记录、交易所 API Key、账户信息或演示视频。

## 风险提示

该策略是高杠杆短周期合约策略，历史回测不代表未来收益。强趋势、插针、流动性不足、滑点、资金费率和手续费都可能造成实际表现低于回测结果。实盘运行前应降低杠杆和仓位，并先做小资金验证。
