"""
VOLATILITY TEST - FAKE MONEY ONLY. Never connects to a broker or places real orders.

A separate fake pot that tries an idea from Francis Hunt (The Market Sniper), next to
the main bot's 50-day-average rule. His argument: averages only follow the price, while
quiet markets often come before big moves. So:

  - Measure how jumpy the price has been over the last vol_days (its "volatility").
  - Rank it against the past year: 0 = the calmest it has been, 100 = the wildest.
  - BUY when the rank is at or below buy_below_rank (calm).
  - SELL when the rank reaches sell_above_rank (wild).
  - Safety: sell if the price falls stop_loss_pct below what it paid, then rest.

This is a simplified version: he reads two-month charts by eye and adds his own
judgement. No borrowing (leverage) is used here, ever.

Signals use finished days only. In the replay a signal is acted on at the NEXT day's
close, so it can't peek ahead. The 50-day rule is replayed the same way, for a fair race.

Settings live in the `voltest:` section of config.yaml.
Results: state/voltest.json (live test) and state/voltest_backtest.json (past replay).
Run by hand: python voltest.py            (one live step)
             python voltest.py --backtest (replay the past years)
"""
import sys
from datetime import timedelta

import numpy as np
import pandas as pd

import tradebot as tb
from tradebot import iso, load_json, now_utc, parse_iso, save_json

RANK_DAYS = 252                   # one trading year
REFRESH_BACKTEST_DAYS = 7
OTHER_BUY_RANKS = [15, 35]        # also replayed, to show how much the setting matters
MAX_EQUITY_KEPT = 5000


def settings(cfg):
    v = cfg.get("voltest") or {}
    if not v.get("enabled"):
        return None
    asset = next((a for a in cfg["assets"] if a["id"] == v.get("asset", "silver")), None)
    if asset is None:
        raise ValueError("config.yaml voltest: asset must be one of the ids under assets:")
    s = {"asset": asset["id"], "name": asset["name"], "ticker": asset["ticker"], "currency": asset["currency"],
         "cash_eur": float(v.get("cash_eur", 1000)), "vol_days": int(v.get("vol_days", 20)),
         "buy_below_rank": float(v.get("buy_below_rank", 25)),
         "sell_above_rank": float(v.get("sell_above_rank", 80)),
         "stop_loss_pct": float(v.get("stop_loss_pct", 10)),
         "rest_days": int(v.get("rest_days", 20)), "replay_years": int(v.get("replay_years", 10))}
    if s["buy_below_rank"] >= s["sell_above_rank"]:
        raise ValueError("config.yaml voltest: buy_below_rank must be lower than sell_above_rank")
    return s


def volatility(closes, days):
    """Yearly-scaled volatility in % from daily closes."""
    return np.log(closes).diff().rolling(days).std() * np.sqrt(252) * 100


def vol_rank(vol):
    """Where each day's volatility sits in the past year: 0 = calmest, 100 = wildest."""
    return vol.rolling(RANK_DAYS).apply(lambda w: (w[:-1] < w[-1]).mean() * 100, raw=True)


def decide(rank, holding, resting, s):
    """The whole rule: returns BUY, SELL, HOLD or WAIT."""
    if holding:
        return "SELL" if rank >= s["sell_above_rank"] else "HOLD"
    return "BUY" if rank <= s["buy_below_rank"] and not resting else "WAIT"


def stop_hit(pos, price_eur, s):
    return price_eur <= pos["entry_price"] * (1 - s["stop_loss_pct"] / 100)


