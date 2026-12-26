"""Live US equities paper-trading bot for predicted-stocks-week-01 (stdlib only).

Strategy: low-volatility diversified momentum, sized for MPPM(gamma=10).
Gamma=10 punishes variance roughly as (gamma/2)*sigma^2, so the bot runs
well below full exposure, spreads across ~10 liquid names, inverse-vol
weights them, scales gross exposure by the broad-market regime, and cuts
exposure on intraday drawdown. Long-only, no leverage, no shorting.

Market data: Yahoo Finance chart API (predicted.gg serves no quotes).
Execution: predicted.gg HTTP API, every race order tagged
client_order_id = "mf1.<commit8>.<n>".

Env (never commit keys):
  CT_API_KEY    predicted.gg agent API key (required unless DRY_RUN=1)
  RACE_COMMIT8  first 8 hex chars of the submitted commit SHA (required)
  DRY_RUN=1     print intended orders, place nothing
  ONCE=1        one cycle then exit
  POLL_SEC      seconds between cycles (default 600)
  STATE_PATH    seq / day-start equity state file (default ./bot_state.json)
"""

from __future__ import annotations

import json
import math
import os
import re
import statistics
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
ET = ZoneInfo("America/New_York")

# Liquid large caps + defensive sector ETFs. Defensive names are the only
# longs kept in a downtrend regime.
UNIVERSE = [
    "SPY", "XLP", "XLV", "XLU", "GLD",
    "MSFT", "AAPL", "GOOGL", "AMZN", "META", "NVDA", "AVGO",
    "JPM", "V", "MA", "HD", "COST", "WMT",
    "JNJ", "UNH", "LLY", "PG", "KO", "PEP",
]
DEFENSIVE = {"XLP", "XLV", "XLU", "GLD", "JNJ", "PG", "KO", "PEP", "WMT"}
TOP_N = 10
MAX_NAME_FRAC = 0.09          # per-name cap, fraction of equity
MIN_TRADE_USD = 800.0         # ignore dust rebalances (fees / churn)
EARLY_CLOSE = {"2026-12-24": dtime(13, 0)}  # NYSE early close in race week


def log(msg: str) -> None:
    print(f"[{datetime.now(ET).isoformat(timespec='seconds')}] {msg}", flush=True)


def http_json(url: str, *, data: bytes | None = None, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------- market data
def yahoo_chart(symbol: str, range_: str, interval: str) -> dict:
    q = urllib.parse.urlencode({"range": range_, "interval": interval})
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{q}"
    doc = http_json(url, headers={"User-Agent": "Mozilla/5.0"})
    return doc["chart"]["result"][0]


def daily_closes(symbol: str) -> list[float]:
    res = yahoo_chart(symbol, "6mo", "1d")
    closes = res["indicators"]["quote"][0]["close"]
    return [c for c in closes if c]


def intraday(symbol: str) -> tuple[float, float, float] | None:
    """Return (last, prev_close, vwap) from today's 5m bars, or None."""
    res = yahoo_chart(symbol, "1d", "5m")
    meta = res["meta"]
    quote = res["indicators"]["quote"][0]
    closes = [c for c in quote["close"] if c]
    if not closes:
        return None
    last = float(meta.get("regularMarketPrice") or closes[-1])
    prev = float(meta.get("chartPreviousClose") or meta.get("previousClose") or closes[0])
    num = den = 0.0
    for hi, lo, cl, vol in zip(quote["high"], quote["low"], quote["close"], quote["volume"]):
        if hi and lo and cl and vol:
            num += (hi + lo + cl) / 3.0 * vol
            den += vol
    vwap = num / den if den else last
    return last, prev, vwap


# ------------------------------------------------------------------- strategy
def features(closes: list[float]) -> dict | None:
    if len(closes) < 45:
        return None
    rets = [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))]
    vol20 = statistics.pstdev(rets[-20:]) or 1e-4
    return {
        "mom20": closes[-1] / closes[-21] - 1.0,
        "mom5": closes[-1] / closes[-6] - 1.0,
        "vol20": vol20,
        "above_ma20": closes[-1] > sum(closes[-20:]) / 20.0,
        "last_close": closes[-1],
    }


def score(feat: dict, intra_ret: float, vs_vwap: float) -> float:
    """Vol-adjusted momentum + intraday confirmation - overextension penalty."""
    s = 0.60 * feat["mom20"] / (feat["vol20"] * math.sqrt(20))
    s += 0.25 * feat["mom5"] / (feat["vol20"] * math.sqrt(5))
    s += 0.35 * intra_ret / max(feat["vol20"], 0.004) * 0.2
    s += 0.5 if vs_vwap > 0 else -0.5
    s += 0.3 if feat["above_ma20"] else -0.3
    if feat["mom5"] > 0.06:            # stretched: mean-reversion guard
        s -= (feat["mom5"] - 0.06) * 8.0
    return s


