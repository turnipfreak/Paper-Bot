"""
HALF-AND-HALF TEST - FAKE MONEY ONLY. Never connects to an exchange or places real orders.

Part of each coin's pot is simply bought and held. The rest runs the same ladder
as the grid test (grid.py, same settings). The two parts never mix.

To compare fairly, three versions start at the same moment and price:
  half   = hold part of it, grid the rest
  grid   = all of it on the grid
  hold   = buy it all on day one and do nothing
The half-and-half result always lands between the other two. The question is
whether that middle road is worth it: how much of a rise it keeps, and how much
smaller the worst dip is.

The original grid test (state/grid.json) is separate and is never touched here.

Settings: the `halfgrid:` section of config.yaml.
Results: state/halfgrid.json (live) and state/halfgrid_backtest.json (past year).
Run by hand: python halfgrid.py            (one live step)
             python halfgrid.py --backtest (replay the past year)
"""
import sys
from datetime import timedelta

import pandas as pd

import grid
import tradebot as tb
from tradebot import iso, load_json, now_utc, parse_iso, save_json

REPLAY_DAYS = 365
REFRESH_DAYS = 7
MAX_TRADES_KEPT = 1000
MAX_EQUITY_KEPT = 5000


def settings(cfg):
    h = cfg.get("halfgrid") or {}
    if not h.get("enabled"):
        return None
    share = float(h.get("hold_pct", 50)) / 100
    if not 0 < share < 1:
        raise ValueError("config.yaml halfgrid: hold_pct must be between 0 and 100")
    coins = grid.settings(cfg)           # same coins and ladder settings as the grid test
    for s in coins or []:
        s["pause_below_days"] = None     # keeps the original always-on grid rule, as a comparison
    return (share, coins) if coins else None


def new_pot(s, share, price, when):
    """The ladder is run on the full pot; the half version uses its share of the result.
    (A ladder's result scales exactly with the money in it, so one ladder serves both.)"""
    return {"id": s["id"], "name": s["name"], "ticker": s["ticker"], "start_cash": s["cash_eur"],
            "hold_share": share, "start_price": price, "started": when,
            "hold_units": s["cash_eur"] * (1 - s["maker_fee_pct"] / 100) / price,
            "ladder": grid.new_coin(s, price, when)}


def values(p, price):
    hold = p["hold_units"] * price
    g = grid.coin_value(p["ladder"], price)
    return {"half": p["hold_share"] * hold + (1 - p["hold_share"]) * g, "grid": g, "hold": hold}


# ---------------------------------------------------------------- live step
def run(cfg=None, quiet=False):
    cfg = cfg or tb.load_config()
    st = settings(cfg)
    if not st:
        return None
    share, coins = st
    now = now_utc()
    stamp = iso(now)
    state = load_json("halfgrid.json", {"coins": {}, "trades": [], "equity": []})
    bars = grid.fetch_bars(sorted({s["ticker"] for s in coins}), period="5d")
    new_trades = []
    for s in coins:
        df = bars.get(s["ticker"])
        if df is None or df.empty:
            continue
        done = grid.finished_bars(df, None, now)
        p = state["coins"].get(s["id"])
        if p is None:
            if done.empty:
                continue
            p = new_pot(s, share, float(done["Close"].iloc[-1]), stamp)
            p["ladder"]["last_bar"] = iso(done.index[-1].to_pydatetime())
            state["coins"][s["id"]] = p
        c = p["ladder"]
        if not grid.holding(c) and not c.get("stopped_until") and not grid.ladder_matches(c, s):
            grid.set_ladder(c, s, c["centre"])
        for ts, row in grid.finished_bars(df, c["last_bar"], now).iterrows():
            when = iso(ts.to_pydatetime())
            grid.step(c, s, when, float(row["Low"]), float(row["High"]), float(row["Close"]), new_trades)
            c["last_bar"] = when
        p["last_price"] = float(df["Close"].iloc[-1])
        p["values"] = {k: round(v, 2) for k, v in values(p, p["last_price"]).items()}

    active = [state["coins"][s["id"]] for s in coins if s["id"] in state["coins"]]
    if active:
        tot = {k: 0.0 for k in ("half", "grid", "hold")}
        for p in active:
            for k, v in values(p, p.get("last_price", p["start_price"])).items():
                tot[k] += v
        state["equity"].append({"time": stamp, "start": round(sum(p["start_cash"] for p in active), 2),
                                **{k: round(v, 2) for k, v in tot.items()}})
    state["trades"] = (state["trades"] + new_trades)[-MAX_TRADES_KEPT:]   # full-pot ladder sizes
    state["equity"] = state["equity"][-MAX_EQUITY_KEPT:]
    state["last_run"] = stamp
    save_json("halfgrid.json", state)
    if not quiet and state["equity"]:
        e = state["equity"][-1]
        print(f"half-and-half test: from EUR {e['start']:.2f}: half {e['half']:.2f}, "
              f"grid only {e['grid']:.2f}, just holding {e['hold']:.2f}")

    bt = load_json("halfgrid_backtest.json", None)
    if bt is None or now - parse_iso(bt["generated"]) > timedelta(days=REFRESH_DAYS):
        try:
            backtest(cfg, quiet=quiet)
        except Exception as ex:
            print("!! half-and-half replay failed:", str(ex)[:200])
    return state


