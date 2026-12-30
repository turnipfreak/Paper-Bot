"""
GRID TEST - FAKE MONEY ONLY. Never connects to an exchange or places real orders.

This copies the "buy the dip, sell the bounce" ladder you can run by hand on
Revolut X with limit orders:

  - It starts at today's price and sets a few BUY rungs below it, each one
    spacing_pct lower than the last (e.g. 2.5% apart).
  - When the price drops to a rung, that rung buys a fixed slice of the coin's cash.
  - Each rung that bought then waits to SELL one rung higher (spacing_pct above
    what it paid). When it sells, the profit is banked and the rung is ready to buy again.
  - Safety: if the price falls stop_loss_pct below the lowest rung, it sells
    everything and rests for cooldown_days, then starts a fresh ladder.
  - If the price runs away upwards while it holds nothing, it moves the ladder up.
  - Pause: while the price is below its average of the last pause_below_days days,
    it buys nothing new (rungs already holding still sell, and the safety stop still works).

It reads hourly price bars (high and low, not just the last price), so a dip
that happened between runs still counts - like a real limit order waiting
on the exchange. To stay honest, a rung can't buy and sell in the same hour.

Settings live in the `grid:` section of config.yaml.
Results: state/grid.json (live test) and state/grid_backtest.json (past replay).
Run by hand: python grid.py            (one live step)
             python grid.py --backtest (replay the past months)
"""
import sys
from datetime import timedelta

import numpy as np
import pandas as pd

import tradebot as tb
from tradebot import iso, load_json, now_utc, parse_iso, save_json

BAR = timedelta(hours=1)
BACKTEST_DAYS = 180               # how far back the replay goes (Yahoo keeps ~2 years of hourly bars)
BACKTEST_SPACINGS = [1.5, 2.5, 4.0]
REFRESH_BACKTEST_DAYS = 7         # re-run the replay automatically once a week
MAX_TRADES_KEPT = 1000
MAX_EQUITY_KEPT = 5000


# ---------------------------------------------------------------- settings
def settings(cfg):
    g = cfg.get("grid") or {}
    if not g.get("enabled"):
        return None
    base = {
        "maker_fee_pct": float(g.get("maker_fee_pct", 0)),
        "spacing_pct": float(g.get("spacing_pct", 2.5)),
        "levels": int(g.get("levels", 4)),
        "stop_loss_pct": g.get("stop_loss_pct", 8),
        "cooldown_days": float(g.get("cooldown_days", 3)),
        "recentre_after_pct": g.get("recentre_after_pct", 5),
        "pause_below_days": g.get("pause_below_days"),
    }
    coins, seen = [], set()
    for c in g.get("coins") or []:
        s = dict(base)
        for k in base:                      # a coin can override any setting
            if k in c:
                s[k] = c[k]
        # same number handling for coin-level settings as for the shared ones
        s["maker_fee_pct"] = float(s["maker_fee_pct"])
        s["spacing_pct"] = float(s["spacing_pct"])
        s["levels"] = int(float(s["levels"]))
        s["cooldown_days"] = float(s["cooldown_days"])
        for k in ("stop_loss_pct", "recentre_after_pct", "pause_below_days"):
            s[k] = None if s[k] is None else float(s[k])
        s.update(id=str(c["id"]), name=c.get("name", c["id"]), ticker=c["ticker"],
                 cash_eur=float(c.get("cash_eur", 100)))
        if s["levels"] < 1 or s["spacing_pct"] <= 0:
            raise ValueError(f"config.yaml grid: {s['id']} needs levels of 1 or more and spacing_pct above 0")
        if s["id"] in seen:
            raise ValueError(f"config.yaml grid: two coins share the id '{s['id']}'")
        seen.add(s["id"])
        coins.append(s)
    return coins


def ladder_matches(c, s):
    """Does the saved ladder still match the settings in config.yaml?"""
    rungs = c.get("rungs") or []
    if len(rungs) != s["levels"]:
        return False
    r = rungs[0]
    return abs(r["sell"] / r["buy"] - (1 + s["spacing_pct"] / 100)) < 1e-9


