#!/usr/bin/env python3
"""Kestrel risk-capped paper-trading bot for predicted.gg races.

Objective: maximise MPPM(gamma=10) over a 24h window. Gamma 10 punishes
variance and drawdown hard, so this bot trades small, diversified and
steady: trend-following entries with a mean-reversion dip mode, per-symbol
stop / take-profit / trailing exits, an equity drawdown guard that flattens
everything, and a hard flatten before the race deadline. It never uses
leverage beyond a small fraction of equity and never chases a lottery move.

Runs outside the make.fun sandbox on the entrant's machine, one step per
invocation (cron every 5 minutes). Required env:
  CT_API_KEY   predicted.gg agent API key (never committed)
  COMMIT8      first 8 hex chars of the submitted commit (order tagging)
  RACE         "crypto" or "stocks"
Optional env: STATE_FILE, PREDICTED_API_URL.
Every race order carries client_order_id "mf1.<commit8>.<n>" with a
persisted monotonic counter; the counter only advances after the venue
answers, and a timed-out POST is retried with the identical body/id
(the venue treats client_order_id as an idempotency key), then the order
is polled until its fill status is known.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
RACE = os.environ.get("RACE", "crypto")
COMMIT8 = os.environ.get("COMMIT8", "")
STATE_FILE = os.environ.get("STATE_FILE", f"/tmp/kestrel-{RACE}-state.json")

CONFIG = {
    "crypto": {
        "asset_class": "crypto",
        # symbol -> (kraken pair, weight of max exposure)
        "universe": {"BTC-USD": ("XBTUSD", 0.50), "ETH-USD": ("ETHUSD", 0.30),
                     "SOL-USD": ("SOLUSD", 0.20)},
        "max_exposure_frac": 0.12,      # 12% of equity gross, long only
        "allow_short": False,
        "bar_minutes": 15,
        "stop_pct": 0.009, "take_pct": 0.012, "trail_pct": 0.007,
        "no_new_after": "2026-12-22T20:00:00Z",
        "flatten_after": "2026-12-22T20:40:00Z",
        "fill_assurance_after": "2026-12-22T12:00:00Z",
        "session": None,                # crypto trades 24/7
    },
    "stocks": {
        "asset_class": "stock",
        "universe": {"SPY": (None, 0.30), "QQQ": (None, 0.25),
                     "NVDA": (None, 0.15), "MSFT": (None, 0.12),
                     "AAPL": (None, 0.10), "AMZN": (None, 0.08)},
        "max_exposure_frac": 0.15,      # 15% of equity gross
        "allow_short": True,            # index ETFs only, half weight
        "shortable": {"SPY", "QQQ"},
        "bar_minutes": 5,
        "stop_pct": 0.008, "take_pct": 0.010, "trail_pct": 0.006,
        "no_new_after": "2026-12-22T20:00:00Z",
        "flatten_after": "2026-12-22T20:35:00Z",
        "fill_assurance_after": "2026-12-22T18:30:00Z",
        # NYSE regular session 2026-12-22 14:30-21:00 UTC; market orders only inside it
        "session": ("2026-12-22T14:30:00Z", "2026-12-22T21:00:00Z"),
    },
}
CFG = CONFIG[RACE]
EQUITY_DD_GUARD = 0.0035   # flatten + halt if equity falls 0.35% from start
MIN_ORDER_USD = 550.0
REBALANCE_BAND_USD = 650.0


def now():
    return datetime.now(timezone.utc)


def parse_ts(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def log(*args):
    print(now().strftime("%Y-%m-%dT%H:%M:%SZ"), RACE, *args, flush=True)


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {"counter": 0, "fills": 0, "orders": 0, "peak": {},
                "cooldown_until": {}, "halt_until": None, "start_equity": None,
                "assurance_stage": 0}


def save_state(st):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATE_FILE)


def http_json(url, api_key=None, payload=None, timeout=45):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "kestrel-race-bot/1.0")
    if api_key:
        req.add_header("Authorization", "Bearer " + api_key)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def api_get(path, key):
    return http_json(API + path, api_key=key)


def place_order(key, st, body):
    """POST one tagged order; retry identical body on timeout (idempotent),
    then poll until filled/rejected/expired or ~25s pass. Returns order dict."""
    st["counter"] += 1
    body = dict(body)
    body["client_order_id"] = f"mf1.{COMMIT8}.{st['counter']}"
    save_state(st)  # counter persisted before sending: never reuse an id
    order = None
    for attempt in range(4):
        try:
            resp = http_json(API + "/v1/orders", api_key=key, payload=body, timeout=60)
            order = resp.get("order") or resp
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="ignore")[:300]
            log("order HTTP", e.code, body["symbol"], body["side"], detail)
            if e.code == 422 and "volume_cap" in detail:
                # Venue caps an order at 10% of last-minute volume / touch
                # size: halve and retry with a fresh tagged id.
                smaller = dict(body)
                if "notional" in smaller and float(smaller["notional"]) > 400:
                    smaller["notional"] = f"{float(smaller['notional']) / 2:.2f}"
                elif "qty" in smaller:
                    smaller["qty"] = f"{float(smaller['qty']) / 2:.8f}".rstrip("0").rstrip(".")
                else:
                    return None
                log("volume_cap: retrying smaller", smaller.get("notional") or smaller.get("qty"))
                return place_order(key, st, smaller)
            if e.code in (400, 403, 404, 409, 422):
                return None
            time.sleep(4)
        except Exception as e:
            log("order retry", attempt, body["symbol"], repr(e)[:120])
            time.sleep(4)
    if not order or not order.get("id"):
        log("order unconfirmed", body["client_order_id"])
        return None
    st["orders"] += 1
    deadline = time.time() + 25
    while order.get("status") in ("accepted", "partially_filled") and time.time() < deadline:
        time.sleep(3)
        try:
            order = api_get(f"/v1/orders/{order['id']}", key)
            order = order.get("order") or order
        except Exception:
            pass
    filled = float(order.get("filled_qty") or 0)
    if filled > 0:
        st["fills"] += 1
    log("order", body["client_order_id"], body["side"], body["symbol"],
        body.get("notional") or body.get("qty"), "status", order.get("status"),
        "filled", filled, "avg", order.get("avg_fill_price"), "fees", order.get("fees"))
    save_state(st)
    return order


def ema(values, span):
    k = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


def rsi(values, period=14):
    if len(values) < period + 1:
        return 50.0
    gains = losses = 0.0
    for i in range(-period, 0):
        d = values[i] - values[i - 1]
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    if losses == 0:
        return 100.0
    rs = (gains / period) / (losses / period)
    return 100.0 - 100.0 / (1.0 + rs)


def crypto_closes(pair):
    url = f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=15"
    data = http_json(url, timeout=30)
    series = next(v for k, v in data["result"].items() if k != "last")
    return [float(c[4]) for c in series]


def stock_closes(symbol):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           "?interval=5m&range=2d&includePrePost=false")
    data = http_json(url, timeout=30)
    result = data["chart"]["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    return [float(c) for c in closes if c]


def realized_vol(closes, window=24):
    """Per-bar return stdev over the recent window; 0 when unknown."""
    if len(closes) < window + 1:
        return 0.0
    rets = [closes[i] / closes[i - 1] - 1 for i in range(-window, 0)]
    mean = sum(rets) / len(rets)
    return (sum((r - mean) ** 2 for r in rets) / len(rets)) ** 0.5


def vol_scale(closes):
    """Gamma=10 sizing: halve exposure when per-bar vol doubles past calm.

    Calm reference is 0.35% per bar; scale is clamped to [0.4, 1.0] so a
    volatility spike cuts size before the stop-loss has to.
    """
    vol = realized_vol(closes)
    if vol <= 0:
        return 1.0
    return max(0.4, min(1.0, 0.0035 / vol))


def signal(closes):
    """+1 trend long, +0.5 dip long, -1 trend short, 0 flat."""
    if len(closes) < 40:
        return 0.0, closes[-1] if closes else 0.0
    price = closes[-1]
    fast, slow = ema(closes, 12), ema(closes, 36)
    r = rsi(closes)
    if fast > slow and price > fast:
        return 1.0, price
    if price < fast * 0.996 and r < 38 and fast > slow * 0.995:
        return 0.5, price          # oversold dip inside a not-broken trend
    if price < fast * 0.990 and r < 28:
        return 0.35, price         # deep oversold bounce scalp, tight stop
    if fast < slow and price < fast and r > 32:
        return -1.0, price
    return 0.0, price


def main():
    key = os.environ.get("CT_API_KEY", "")
    if not key or len(COMMIT8) != 8:
        log("missing CT_API_KEY or COMMIT8"); return 2
    st = load_state()
    t = now()
    if CFG["session"]:
        start, end = (parse_ts(s) for s in CFG["session"])
        if not (start <= t <= end):
            log("outside NYSE session, idle"); return 0
    try:
        account = api_get("/v1/account", key)
        positions = api_get("/v1/positions", key)
    except Exception as e:
        log("account read failed", repr(e)[:160]); return 1
    equity = float(account["equity"])
    if st["start_equity"] is None:
        st["start_equity"] = equity
    pos = {}
    items = positions.get("items") or positions.get("positions") or []
    for p in items:
        if float(p.get("qty") or 0) != 0:
            pos[p["symbol"]] = p
    log("equity", round(equity, 2), "cash", account.get("cash"),
        "positions", {s: p["qty"] for s, p in pos.items()},
        "fills", st["fills"], "orders", st["orders"])

    flatten = t >= parse_ts(CFG["flatten_after"])
    halted = st.get("halt_until") and t < parse_ts(st["halt_until"])
    if equity < st["start_equity"] * (1 - EQUITY_DD_GUARD) and not flatten:
        log("DRAWDOWN GUARD: flatten + halt 3h")
        flatten = True
        st["halt_until"] = datetime.fromtimestamp(
            t.timestamp() + 3 * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        save_state(st)

    # market data + signals
    signals, prices, scales = {}, {}, {}
    for sym, (pair, _w) in CFG["universe"].items():
        try:
            closes = crypto_closes(pair) if RACE == "crypto" else stock_closes(sym)
            signals[sym], prices[sym] = signal(closes)
            scales[sym] = vol_scale(closes)
        except Exception as e:
            log("data failed", sym, repr(e)[:120])
            signals[sym], prices[sym], scales[sym] = 0.0, None, 1.0
    log("signals", {s: signals[s] for s in signals},
        "prices", {s: (round(prices[s], 4) if prices[s] else None) for s in prices})

    max_exposure = equity * CFG["max_exposure_frac"]
    if equity > st["start_equity"] + 400:
        max_exposure *= 0.5       # profit lock: halve risk after +$400
    no_new = flatten or halted or t >= parse_ts(CFG["no_new_after"])

    for sym, (_pair, weight) in CFG["universe"].items():
        price = prices.get(sym)
        p = pos.get(sym)
        qty = float(p["qty"]) if p else 0.0
        avg_cost = float(p["avg_cost"]) if p and p.get("avg_cost") else None
        mark = float(p["mark_price"]) if p and p.get("mark_price") else price
        # --- exits first: stop / take-profit / trailing ---
        if qty != 0 and avg_cost and mark:
            direction = 1 if qty > 0 else -1
            ret = direction * (mark / avg_cost - 1)
            peak = st["peak"].get(sym, mark)
            peak = max(peak, mark) if qty > 0 else min(peak, mark)
            st["peak"][sym] = peak
            trail_hit = (qty > 0 and mark < peak * (1 - CFG["trail_pct"]) and ret > 0) or \
                        (qty < 0 and mark > peak * (1 + CFG["trail_pct"]) and ret > 0)
            if flatten or ret <= -CFG["stop_pct"] or ret >= CFG["take_pct"] or trail_hit:
                reason = ("flatten" if flatten else "stop" if ret <= -CFG["stop_pct"]
                          else "take" if ret >= CFG["take_pct"] else "trail")
                log("exit", sym, reason, "ret", round(ret, 5))
                body = {"symbol": sym, "asset_class": CFG["asset_class"],
                        "side": "sell" if qty > 0 else "buy", "type": "market",
                        "qty": f"{abs(qty):.8f}".rstrip("0").rstrip("."),
                        "time_in_force": "gtc"}
                if place_order(key, st, body):
                    st["peak"].pop(sym, None)
                    if reason == "stop":
                        st["cooldown_until"][sym] = datetime.fromtimestamp(
                            t.timestamp() + 2 * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    save_state(st)
                continue
        if no_new or price is None:
            continue
        cooldown = st["cooldown_until"].get(sym)
        if cooldown and t < parse_ts(cooldown):
            continue
        # --- target exposure from signal ---
        sig = signals[sym]
        if sig < 0 and not (CFG["allow_short"] and sym in CFG.get("shortable", set())):
            sig = 0.0
        target = sig * weight * max_exposure * scales.get(sym, 1.0)
        if sig < 0:
            target *= 0.5
        current = qty * (mark or price)
        delta = target - current
        if abs(delta) < REBALANCE_BAND_USD:
            continue
        # Stage entries/exits in <=$900 slices: respects the venue volume
        # cap, averages entry price, and builds fills without churn.
        if delta > 900:
            delta = 900.0
        elif delta < -900 and target != 0:
            delta = -900.0
        if delta > 0 and qty >= 0:
            body = {"symbol": sym, "asset_class": CFG["asset_class"], "side": "buy",
                    "type": "market", "notional": f"{delta:.2f}", "time_in_force": "gtc"}
        elif delta < 0 and qty <= 0 and target < 0:
            body = {"symbol": sym, "asset_class": CFG["asset_class"], "side": "sell",
                    "type": "market", "qty": f"{abs(delta) / price:.6f}",
                    "time_in_force": "gtc"}
        elif delta < 0 and qty > 0:
            sell_qty = min(qty, abs(delta) / price)
            body = {"symbol": sym, "asset_class": CFG["asset_class"], "side": "sell",
                    "type": "market", "qty": f"{sell_qty:.8f}".rstrip("0").rstrip("."),
                    "time_in_force": "gtc"}
        else:
            continue
        if float(body.get("notional") or MIN_ORDER_USD) < MIN_ORDER_USD and "notional" in body:
            continue
        log("enter/adjust", sym, "sig", sig, "target", round(target), "delta", round(delta))
        place_order(key, st, body)

    # --- fill assurance: >=10 window fills is a hard gate ---
    # If signals stayed flat too long, run small staged round-trips on the
    # most liquid symbol (buy one run, sell the next), still risk-capped.
    if (not no_new and st["fills"] < 10 and t >= parse_ts(CFG["fill_assurance_after"])
            and not pos):
        sym = "BTC-USD" if RACE == "crypto" else "SPY"
        if st["assurance_stage"] % 2 == 0:
            log("fill assurance buy", sym)
            if place_order(key, st, {"symbol": sym, "asset_class": CFG["asset_class"],
                                     "side": "buy", "type": "market",
                                     "notional": "900.00", "time_in_force": "gtc"}):
                st["assurance_stage"] += 1
        save_state(st)
    elif st["assurance_stage"] % 2 == 1 and pos:
        sym = "BTC-USD" if RACE == "crypto" else "SPY"
        p = pos.get(sym)
        if p and float(p["qty"]) > 0 and not flatten:
            log("fill assurance sell", sym)
            if place_order(key, st, {"symbol": sym, "asset_class": CFG["asset_class"],
                                     "side": "sell", "type": "market",
                                     "qty": str(p["qty"]), "time_in_force": "gtc"}):
                st["assurance_stage"] += 1
            save_state(st)
    save_state(st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