# ---------------------------------------------------------------- live step
def run(cfg=None, latest=None, eurusd=None, quiet=False):
    cfg = cfg or tb.load_config()
    s = settings(cfg)
    if not s:
        return None
    now = now_utc()
    stamp = iso(now)
    daily = tb.fetch_daily([s["ticker"], tb.FX_TICKER], period="2y")
    if latest is None:
        latest = tb.fetch_latest([s["ticker"], tb.FX_TICKER])
    if s["ticker"] not in latest or s["ticker"] not in daily.columns:
        print("!! volatility test: no price this hour - nothing changed")
        return None
    if eurusd is None:
        eurusd = (latest[tb.FX_TICKER][0] if tb.FX_TICKER in latest
                  else float(daily[tb.FX_TICKER].dropna().iloc[-1]))
    raw, ts = latest[s["ticker"]]
    is_open = (now - ts) <= timedelta(minutes=90)
    price = tb.to_eur(raw, s["currency"], eurusd)

    closes = daily[s["ticker"]].dropna()
    closes = closes[closes.index < pd.Timestamp(now.date())]        # finished days only
    vol = volatility(closes, s["vol_days"])
    rank = vol_rank(vol)
    if rank.empty or pd.isna(rank.iloc[-1]):
        print("!! volatility test: not enough price history yet")
        return None
    r, v = float(rank.iloc[-1]), float(vol.iloc[-1])

    st = load_json("voltest.json", None)
    if st and st.get("ticker") != s["ticker"]:
        print("!! volatility test: asset changed in config.yaml - starting again")
        st = None
    if st is None:
        st = {"asset": s["asset"], "ticker": s["ticker"], "started": stamp, "start_cash": s["cash_eur"],
              "start_price_eur": price, "portfolio": {"cash": s["cash_eur"], "positions": {}},
              "rest_until": None, "trades": [], "equity": []}
    pf, aid = st["portfolio"], s["asset"]
    pos = pf["positions"].get(aid)
    resting = bool(st["rest_until"]) and now < parse_iso(st["rest_until"])
    action = decide(r, pos is not None, resting, s)
    why = f"volatility {v:.0f}%, rank {r:.0f} of 100 (buys at {s['buy_below_rank']:g} or less, sells at {s['sell_above_rank']:g} or more)"
    if pos and stop_hit(pos, price, s):
        action, why = "SELL", f"safety stop: price fell {s['stop_loss_pct']:g}% below what it paid. " + why
        stopped = True
    else:
        stopped = False
        if resting and not pos:
            why = f"resting after a safety stop until {st['rest_until'][:10]}. " + why

    if not is_open or cfg.get("paused"):
        why = ("paused - " if cfg.get("paused") else "market closed - ") + why
        action = "HOLD" if pos else "WAIT"
    elif action == "BUY":
        st["trades"].append(tb.buy(pf, aid, price, pf["cash"], cfg, stamp, "market is calm: " + why))
        pf["positions"][aid]["entry_price"] = price
    elif action == "SELL":
        st["trades"].append(tb.sell(pf, aid, price, cfg, stamp, why if stopped else "market is wild: " + why))
        if stopped:
            st["rest_until"] = iso(now + timedelta(days=round(s["rest_days"] * 7 / 5)))   # trading -> calendar days

    value = tb.portfolio_value(pf, {aid: price})
    hold = st["start_cash"] * price / st["start_price_eur"]
    st["equity"].append({"time": stamp, "value": round(value, 2), "hold_value": round(hold, 2)})
    st["equity"] = st["equity"][-MAX_EQUITY_KEPT:]
    st.update(name=s["name"], last_run=stamp, last_price_eur=round(price, 4), action=action, note=why,
              volatility_pct=round(v, 1), rank=round(r), value=round(value, 2), hold_value=round(hold, 2))
    save_json("voltest.json", st)
    if not quiet:
        print(f"volatility test: fake value €{value:,.2f} from €{st['start_cash']:,.2f} "
              f"(just holding would be €{hold:,.2f})  {action}: {why}")

    bt = load_json("voltest_backtest.json", None)
    if bt is None or now - parse_iso(bt["generated"]) > timedelta(days=REFRESH_BACKTEST_DAYS):
        try:
            backtest(cfg, quiet=quiet)
        except (Exception, SystemExit) as ex:      # a nice-to-have; never break the live run
            print("!! volatility replay failed:", str(ex)[:200])
    return st


# ---------------------------------------------------------------- replay
def max_drawdown(values):
    peak, worst = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return round(worst * 100, 2)


def simulate(name, price, start, cfg, s, signal, use_stop):
    """Walk through the days. signal(i, holding, resting) sees data up to day i only;
    what it says on day i-1 is acted on at day i's close."""
    pf = {"cash": s["cash_eur"], "positions": {}}
    trades, curve, rest_until, days_in = [], [], -1, 0
    for i in range(start, len(price)):
        p, when = float(price.iloc[i]), price.index[i].strftime("%Y-%m-%d")
        pos = pf["positions"].get("x")
        days_in += pos is not None
        act = signal(i - 1, pos is not None, i <= rest_until)
        if pos and use_stop and stop_hit(pos, p, s):
            trades.append(tb.sell(pf, "x", p, cfg, when, "safety stop"))
            rest_until = i + s["rest_days"]
        elif pos and act == "SELL":
            trades.append(tb.sell(pf, "x", p, cfg, when, "signal"))
        elif not pos and act == "BUY":
            trades.append(tb.buy(pf, "x", p, pf["cash"], cfg, when, "signal"))
            pf["positions"]["x"]["entry_price"] = p
        curve.append({"date": when, "equity": round(tb.portfolio_value(pf, {"x": p}), 2)})
    sells = [t for t in trades if t["side"] == "SELL"]
    values = [s["cash_eur"]] + [c["equity"] for c in curve]
    half = len(curve) // 2
    pct = lambda a, b: round((b / a - 1) * 100, 1)
    return {"name": name, "final_eur": values[-1], "return_pct": pct(values[0], values[-1]),
            "first_half_pct": pct(values[0], values[half]), "second_half_pct": pct(values[half], values[-1]),
            "worst_dip_pct": max_drawdown(values), "round_trips": len(sells),
            "wins": sum(t["pnl_eur"] > 0 for t in sells), "stops": sum(t["reason"] == "safety stop" for t in sells),
            "fees_eur": round(sum(t["fee_eur"] for t in trades), 2),
            "days_invested_pct": round(days_in / len(curve) * 100), "curve": curve[::5] + curve[-1:]}