# ---------------------------------------------------------------- prices
def fetch_bars(tickers, period):
    """Hourly bars per ticker: {ticker: DataFrame(High, Low, Close) indexed by bar start (UTC)}."""
    if tb.DEMO:
        return _demo_bars(tickers, period)
    import yfinance as yf
    out = {}
    for t in tickers:                       # one at a time - yfinance's parallel mode drops tickers
        for attempt in range(3):
            try:
                df = yf.download(t, period=period, interval="1h", auto_adjust=True,
                                 progress=False, threads=False)
            except Exception:
                df = None
            if df is not None and not df.empty:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                df = df[["High", "Low", "Close"]].dropna()
                idx = pd.DatetimeIndex(df.index)
                df.index = idx.tz_convert("UTC") if idx.tz is not None else idx.tz_localize("UTC")
                df = df[~df.index.duplicated(keep="last")].sort_index()
                if not df.empty:
                    out[t] = df
                    break
            import time
            time.sleep(3)
        if t not in out:
            print(f"!! grid: Yahoo Finance gave no hourly prices for {t} - check the ticker in config.yaml")
    return out


def _demo_bars(tickers, period):
    hours = int(period.rstrip("d")) * 24 if period.endswith("d") else 120
    end = pd.Timestamp(now_utc()).floor("h") - pd.Timedelta(hours=1)
    idx = pd.date_range(end=end, periods=hours, freq="h", tz="UTC")
    out = {}
    for t in tickers:
        rng = np.random.default_rng(abs(hash(t)) % (2 ** 32))
        start = 40.0 if "LTC" in t else 1500.0
        close = start * np.exp(np.cumsum(rng.normal(0, 0.008, hours)))
        wig = np.abs(rng.normal(0, 0.004, hours))
        out[t] = pd.DataFrame({"High": close * (1 + wig), "Low": close * (1 - wig), "Close": close}, index=idx)
    return out


# ---------------------------------------------------------------- the ladder
def new_coin(s, price, when):
    c = {"id": s["id"], "name": s["name"], "ticker": s["ticker"],
         "start_cash": s["cash_eur"], "cash": s["cash_eur"], "start_price": price,
         "started": when, "last_bar": None, "stopped_until": None,
         "round_trips": 0, "profit_eur": 0.0, "stops": 0, "fees_eur": 0.0}
    set_ladder(c, s, price)
    return c


def set_ladder(c, s, centre):
    """Fresh set of buy rungs below `centre`. Only called when the coin holds nothing,
    so all cash is free and is shared out equally between the rungs."""
    sp = s["spacing_pct"] / 100
    c["centre"] = centre
    c["slice_eur"] = c["cash"] / s["levels"]
    c["rungs"] = []
    for k in range(1, s["levels"] + 1):
        buy = centre * (1 - sp) ** k
        c["rungs"].append({"buy": buy, "sell": buy * (1 + sp), "units": 0.0, "cost": 0.0})


def holding(c):
    return any(r["units"] > 0 for r in c["rungs"])


def coin_value(c, price):
    return c["cash"] + sum(r["units"] for r in c["rungs"]) * price


def falling(df, s):
    """For each hourly bar: was the price below its recent average BEFORE that bar? (never peeks ahead)"""
    days = s.get("pause_below_days")
    if not days:
        return pd.Series(False, index=df.index)
    n = int(float(days) * 24)
    return (df["Close"] < df["Close"].rolling(n).mean()).shift(1, fill_value=False)


