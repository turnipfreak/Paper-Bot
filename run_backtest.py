"""
Replay the past 12 months (or more): what would the bot's rules have done, day
by day, with fees? Compared against simply buying and holding.
Note: old headlines aren't available from the free feeds, so the replay uses
the price rules only (no news brake).
Run it yourself any time: python run_backtest.py
Longer replay:              python run_backtest.py --years 10
Decide once a week only:    python run_backtest.py --years 10 --weekly
"""
import pandas as pd

import tradebot as tb
from tradebot import iso, now_utc, save_json


def max_drawdown(values):
    peak, worst = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return round(worst * 100, 2)


def main(start_cash=None, min_fee=None, out="backtest.json", quiet=False, daily=None, max_pos=None,
         years=1, weekly=False):
    cfg = tb.load_config()
    if start_cash is not None:
        cfg["starting_cash_eur"] = start_cash
        cfg["risk"]["min_trade_eur"] = min(cfg["risk"]["min_trade_eur"], 5)
    if max_pos is not None:
        cfg["risk"]["max_position_pct"] = max_pos
    if min_fee is not None:
        cfg["fees"]["min_fee_eur"] = min_fee
    scfg = cfg["strategy"]
    td, md = int(scfg["trend_days"]), int(scfg["momentum_days"])
    tradeable = [a for a in cfg["assets"] if a.get("trade")]
    tickers = tb.all_tickers(cfg)
    if daily is None:
        daily = tb.fetch_daily(tickers, period=f"{int(years) + 1}y").sort_index()
    if daily.empty or tb.FX_TICKER not in daily.columns:
        raise SystemExit("!! Could not get price history from Yahoo Finance - try the replay again later.")

    fx = daily[tb.FX_TICKER].ffill().bfill()

    # data check: a real fund almost never moves 50%+ in one day - that's usually a glitch in the data
    glitches = []
    for a in cfg["assets"] + cfg.get("benchmarks", []):
        if a["ticker"] in daily.columns and not a["ticker"].endswith("-USD"):
            s_ = daily[a["ticker"]].dropna()
            for d_, ch in s_.pct_change().abs().items():
                if ch > 0.5:
                    glitches.append(f"{a['name']}: {ch:.0%} one-day move on {d_.date()} - probably bad data")
    for g in glitches:
        print("!! DATA CHECK:", g)
    start_date = daily.index[-1] - pd.Timedelta(days=round(365.25 * years))
    dates = daily.index[daily.index >= start_date]
    # weekly mode: only look at the rules on the last trading day of each week
    if weekly:
        wk = pd.Series(dates, index=dates).groupby([dates.isocalendar().year, dates.isocalendar().week]).max()
        decide_days = set(wk.values)
    else:
        decide_days = set(dates)

    # rolling indicators per asset (only past data at each date - no peeking ahead)
    ind = {}
    for a in tradeable:
        if a["ticker"] not in daily.columns:
            print("!! no history for", a["name"]); continue
        s = daily[a["ticker"]].dropna()
        ind[a["id"]] = {"close": s, "avg": s.rolling(td).mean(), "past": s.shift(md)}

    start_cash = float(cfg["starting_cash_eur"])
    pf = {"cash": start_cash, "positions": {}}
    trades, curve = [], []
    fees_paid = 0.0
    for d in dates:
        prices_eur = {}
        for a in tradeable:
            if a["id"] not in ind:
                continue
            s = ind[a["id"]]["close"]
            s = s[s.index <= d]
            if s.empty:
                continue
            prices_eur[a["id"]] = tb.to_eur(float(s.iloc[-1]), a["currency"], float(fx.loc[d]))
        equity = tb.portfolio_value(pf, prices_eur)
        for a in (tradeable if d in decide_days else []):
            aid = a["id"]
            if aid not in ind or d not in ind[aid]["close"].index:
                continue          # that market was shut that day
            c = float(ind[aid]["close"].loc[d]); avg = ind[aid]["avg"].loc[d]; past = ind[aid]["past"].loc[d]
            if pd.isna(avg) or pd.isna(past):
                continue
            holding = aid in pf["positions"]
            want = tb.trend_wanted(c, float(avg), float(past), holding, float(scfg.get("buffer_pct") or 0) / 100)
            when = d.strftime("%Y-%m-%d")
            why = f"price {c:,.2f} vs {td}-day avg {avg:,.2f}, {md}-day change {c / past - 1:+.1%}"
            if holding and not want:
                t = tb.sell(pf, aid, prices_eur[aid], cfg, when, "trend turned down: " + why)
                trades.append(t); fees_paid += t["fee_eur"]
            elif want and not holding:
                amount = min(equity * cfg["risk"]["max_position_pct"] / 100, pf["cash"])
                if amount >= cfg["risk"]["min_trade_eur"]:
                    t = tb.buy(pf, aid, prices_eur[aid], amount, cfg, when, "trend up: " + why)
                    trades.append(t); fees_paid += t["fee_eur"]
        curve.append({"date": d.strftime("%Y-%m-%d"), "equity": round(tb.portfolio_value(pf, prices_eur), 2)})

    final = curve[-1]["equity"]

    # comparisons: buy and hold each asset, all of them equally, and the benchmarks
    def hold_return(ticker, currency):
        """Buy on day one and hold, valued in euros like the bot (so dollar moves count too)."""
        s = daily[ticker].dropna() if ticker in daily.columns else pd.Series(dtype=float)
        s = s[s.index >= start_date]
        if currency == "USD":
            s = s / fx.reindex(s.index).ffill().bfill()
        if len(s) < 2:
            return None, []
        first_day[ticker] = s.index[0]
        norm = (s / s.iloc[0] * start_cash).round(2)
        return round((s.iloc[-1] / s.iloc[0] - 1) * 100, 2), [
            {"date": i.strftime("%Y-%m-%d"), "equity": float(v)} for i, v in norm.items()]

    first_day = {}
    late = lambda t: (f" (history only from {first_day[t]:%Y-%m})"
                      if t in first_day and first_day[t] - dates[0] > pd.Timedelta(days=30) else "")
    comparisons, curves = [], {"Bot (paper rules)": curve}
    for a in tradeable:
        r, _ = hold_return(a["ticker"], a["currency"])
        if r is not None:
            comparisons.append({"name": "Just hold: " + a["name"] + late(a["ticker"]), "return_pct": r})
    eq_returns = [c["return_pct"] for c in comparisons]
    if eq_returns:
        comparisons.insert(0, {"name": "Just hold all of them equally", "return_pct": round(sum(eq_returns) / len(eq_returns), 2)})
    for b in cfg.get("benchmarks", []):
        r, c = hold_return(b["ticker"], b["currency"])
        if r is not None:
            comparisons.append({"name": "Benchmark: " + b["name"] + late(b["ticker"]), "return_pct": r})
            curves[b["name"]] = c

    # year by year: did the rules keep working as the world changed?
    def by_year(points):
        ser = pd.Series({pd.Timestamp(p["date"]): p["equity"] for p in points}).sort_index()
        out, prev = {}, ser.iloc[0]
        for y, grp in ser.groupby(ser.index.year):
            out[str(y)] = round((grp.iloc[-1] / prev - 1) * 100, 2)
            prev = grp.iloc[-1]
        return out
    years_table = {name: by_year(pts) for name, pts in curves.items() if len(pts) > 1}

    result = {
        "generated": iso(now_utc()),
        "period": f"{curve[0]['date']} to {curve[-1]['date']}",
        "start_cash": start_cash, "final_equity": final,
        "return_pct": round((final / start_cash - 1) * 100, 2),
        "max_drawdown_pct": max_drawdown([c["equity"] for c in curve]),
        "trades": len(trades), "fees_paid_eur": round(fees_paid, 2),
        "still_holding": list(pf["positions"].keys()),
        "comparisons": comparisons, "curves": curves, "trade_list": trades,
        "data_warnings": glitches,
        "years": years, "weekly": weekly, "by_year_pct": years_table,
        "cagr_pct": round(((final / start_cash) ** (1 / max(len(curve) / 365.25, 1e-9)) - 1) * 100, 2)
                    if years > 1 else None,
        "note": "Price rules only - old headlines aren't available, so no news brake in the replay. "
                "Everything, including 'Just hold' and the benchmarks, is valued in euros. "
                + ("Decisions made once a week (last trading day), not every day. " if weekly else "")
                + ("The asset list was picked in 2026, with hindsight - treat a long replay as a rough guide. "
                   "Assets with shorter history only join once they have 50 days of prices. "
                   if years > 1 else "One year is a small sample: a good result may be luck."),
    }
    result["min_fee_eur"] = float(cfg["fees"].get("min_fee_eur", 0))
    save_json(out, result)
    if quiet:
        return result
    print(f"Backtest {result['period']}: bot {result['return_pct']:+.2f}% "
          f"({result['trades']} trades, EUR {result['fees_paid_eur']} fees, worst dip {result['max_drawdown_pct']}%)")
    for c in comparisons:
        print(f"   {c['return_pct']:+7.2f}%  {c['name']}")
    if years > 1:
        print("Year by year (%):")
        for name, row in years_table.items():
            print(f"   {name[:30]:30} " + "  ".join(f"{y}:{v:+.1f}" for y, v in row.items()))