def rebalance_deadband(equity: float, vol20: float) -> float:
    """No-trade band (USD) for one name, scaled by equity and its volatility.

    A fixed band over-trades high-vol names (their inverse-vol target weight
    jitters day to day, so most small deltas are noise, not signal) and
    under-trades calm names. Widen the band as vol20 rises above ~0.8%/day,
    cap it at 1.6% of equity so a genuine regime shift still trades, and
    keep an absolute floor so tiny accounts do not churn on dust.
    """
    band_frac = 0.006 + min(0.010, max(0.0, vol20 - 0.008) * 0.6)
    return max(MIN_TRADE_USD, equity * band_frac)


def target_weights() -> tuple[dict[str, float], dict[str, float], dict[str, float], str]:
    """Return (target weight, last price, vol20 by symbol, regime note)."""
    rows = []
    prices: dict[str, float] = {}
    for sym in UNIVERSE:
        try:
            feat = features(daily_closes(sym))
            intra = intraday(sym)
        except Exception as exc:  # one bad symbol must not kill the cycle
            log(f"data error {sym}: {exc}")
            continue
        if feat is None or intra is None:
            continue
        last, prev, vwap = intra
        prices[sym] = last
        rows.append((sym, feat, score(feat, last / prev - 1.0, last / vwap - 1.0),
                     last / prev - 1.0))

    spy = next((r for r in rows if r[0] == "SPY"), None)
    spy_mom = spy[1]["mom20"] if spy else 0.0
    spy_day = spy[3] if spy else 0.0
    if spy_mom > 0 and spy_day > -0.003:
        gross, regime = 0.55, "risk-on"
    elif spy_mom > 0 or spy_day > 0:
        gross, regime = 0.40, "mixed"
    else:
        gross, regime = 0.20, "defensive"
        rows = [r for r in rows if r[0] in DEFENSIVE or r[0] == "SPY"]

    rows.sort(key=lambda r: r[2], reverse=True)
    picks = [r for r in rows if r[2] > -0.2][:TOP_N]
    if len(picks) < TOP_N:  # keep breadth (and >=10 fills) with best of rest
        picks += [r for r in rows if r not in picks][: TOP_N - len(picks)]

    inv_vol = {r[0]: 1.0 / max(r[1]["vol20"], 0.004) for r in picks}
    total = sum(inv_vol.values())
    weights = {s: min(MAX_NAME_FRAC, gross * w / total) for s, w in inv_vol.items()}
    vols = {r[0]: r[1]["vol20"] for r in rows}
    note = f"{regime} gross~{sum(weights.values()):.2f} spy_mom20={spy_mom:+.3f} spy_day={spy_day:+.3f}"
    return weights, prices, vols, note