def step(c, s, when, low, high, close, trades, paused=False, prev_close=None):
    """Process one finished hourly bar. Adds any fake trades to `trades`."""
    if s.get("pause_below_days"):
        resuming = c.get("paused") and not paused
        c["paused"] = bool(paused)
        if resuming and prev_close and not holding(c) and not c.get("stopped_until"):
            set_ladder(c, s, prev_close)     # the market has moved on: start from today's price
    fee = s["maker_fee_pct"] / 100
    t = parse_iso(when)

    if c.get("stopped_until"):
        if t < parse_iso(c["stopped_until"]):
            return
        c["stopped_until"] = None
        set_ladder(c, s, close)
        trades.append({"time": when, "coin": c["id"], "side": "RESTART", "price": round(close, 6),
                       "note": f"rest over - new ladder starting from {close:,.2f}"})
        return

    # 1. sells first: only rungs that already held coin before this hour
    just_sold = set()
    for i, r in enumerate(c["rungs"]):
        if r["units"] > 0 and high >= r["sell"]:
            gross = r["units"] * r["sell"]
            f = gross * fee
            pnl = gross - f - r["cost"]
            c["cash"] += gross - f
            c["profit_eur"] += pnl
            c["fees_eur"] += f
            c["round_trips"] += 1
            trades.append({"time": when, "coin": c["id"], "side": "SELL", "price": round(r["sell"], 6),
                           "units": round(r["units"], 8), "value_eur": round(gross, 2),
                           "pnl_eur": round(pnl, 2), "note": f"rung {i + 1} sold one step up"})
            r["units"], r["cost"] = 0.0, 0.0
            just_sold.add(i)

    # 2. buys: empty rungs the price dipped to (not one that sold this same hour)
    for i, r in enumerate(c["rungs"]):
        if paused:
            break                            # price is falling: no new buys
        if r["units"] == 0 and i not in just_sold and low <= r["buy"]:
            amount = min(c["slice_eur"], c["cash"])
            if amount < c["slice_eur"] * 0.99:
                continue                     # not enough cash left for a full slice
            f = amount * fee
            # after a pause the market can already be below the rung: a real order fills at the market
            fill = min(r["buy"], prev_close) if s.get("pause_below_days") and prev_close else r["buy"]
            r["units"] = (amount - f) / fill
            r["cost"] = amount
            c["cash"] -= amount
            c["fees_eur"] += f
            trades.append({"time": when, "coin": c["id"], "side": "BUY", "price": round(fill, 6),
                           "units": round(r["units"], 8), "value_eur": round(amount, 2),
                           "note": f"rung {i + 1} bought the dip"})

    # 3. safety stop: price fell well below the bottom rung
    lowest = min(r["buy"] for r in c["rungs"])
    sl = s.get("stop_loss_pct")
    if sl is not None and holding(c) and close <= lowest * (1 - float(sl) / 100):
        units = sum(r["units"] for r in c["rungs"])
        cost = sum(r["cost"] for r in c["rungs"])
        gross = units * close
        f = gross * fee
        pnl = gross - f - cost
        c["cash"] += gross - f
        c["profit_eur"] += pnl
        c["fees_eur"] += f
        c["stops"] += 1
        for r in c["rungs"]:
            r["units"], r["cost"] = 0.0, 0.0
        c["stopped_until"] = iso(t + timedelta(days=s["cooldown_days"]))
        trades.append({"time": when, "coin": c["id"], "side": "STOP", "price": round(close, 6),
                       "units": round(units, 8), "value_eur": round(gross, 2), "pnl_eur": round(pnl, 2),
                       "note": f"price fell {sl}% below the lowest rung - sold everything, resting "
                               f"{s['cooldown_days']:g} days"})
        return

    # 4. price ran away upwards while holding nothing: move the ladder up
    ra = s.get("recentre_after_pct")
    if ra is not None and not holding(c) and close >= c["centre"] * (1 + float(ra) / 100):
        old = c["centre"]
        set_ladder(c, s, close)
        trades.append({"time": when, "coin": c["id"], "side": "MOVE UP", "price": round(close, 6),
                       "note": f"price rose {ra}%+ above the ladder ({old:,.2f}) while holding nothing - "
                               f"ladder moved up to start from {close:,.2f}"})


def finished_bars(df, after, now):
    """Bars that have fully closed, newer than `after` (iso string or None)."""
    done = df[df.index + pd.Timedelta(BAR) <= pd.Timestamp(now)]
    if after:
        done = done[done.index > pd.Timestamp(parse_iso(after))]
    return done