def small_account(sizes=(200,), min_fees=(1, 3), spreads=(None, 50)):
    """Replay the same year with a small account and real-world minimum fees."""
    cfg = tb.load_config()
    daily = tb.fetch_daily(tb.all_tickers(cfg), period="2y").sort_index()
    rows = []
    for cash in sizes:
      for mp in spreads:
        for mf in min_fees:
            r = main(start_cash=cash, min_fee=mf, out="_tmp_bt.json", quiet=True, daily=daily, max_pos=mp)
            rows.append({"start_cash": cash, "min_fee_eur": mf,
                         "style": "focused: up to 50% in one asset (about 2 at a time)" if mp else f"spread: up to {cfg['risk']['max_position_pct']}% per asset (all {sum(1 for a in cfg['assets'] if a.get('trade'))} tradeable)",
                         "final": r["final_equity"],
                         "return_pct": r["return_pct"], "trades": r["trades"],
                         "fees_paid_eur": r["fees_paid_eur"], "max_drawdown_pct": r["max_drawdown_pct"],
                         "hold_all_pct": r["comparisons"][0]["return_pct"] if r["comparisons"] else None})
    (tb.STATE / "_tmp_bt.json").unlink(missing_ok=True)
    save_json("backtest_small.json", {"generated": iso(now_utc()), "rows": rows,
              "note": "Same rules and same year, replayed with a small account. The minimum fee is charged on every buy and every sell."})
    for r in rows:
        print(f"  EUR {r['start_cash']} {r['style'][:8]} min fee EUR {r['min_fee_eur']}: {r['return_pct']:+.1f}% "
              f"({r['trades']} trades, EUR {r['fees_paid_eur']} fees) vs hold {r['hold_all_pct']}%")
    return rows


if __name__ == "__main__":
    import sys
    if "--small" in sys.argv:
        small_account()
    else:
        yrs = int(sys.argv[sys.argv.index("--years") + 1]) if "--years" in sys.argv else 1
        wkly = "--weekly" in sys.argv
        name = "backtest.json" if yrs == 1 and not wkly else f"backtest_{yrs}y{'_weekly' if wkly else ''}.json"
        main(years=yrs, weekly=wkly, out=name)