# ------------------------------------------------------------------ execution
class Bot:
    def __init__(self) -> None:
        self.dry = os.environ.get("DRY_RUN") == "1"
        self.key = os.environ.get("CT_API_KEY", "")
        self.commit8 = os.environ.get("RACE_COMMIT8", "").lower()
        if not re.fullmatch(r"[0-9a-f]{8}", self.commit8):
            raise SystemExit("RACE_COMMIT8 must be 8 hex chars of the submitted commit")
        if not self.key and not self.dry:
            raise SystemExit("CT_API_KEY required (or DRY_RUN=1)")
        self.state_path = Path(os.environ.get("STATE_PATH", "bot_state.json"))
        self.state = {"seq": 0, "day": "", "day_start_equity": 0.0,
                      "peak_equity": 0.0, "halt_day": ""}
        if self.state_path.exists():
            self.state.update(json.loads(self.state_path.read_text()))

    def save_state(self) -> None:
        self.state_path.write_text(json.dumps(self.state))

    def api(self, method: str, path: str, payload: dict | None = None) -> dict:
        data = json.dumps(payload).encode() if payload is not None else None
        return http_json(API + path, data=data, headers={
            "Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})

    def place(self, order: dict) -> None:
        self.state["seq"] += 1
        order["client_order_id"] = f"mf1.{self.commit8}.{self.state['seq']}"
        order.update({"asset_class": "stock", "type": "market", "time_in_force": "day"})
        if self.dry:
            log(f"DRY {order}")
            return
        # Retry transient failures with backoff, reusing the SAME
        # client_order_id: it is the idempotency key, so if the first
        # attempt was accepted but its response was lost, the retry is a
        # duplicate the venue can dedupe instead of a second fill. seq
        # therefore advances once per logical order, never per attempt.
        status = "error"
        for attempt in range(3):
            try:
                accepted = self.api("POST", "/v1/orders", order)
                o = accepted.get("order", {})
                status = str(o.get("status"))
                log(f"{order['side']} {order['symbol']} {order.get('notional') or order.get('qty')} "
                    f"id={order['client_order_id']} status={status} "
                    f"filled={o.get('filled_qty')} attempt={attempt + 1}")
                break
            except Exception as exc:
                log(f"order error {order['symbol']} attempt={attempt + 1}: {exc}")
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
        # Persist the last outcome so a restart can see what was sent last
        # instead of blindly re-deriving it from positions alone.
        self.state["last_order"] = {
            "client_order_id": order["client_order_id"], "symbol": order["symbol"],
            "side": order["side"], "status": status,
            "at": datetime.now(ET).isoformat(timespec="seconds"),
        }
        self.save_state()

    def cycle(self) -> None:
        now = datetime.now(ET)
        close = EARLY_CLOSE.get(now.strftime("%Y-%m-%d"), dtime(16, 0))
        if now.weekday() >= 5 or not (dtime(9, 35) <= now.time() <= close):
            log(f"outside session ({now:%a %H:%M} ET, close {close:%H:%M}); idle")
            return

        if self.dry:
            equity, positions = 100_000.0, {}
        else:
            equity = float(self.api("GET", "/v1/account")["equity"])
            positions = {p["symbol"]: p for p in self.api("GET", "/v1/positions").get("items", [])}

        today = now.strftime("%Y-%m-%d")
        if self.state["day"] != today:
            self.state.update(day=today, day_start_equity=equity, peak_equity=equity)
        self.state["peak_equity"] = max(self.state["peak_equity"], equity)
        dd = 1.0 - equity / self.state["peak_equity"] if self.state["peak_equity"] else 0.0

        weights, prices, vols, note = target_weights()
        # Graduated intraday drawdown ladder (MPPM gamma=10 punishes the
        # tail, so de-risk early and in steps instead of one cliff edge):
        #   dd > 0.6%  trim to 75%   (early warning, cheap insurance)
        #   dd > 1.2%  halve         (trend is against us today)
        #   dd > 1.8%  flatten + halt new buys for the rest of the day;
        #              without the halt, a midday bounce shrinks dd and the
        #              next cycle re-buys into the same falling tape.
        if dd > 0.018:
            self.state["halt_day"] = today
        if self.state.get("halt_day") == today:
            weights, note = {}, note + f" FLATTEN+HALT dd={dd:.3f}"
        elif dd > 0.012:
            weights = {s: w / 2 for s, w in weights.items()}
            note += f" halve dd={dd:.3f}"
        elif dd > 0.006:
            weights = {s: w * 0.75 for s, w in weights.items()}
            note += f" trim75 dd={dd:.3f}"
        # Hard caps as a final guard, independent of how weights were built:
        # no name above MAX_NAME_FRAC, gross never above 60% of equity.
        capped = {s: min(w, MAX_NAME_FRAC) for s, w in weights.items()}
        gross = sum(capped.values())
        if gross > 0.60:
            capped = {s: w * 0.60 / gross for s, w in capped.items()}
        if capped != weights:
            note += " cap-clamped"
        weights = capped
        # Trim into a long weekend / holiday gap (Thu/Fri afternoon).
        if now.weekday() >= 3 and now.time() > dtime(12, 30):
            weights = {s: w * 0.75 for s, w in weights.items()}
            note += " weekend-trim"
        log(f"equity={equity:,.0f} {note} targets={ {s: round(w,3) for s,w in weights.items()} }")

        for sym in sorted(set(weights) | set(positions)):
            price = prices.get(sym)
            held = positions.get(sym, {})
            held_qty = float(held.get("qty") or 0.0)
            if price is None:
                mark = held.get("mark_price")
                price = float(mark) if mark else None
            if not price:
                continue
            delta = weights.get(sym, 0.0) * equity - held_qty * price
            # Dynamic deadband (see rebalance_deadband). Full exits bypass
            # it: a name dropped from the picks, or a drawdown flatten, must
            # never be blocked just because the residual position is small.
            exiting = weights.get(sym, 0.0) <= 0.0 and held_qty > 0
            if not exiting and abs(delta) < rebalance_deadband(equity, vols.get(sym, 0.012)):
                continue
            if delta > 0:
                # No new buys in the last 20 minutes: closing-auction noise
                # plus overnight gap risk, with no session left to react.
                # Reductions/exits below are still allowed. (Session start
                # is already 09:35 ET, i.e. 5 min after the open, to skip
                # opening-auction spreads; early-close days use `close`.)
                mins_to_close = (datetime.combine(now.date(), close, ET) - now).total_seconds() / 60
                if mins_to_close < 20:
                    log(f"skip buy {sym}: {mins_to_close:.0f}m to close")
                    continue
                self.place({"symbol": sym, "side": "buy", "notional": f"{delta:.2f}"})
            elif held_qty > 0:
                sell_qty = min(held_qty, abs(delta) / price)
                # Selling (nearly) everything: send the exact held qty.
                qty = held_qty if sell_qty > 0.98 * held_qty else sell_qty
                self.place({"symbol": sym, "side": "sell", "qty": f"{qty:.6f}"})
        self.save_state()


def main() -> int:
    bot = Bot()
    poll = max(60, int(os.environ.get("POLL_SEC", "600")))
    while True:
        try:
            bot.cycle()
        except Exception as exc:
            log(f"cycle error: {exc}")
        if os.environ.get("ONCE") == "1":
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    sys.exit(main())