# ---------------------------------------------------------------- replay
def replay(s, share, df):
    """Hour-by-hour values of the three versions, all starting at the first bar's close."""
    p = new_pot(s, share, float(df["Close"].iloc[0]), iso(df.index[0].to_pydatetime()))
    rows = [values(p, float(df["Close"].iloc[0]))]
    for ts, row in df.iloc[1:].iterrows():
        grid.step(p["ladder"], s, iso(ts.to_pydatetime()), float(row["Low"]), float(row["High"]),
                  float(row["Close"]), [])
        rows.append(values(p, float(row["Close"])))
    return pd.DataFrame(rows, index=df.index), p["ladder"]


def summary(name, curve, start_cash, ladders):
    return {"name": name,
            "period": f"{curve.index[0]:%Y-%m-%d} to {curve.index[-1]:%Y-%m-%d}",
            "return_pct": {k: round((float(curve[k].iloc[-1]) / start_cash - 1) * 100, 2) for k in curve},
            "worst_dip_pct": {k: grid.max_drawdown([start_cash] + curve[k].tolist()) for k in curve},
            "round_trips": sum(c["round_trips"] for c in ladders), "stops": sum(c["stops"] for c in ladders)}


def backtest(cfg=None, quiet=False):
    cfg = cfg or tb.load_config()
    st = settings(cfg)
    if not st:
        return None
    share, coins = st
    bars = grid.fetch_bars(sorted({s["ticker"] for s in coins}), period=f"{REPLAY_DAYS + 5}d")
    missing = [s["ticker"] for s in coins if len(bars.get(s["ticker"], [])) < REPLAY_DAYS * 24 * 0.8]
    if missing:
        print("!! half-and-half replay skipped - not a full year of prices for", ", ".join(missing))
        return None
    end = min(bars[s["ticker"]].index[-1] for s in coins)
    begin = end - pd.Timedelta(days=REPLAY_DAYS)
    data = {s["id"]: bars[s["ticker"]].loc[begin:end] for s in coins}
    cash = sum(s["cash_eur"] for s in coins)
    # data check: an hour whose high or low is miles from its close is probably a bad price
    odd = sum(int(((d["High"] / d["Close"] > 1.1) | (d["Low"] / d["Close"] < 0.9)).sum()) for d in data.values())

    def pot(a, b):
        curves, ladders, per = [], [], []
        for s in coins:
            cv, lad = replay(s, share, data[s["id"]].loc[a:b])
            curves.append(cv); ladders.append(lad)
            per.append(summary(s["name"], cv, s["cash_eur"], [lad]))
        idx = curves[0].index
        for c in curves[1:]:
            idx = idx.union(c.index)
        total = sum(c.reindex(idx).ffill().bfill() for c in curves)
        return total, ladders, per

    total, ladders, per = pot(begin, end)
    out = {"generated": iso(now_utc()), "hold_pct": round(share * 100, 1), "suspect_hours": odd,
           "rows": [summary("All coins, whole year", total, cash, ladders)] + per,
           "curve": [{"time": f"{t:%Y-%m-%d}", **{k: round(float(r[k]), 2) for k in total}}
                     for t, r in total.iloc[::24].iterrows()],
           "note": ("Fake-money replay on past hourly prices, no fees. Each quarter is a fresh start with the full pot. "
                    "One year is one sample: past results can easily be luck.")}
    q = pd.Timedelta(days=REPLAY_DAYS / 4)
    for i in range(4):
        t, l, _ = pot(begin + i * q, begin + (i + 1) * q)
        out["rows"].append(summary(f"All coins, quarter {i + 1}", t, cash, l))
    save_json("halfgrid_backtest.json", out)
    if not quiet:
        for r in out["rows"]:
            print("half-and-half replay", r)
    return out


if __name__ == "__main__":
    backtest() if "--backtest" in sys.argv else run()
