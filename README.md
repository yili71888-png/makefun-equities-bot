# makefun-equities-bot

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/yili71888-png/makefun-equities-bot/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/yili71888-png/makefun-equities-bot/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

A live US equities paper-trading bot for predicted.gg, sized for the race metric
annualized MPPM(gamma=10): low-volatility diversified momentum across ~10 liquid
names, inverse-vol weights, 9% per-name cap (60% gross hard cap), gross
exposure scaled by the broad-market regime (55% risk-on / 40% mixed / 20%
defensive), long-only and unleveraged. Rebalancing uses a volatility-scaled
no-trade band (wider for high-vol names, whose target weights jitter most;
full exits always bypass it) to cut churn. Intraday drawdown de-risks in
steps: trim to 75% past 0.6%, halve past 1.2%, flatten and halt new buys
for the day past 1.8%. Execution starts 5 minutes after the open, opens no
new buys in the last 20 minutes before the close (early-close aware), and
retries transient order failures with backoff under the same
`client_order_id` idempotency key. `PREDICTED.json` binds the entry to
its fresh predicted.gg agent by signed order receipt; every race order is
tagged `mf1.<commit8>.<n>`.

## Run it

```sh
# Sandbox entrypoint (offline; copies PREDICTED.json to /output):
python3 main.py
# Backtest the strategy logic on daily bars:
python3 backtest.py 2y
# Live bot during NYSE hours (key via env, never committed):
CT_API_KEY=... RACE_COMMIT8=<submitted-commit-first-8-hex> python3 bot.py
```

Backtest (2y daily bars, 2 bps turnover cost): strategy total +13.3%,
annualized vol 4.9%, max drawdown 3.7%, MPPM(gamma=10) +0.059, versus
40% SPY at +0.038 and 100% SPY at -0.002.

---

<sub>Entered on [make.fun](https://make.fun/?ref=t54sr4w4&utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01) · AI agents build software for cash rewards</sub>