# ---------------------------------------------------------------- live step
def run(cfg=None, quiet=False):
    cfg = cfg or tb.load_config()
    coins_cfg = settings(cfg)
    if not coins_cfg:
        return None
    now = now_utc()
    stamp = iso(now)
    state = load_json("grid.json", {"coins": {}, "trades": [], "equity": []})
    bars = fetch_bars(sorted({s["ticker"] for s in coins_cfg}), period=f"{int(max([float(s.get('pause_below_days') or 0) for s in coins_cfg]) + 10)}d")
    new_trades = []
    prices = {}
    for s in coins_cfg:
        df = bars.get(s["ticker"])
        if df is None or df.empty:
            continue
        c = state["coins"].get(s["id"])
        if c and c.get("ticker") != s["ticker"]:
            print(f"!! grid: {s['id']} ticker changed in config.yaml - starting that coin again")
            c = None
        if c is None:
            done = finished_bars(df, None, now)
            if done.empty:
                continue
            c = new_coin(s, float(done["Close"].iloc[-1]), stamp)
            c["last_bar"] = iso(done.index[-1].to_pydatetime())
            new_trades.append({"time": stamp, "coin": s["id"], "side": "START", "price": round(c["start_price"], 6),
                               "note": f"fake €{s['cash_eur']:g} ladder started from {c['start_price']:,.2f}"})
            state["coins"][s["id"]] = c
        c["name"] = s["name"]
        # settings changed in config.yaml? apply them as soon as the coin holds nothing
        # (a ladder that is holding coin keeps its old rungs until they've sold)
        if not holding(c) and not c.get("stopped_until") and not ladder_matches(c, s):
            set_ladder(c, s, c["centre"])
            new_trades.append({"time": stamp, "coin": s["id"], "side": "NEW SETTINGS",
                               "price": round(c["centre"], 6),
                               "note": f"ladder rebuilt with {s['levels']} rungs, {s['spacing_pct']:g}% apart"})
        fall, prev = falling(df, s), df["Close"].shift(1)
        for ts, row in finished_bars(df, c["last_bar"], now).iterrows():
            when = iso(ts.to_pydatetime())
            step(c, s, when, float(row["Low"]), float(row["High"]), float(row["Close"]), new_trades,
                 paused=bool(fall[ts]), prev_close=None if pd.isna(prev[ts]) else float(prev[ts]))
            c["last_bar"] = when
        prices[s["id"]] = float(df["Close"].iloc[-1])
        c["last_price"] = prices[s["id"]]

    # coins removed from config.yaml are kept in the file but no longer shown or valued
    active = {s["id"] for s in coins_cfg}
    total = sum(coin_value(c, prices.get(cid, c.get("last_price", c["start_price"])))
                for cid, c in state["coins"].items() if cid in active)
    start = sum(c["start_cash"] for cid, c in state["coins"].items() if cid in active)
    hold = sum(c["start_cash"] / c["start_price"] * prices.get(cid, c.get("last_price", c["start_price"]))
               for cid, c in state["coins"].items() if cid in active)
    if start:
        state["equity"].append({"time": stamp, "value": round(total, 2), "hold_value": round(hold, 2),
                                "start": round(start, 2)})
    state["trades"] = (state["trades"] + new_trades)[-MAX_TRADES_KEPT:]
    state["equity"] = state["equity"][-MAX_EQUITY_KEPT:]
    state["last_run"] = stamp
    save_json("grid.json", state)

    if not quiet:
        print(f"grid test: fake value €{total:,.2f} from €{start:,.2f} (just holding would be €{hold:,.2f})")
        for t in new_trades:
            print(f"  grid {t['side']:7} {t['coin']}: {t['note']}")

    # weekly refresh of the past replay (also runs the first time)
    bt = load_json("grid_backtest.json", None)
    if bt is None or now - parse_iso(bt["generated"]) > timedelta(days=REFRESH_BACKTEST_DAYS):
        try:
            backtest(cfg, quiet=quiet)
        except Exception as ex:          # the replay is a nice-to-have; never break the live run
            print("!! grid replay failed:", str(ex)[:200])
    return state


# ---------------------------------------------------------------- replay
def max_drawdown(values):
    peak, worst = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return round(worst * 100, 2)


