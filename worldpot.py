"""
WORLD FUND POT - FAKE MONEY ONLY. The yardstick every other test has to beat.

Puts the same amount into one broad world share fund every month and never sells.
No news, no signals. The payment goes in at the first market price of each month.

Fees: the bot's own fee settings (percentage or the minimum fee, whichever is bigger).

Settings: the `worldpot:` section of config.yaml.
Results: state/worldpot.json (live) and state/worldpot_backtest.json (past years).
Run by hand: python worldpot.py            (one live step)
             python worldpot.py --backtest (replay the past years)
"""
import sys
from datetime import timedelta

import pandas as pd

import tradebot as tb
from tradebot import iso, load_json, now_utc, parse_iso, save_json

REPLAY_YEARS = [1, 3, 5, 7]
REFRESH_DAYS = 7
MAX_EQUITY_KEPT = 5000


def settings(cfg):
    w = cfg.get("worldpot") or {}
    return w if w.get("enabled") else None


def pay_in(units, amount, price, cfg):
    fee = tb.trade_fee(amount, cfg)
    return units + (amount - fee) / price, fee


def test_returns():
    """Each other test: when it started and how it has done so far (%)."""
    out = []
    e = load_json("equity.json", [])
    if e:
        out.append(("Main bot", e[0]["time"], e[-1]["bot_pct"]))
    g = load_json("grid.json", None)
    if g and g.get("equity"):
        x = g["equity"][-1]
        first = next((q["time"] for q in g["equity"] if q["start"] == x["start"]), g["equity"][0]["time"])
        out.append(("Crypto grid", first, (x["value"] / x["start"] - 1) * 100))
    h = load_json("halfgrid.json", None)
    if h and h.get("equity"):
        x = h["equity"][-1]
        out.append(("Half-and-half", h["equity"][0]["time"], (x["half"] / x["start"] - 1) * 100))
    v = load_json("voltest.json", None)
    if v and v.get("value"):
        out.append(("Silver volatility", v["started"], (v["value"] / v["start_cash"] - 1) * 100))
    return out


def run(cfg=None, quiet=False):
    cfg = cfg or tb.load_config()
    w = settings(cfg)
    if not w:
        return None
    now = now_utc()
    stamp = iso(now)
    t = w["ticker"]
    st = load_json("worldpot.json", None) or {"name": w["name"], "ticker": t, "units": 0.0, "paid_in": 0.0,
                                              "fees_eur": 0.0, "payments": [], "equity": []}
    if st["ticker"] != t:
        raise ValueError("worldpot: the fund was changed in config.yaml - delete state/worldpot.json to start again")
    latest = tb.fetch_latest([t])
    if t not in latest:
        print("!! world fund pot: no price this hour")
        return st
    price, when = latest[t]
    month = when.strftime("%Y-%m")
    if month >= str(w["first_month"]) and month not in [p["month"] for p in st["payments"]]:
        amount = float(w["monthly_eur"])
        st["units"], fee = pay_in(st["units"], amount, price, cfg)
        st["paid_in"] += amount
        st["fees_eur"] = round(st["fees_eur"] + fee, 2)
        st["payments"].append({"month": month, "time": stamp, "amount_eur": amount,
                               "price_eur": round(price, 4), "fee_eur": round(fee, 2)})
    st["last_price"] = price
    st["value"] = round(st["units"] * price, 2)
    st["last_run"] = stamp
    st["next_note"] = (f"First payment on the first trading day of {w['first_month']}." if not st["payments"]
                       else "Next payment on the first trading day of next month.")
    # the fund's own price change since each other test began: the number to beat
    daily = tb.fetch_daily([t], period="2y")
    s = daily[t].dropna() if t in daily.columns else pd.Series(dtype=float)
    st["to_beat"] = []
    for name, start, ret in test_returns():
        day = pd.Timestamp(start[:10])
        idx = s.index.tz_localize(None) if s.index.tz is not None else s.index
        before = s[idx <= day]
        if len(before):
            st["to_beat"].append({"name": name, "since": start[:10], "test_pct": round(ret, 2),
                                  "fund_pct": round((price / float(before.iloc[-1]) - 1) * 100, 2)})
    if st["payments"]:
        st["equity"].append({"time": stamp, "value": st["value"], "paid_in": round(st["paid_in"], 2)})
        st["equity"] = st["equity"][-MAX_EQUITY_KEPT:]
    save_json("worldpot.json", st)
    if not quiet:
        print(f"world fund pot: paid in EUR {st['paid_in']:.2f}, worth EUR {st['value']:.2f}. {st['next_note']}")
        for r in st["to_beat"]:
            print(f"   {r['name']}: {r['test_pct']:+.2f}% vs the fund {r['fund_pct']:+.2f}% since {r['since']}")
    bt = load_json("worldpot_backtest.json", None)
    if bt is None or now - parse_iso(bt["generated"]) > timedelta(days=REFRESH_DAYS):
        try:
            backtest(cfg, quiet=quiet)
        except Exception as ex:
            print("!! world fund replay failed:", str(ex)[:200])
    return st


def backtest(cfg=None, quiet=False):
    cfg = cfg or tb.load_config()
    w = settings(cfg)
    if not w:
        return None
    t, amount = w["ticker"], float(w["monthly_eur"])
    daily = tb.fetch_daily([t], period="10y")
    s = daily[t].dropna()
    rows = []
    for y in REPLAY_YEARS:
        start = s.index[-1] - pd.Timedelta(days=round(365.25 * y))
        if s.index[0] > start:
            continue                      # the fund isn't old enough
        x = s[s.index > start]
        units = paid = 0.0
        paid_month, worst = None, 0.0
        for d, p in x.items():
            if (d.year, d.month) != paid_month:
                if paid < amount * 12 * y:
                    units, _ = pay_in(units, amount, float(p), cfg)
                    paid += amount
                paid_month = (d.year, d.month)
            worst = min(worst, units * float(p) / paid - 1)
        v = units * float(x.iloc[-1])
        rows.append({"years": y, "paid_in": round(paid, 2), "value": round(v, 2), "gain_eur": round(v - paid, 2),
                     "gain_pct": round((v / paid - 1) * 100, 2), "worst_vs_paid_pct": round(worst * 100, 2),
                     "fund_worst_fall_pct": round(float((x / x.cummax() - 1).min()) * 100, 2)})
    out = {"generated": iso(now_utc()), "monthly_eur": amount, "rows": rows,
           "note": ("Fake-money replay in euros, after fees. These were good years for world shares; the fund can "
                    "also fall a lot and stay down for years. Past results don't tell you what comes next.")}
    save_json("worldpot_backtest.json", out)
    if not quiet:
        for r in rows:
            print("world fund replay", r)
    return out


if __name__ == "__main__":
    backtest() if "--backtest" in sys.argv else run()