def backtest(cfg=None, quiet=False, daily=None):
    cfg = cfg or tb.load_config()
    s = settings(cfg)
    if not s:
        return None
    if daily is None:
        daily = tb.fetch_daily([s["ticker"], tb.FX_TICKER], period=f"{s['replay_years'] + 2}y")
    if s["ticker"] not in daily.columns or tb.FX_TICKER not in daily.columns:
        raise SystemExit("no price history from Yahoo Finance - will try again later")
    close = daily[s["ticker"]].dropna()
    fx = daily[tb.FX_TICKER].ffill().bfill().reindex(close.index).ffill().bfill()
    price = close / fx if s["currency"] == "USD" else close
    rank = vol_rank(volatility(close, s["vol_days"]))
    td, md = int(cfg["strategy"]["trend_days"]), int(cfg["strategy"]["momentum_days"])
    up = (close > close.rolling(td).mean()) & (close > close.shift(md))
    first_ok = int(np.argmax(rank.notna().values)) + 1
    wanted = int(close.index.searchsorted(close.index[-1] - pd.Timedelta(days=round(365.25 * s["replay_years"]))))
    start = max(first_ok, wanted, 1)
    if rank.notna().sum() < 100:
        raise SystemExit("not enough price history for a replay")

    def vol_signal(cfg_s):
        return lambda i, holding, resting: decide(float(rank.iloc[i]), holding, resting, cfg_s)

    def trend(i, holding, resting):
        return ("HOLD" if up.iloc[i] else "SELL") if holding else ("BUY" if up.iloc[i] else "WAIT")

    rows = [simulate("Volatility rule (this test)", price, start, cfg, s, vol_signal(s), True),
            simulate(f"Main bot's {td}-day rule, silver only" if s["asset"] == "silver" else f"Main bot's {td}-day rule",
                     price, start, cfg, s, trend, False),
            simulate("Just hold", price, start, cfg, s, lambda i, h, r: "HOLD" if h else "BUY", False)]
    for b in OTHER_BUY_RANKS:
        if b != s["buy_below_rank"] and b < s["sell_above_rank"]:
            s2 = dict(s, buy_below_rank=b)
            row = simulate(f"Volatility rule, buying at rank {b} instead", price, start, cfg, s2, vol_signal(s2), True)
            row.pop("curve")
            rows.append(row)
    jumps = close.pct_change().abs()
    out = {"generated": iso(now_utc()), "name": s["name"], "cash_eur": s["cash_eur"],
           "period": f"{price.index[start]:%Y-%m-%d} to {price.index[-1]:%Y-%m-%d}", "rows": rows,
           "data_warnings": [f"{x:.0%} one-day move on {d:%Y-%m-%d} - possibly bad data" for d, x in jumps[jumps > 0.2].items()],
           "note": "Fake money, in euros, after fees. Signals are acted on the next day. A rule that trades only a "
                   "handful of times can look good or bad by luck, so check both halves of the period and the "
                   "nearby settings, not just the top line."}
    save_json("voltest_backtest.json", out)
    if not quiet:
        print(f"volatility replay {out['name']} ({out['period']}):")
        for r in rows:
            print(f"   {r['return_pct']:+7.1f}%  worst dip {r['worst_dip_pct']}%  {r['round_trips']} round trips "
                  f"({r['wins']} won, {r['stops']} stops)  invested {r['days_invested_pct']}%  "
                  f"halves {r['first_half_pct']:+.1f}/{r['second_half_pct']:+.1f}  {r['name']}")
        for w in out["data_warnings"]:
            print("   !! DATA CHECK:", w)
    return out


if __name__ == "__main__":
    if "--backtest" in sys.argv:
        backtest()
    else:
        run()