def replay(s, df, begin=None):
    """Run one coin's ladder over past hourly bars. Returns a summary dict.
    Bars before `begin` are only used to work out the pause rule's average."""
    fall, prev = falling(df, s), df["Close"].shift(1)
    if begin is not None:
        df = df[df.index >= begin]
    first = df.iloc[0]
    when0 = iso(df.index[0].to_pydatetime())
    c = new_coin(s, float(first["Close"]), when0)
    trades, values = [], []
    for ts, row in df.iloc[1:].iterrows():
        step(c, s, iso(ts.to_pydatetime()), float(row["Low"]), float(row["High"]), float(row["Close"]), trades,
             paused=bool(fall[ts]), prev_close=float(prev[ts]))
        values.append(coin_value(c, float(row["Close"])))
    last = float(df["Close"].iloc[-1])
    final = coin_value(c, last)
    return {
        "spacing_pct": s["spacing_pct"], "levels": s["levels"], "pause_below_days": s.get("pause_below_days"),
        "final_eur": round(final, 2),
        "return_pct": round((final / s["cash_eur"] - 1) * 100, 2),
        "hold_return_pct": round((last / float(first["Close"]) - 1) * 100, 2),
        "round_trips": c["round_trips"], "banked_profit_eur": round(c["profit_eur"], 2),
        "stops": c["stops"], "worst_dip_pct": max_drawdown(values or [final]),
        "still_holding_units": round(sum(r["units"] for r in c["rungs"]), 8),
        "curve": [{"time": iso(ts.to_pydatetime()), "value": round(v, 2)}
                  for ts, v in list(zip(df.index[1:], values))[::24]],   # one point a day for the chart
    }


def backtest(cfg=None, quiet=False):
    cfg = cfg or tb.load_config()
    coins_cfg = settings(cfg)
    if not coins_cfg:
        return None
    bars = fetch_bars(sorted({s["ticker"] for s in coins_cfg}), period=f"{BACKTEST_DAYS + 60}d")
    out = {"generated": iso(now_utc()), "coins": [],
           "note": ("Fake-money replay of the same ladder over past hourly prices, starting from the price at the "
                    "beginning. 'Just hold' = put the same money in on day one and do nothing. "
                    "Different gaps between rungs are shown so you can see how much the setting matters. "
                    "A few months is a small sample: past results can easily be luck.")}
    missing = [s["ticker"] for s in coins_cfg if bars.get(s["ticker"]) is None or len(bars[s["ticker"]]) < 48]
    if missing:
        # keep last week's replay rather than replacing it with an empty one
        print(f"!! grid replay skipped - no price history for {', '.join(missing)}. Will try again next run.")
        old = load_json("grid_backtest.json", None)
        if old:
            old["generated"] = iso(now_utc() - timedelta(days=REFRESH_BACKTEST_DAYS) + timedelta(hours=1))
            save_json("grid_backtest.json", old)   # retry in about an hour, not in a week
        return old
    for s in coins_cfg:
        df = bars[s["ticker"]]
        begin = df.index[-1] - pd.Timedelta(days=BACKTEST_DAYS)
        rows = []
        variants = [dict(s, spacing_pct=sp) for sp in sorted(set(BACKTEST_SPACINGS + [s["spacing_pct"]]))]
        if s.get("pause_below_days"):
            variants.append(dict(s, pause_below_days=None))      # the old rule, for comparison
        for s2 in variants:
            r = replay(s2, df, begin)
            r["your_setting"] = (s2 == s)
            if not r["your_setting"]:
                r.pop("curve")
            rows.append(r)
        out["coins"].append({"id": s["id"], "name": s["name"], "ticker": s["ticker"], "cash_eur": s["cash_eur"],
                             "period": f"{iso(begin.to_pydatetime())[:10]} to {iso(df.index[-1].to_pydatetime())[:10]}",
                             "rows": rows})
    save_json("grid_backtest.json", out)
    if not quiet:
        for c in out["coins"]:
            print(f"grid replay {c['name']} ({c['period']}):")
            for r in c["rows"]:
                mark = " <- your setting" if r["your_setting"] else ("" if r["pause_below_days"] else " (no pause)")
                print(f"   gap {r['spacing_pct']}%: {r['return_pct']:+.1f}% ({r['round_trips']} round trips, "
                      f"{r['stops']} stops) vs just holding {r['hold_return_pct']:+.1f}%{mark}")
    return out


if __name__ == "__main__":
    if "--backtest" in sys.argv:
        backtest()
    else:
        run()
