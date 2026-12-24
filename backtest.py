"""Daily-bar backtest of the bot.py strategy logic (stdlib only).

Approximates the live bot without intraday signals: each day, score the
universe on vol-adjusted 20d/5d momentum from data up to yesterday's
close, take the top 10, inverse-vol weight, cap 9% per name, scale gross
by the SPY regime (55% risk-on / 40% mixed / 20% defensive), and hold
for one day. 2 bps cost on turnover. Reports the race metric,
annualized MPPM(gamma=10), next to 100% SPY and 40% SPY benchmarks.

Usage: python3 backtest.py [range]   # range like 2y (default), 5y
"""

from __future__ import annotations

import json
import math
import statistics
import sys
import urllib.parse
import urllib.request

UNIVERSE = [
    "SPY", "XLP", "XLV", "XLU", "GLD",
    "MSFT", "AAPL", "GOOGL", "AMZN", "META", "NVDA", "AVGO",
    "JPM", "V", "MA", "HD", "COST", "WMT",
    "JNJ", "UNH", "LLY", "PG", "KO", "PEP",
]
DEFENSIVE = {"XLP", "XLV", "XLU", "GLD", "JNJ", "PG", "KO", "PEP", "WMT"}
TOP_N, MAX_NAME, COST = 10, 0.09, 0.0002


def closes(symbol: str, range_: str) -> tuple[list[int], list[float]]:
    q = urllib.parse.urlencode({"range": range_, "interval": "1d"})
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{q}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        res = json.loads(resp.read())["chart"]["result"][0]
    adj = res["indicators"].get("adjclose", [{}])[0].get("adjclose")
    raw = adj or res["indicators"]["quote"][0]["close"]
    pairs = [(t, c) for t, c in zip(res["timestamp"], raw) if c]
    return [p[0] for p in pairs], [p[1] for p in pairs]


def mppm_gamma10(daily: list[float]) -> float:
    gamma = 10.0
    g = [((1.0 + r) ** (1.0 - gamma)) for r in daily]
    return (252.0 / (1.0 - gamma)) * math.log(sum(g) / len(g))


def report(name: str, daily: list[float]) -> None:
    eq, peak, max_dd = 1.0, 1.0, 0.0
    for r in daily:
        eq *= 1.0 + r
        peak = max(peak, eq)
        max_dd = max(max_dd, 1.0 - eq / peak)
    vol = statistics.pstdev(daily) * math.sqrt(252)
    print(f"{name:22s} total={eq-1:+.2%}  ann_vol={vol:.2%}  max_dd={max_dd:.2%}  "
          f"MPPM(g10)={mppm_gamma10(daily):+.3f}")


def main() -> int:
    range_ = sys.argv[1] if len(sys.argv) > 1 else "2y"
    data: dict[str, dict[int, float]] = {}
    for sym in UNIVERSE:
        ts, cl = closes(sym, range_)
        data[sym] = dict(zip(ts, cl))
    days = sorted(set.intersection(*(set(data[s]) for s in UNIVERSE)))
    series = {s: [data[s][d] for d in days] for s in UNIVERSE}
    print(f"{len(days)} trading days, {len(UNIVERSE)} symbols, range={range_}")

    strat: list[float] = []
    prev_w: dict[str, float] = {}
    for i in range(45, len(days) - 1):
        rows = []
        for sym in UNIVERSE:
            c = series[sym][: i + 1]
            rets = [c[j] / c[j - 1] - 1.0 for j in range(1, len(c))]
            vol = statistics.pstdev(rets[-20:]) or 1e-4
            mom20, mom5 = c[-1] / c[-21] - 1.0, c[-1] / c[-6] - 1.0
            s = 0.60 * mom20 / (vol * math.sqrt(20)) + 0.25 * mom5 / (vol * math.sqrt(5))
            s += 0.3 if c[-1] > sum(c[-20:]) / 20.0 else -0.3
            if mom5 > 0.06:
                s -= (mom5 - 0.06) * 8.0
            rows.append((sym, s, vol, mom20))
        spy_mom = next(r[3] for r in rows if r[0] == "SPY")
        if spy_mom > 0:
            gross = 0.55
        else:
            gross = 0.20
            rows = [r for r in rows if r[0] in DEFENSIVE or r[0] == "SPY"]
        rows.sort(key=lambda r: r[1], reverse=True)
        picks = rows[:TOP_N]
        inv = {r[0]: 1.0 / max(r[2], 0.004) for r in picks}
        tot = sum(inv.values())
        w = {s: min(MAX_NAME, gross * v / tot) for s, v in inv.items()}
        turnover = sum(abs(w.get(s, 0.0) - prev_w.get(s, 0.0))
                       for s in set(w) | set(prev_w))
        day_ret = sum(wt * (series[s][i + 1] / series[s][i] - 1.0) for s, wt in w.items())
        strat.append(day_ret - COST * turnover)
        prev_w = w

    spy = [series["SPY"][i + 1] / series["SPY"][i] - 1.0 for i in range(45, len(days) - 1)]
    report("strategy", strat)
    report("SPY 100%", spy)
    report("SPY 40%", [0.4 * r for r in spy])
    # Race-length reality check: distribution of 5-day MPPM for the strategy.
    five = [mppm_gamma10(strat[i:i + 5]) for i in range(0, len(strat) - 5, 5)]
    five.sort()
    print(f"5-day MPPM(g10): median={five[len(five)//2]:+.2f}  "
          f"p75={five[3*len(five)//4]:+.2f}  p90={five[9*len(five)//10]:+.2f}  "
          f"share>0={sum(1 for x in five if x > 0)/len(five):.0%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
