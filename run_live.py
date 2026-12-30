"""
One hourly run of the paper-trading bot (fake money).
GitHub runs this every hour; you can also run it yourself: python run_live.py
"""
from datetime import timedelta

import tradebot as tb
from tradebot import iso, load_json, now_utc, parse_iso, save_json

FOLLOW_UP_HOURS = 24          # how long after a headline we check the price
MAX_HEADLINES_KEPT = 3000
GIVE_UP_DAYS = 7              # stop waiting for a follow-up price after this long


def main():
    cfg = tb.load_config()
    now = now_utc()
    stamp = iso(now)
    assets = {a["id"]: a for a in cfg["assets"]}
    tickers = tb.all_tickers(cfg)

    # ---- prices
    daily = tb.fetch_daily(tickers, period="1y")
    latest = tb.fetch_latest(tickers)
    if daily.empty and not latest:
        raise SystemExit("!! Could not get any prices from Yahoo Finance this hour - nothing changed. "
                         "It usually sorts itself out by the next run.")
    if tb.FX_TICKER in latest:
        eurusd = latest[tb.FX_TICKER][0]
    elif tb.FX_TICKER in daily.columns and not daily[tb.FX_TICKER].dropna().empty:
        eurusd = float(daily[tb.FX_TICKER].dropna().iloc[-1])
    else:
        raise SystemExit("!! Could not get the euro/dollar rate this hour - skipping this run.")

    prices_eur, market_open, raw_price = {}, {}, {}
    for aid, a in assets.items():
        t = a["ticker"]
        if t in latest:
            p, ts = latest[t]
            market_open[aid] = (now - ts) <= timedelta(minutes=90)
        elif t in daily.columns and not daily[t].dropna().empty:
            p = float(daily[t].dropna().iloc[-1]); market_open[aid] = False
        else:
            print(f"!! no price for {a['name']} ({t}) - check the ticker in config.yaml")
            continue
        raw_price[aid] = p
        prices_eur[aid] = tb.to_eur(p, a["currency"], eurusd)

    # ---- hourly price log (every asset, benchmark and the euro/dollar rate)
    log_rows = [{"asset": aid, "ticker": assets[aid]["ticker"], "price": round(raw_price[aid], 6),
                 "currency": assets[aid]["currency"], "open": market_open.get(aid, False)} for aid in raw_price]
    for b in cfg.get("benchmarks", []):
        if b["ticker"] in latest:
            p_, ts_ = latest[b["ticker"]]
            log_rows.append({"asset": "bench_" + b["id"], "ticker": b["ticker"], "price": round(p_, 6),
                             "currency": b["currency"], "open": (now - ts_) <= timedelta(minutes=90)})
    log_rows.append({"asset": "fx_eurusd", "ticker": tb.FX_TICKER, "price": round(eurusd, 6),
                     "currency": "USD", "open": True})
    tb.append_price_log(stamp, log_rows)

    # ---- news
    headlines = load_json("headlines.json", [])
    known = {h["key"] for h in headlines}
    items, feed_status = tb.fetch_headlines(cfg["feeds"])
    feeds_by_name = {f["name"]: f for f in cfg["feeds"]}
    added = 0
    for it in items:
        key = tb.headline_key(it["source"], it["title"])
        if key in known:
            continue
        pub = it["published"]
        if pub and pub < now - timedelta(days=3):   # ignore old stories on first read
            continue
        feed = feeds_by_name[it["source"]]
        scores, hits = {}, {}
        for aid in tb.relevant_assets(it["title"], feed, assets):
            sc, h = tb.score_headline(it["title"], aid, cfg["keywords"])
            scores[aid], hits[aid] = sc, h
        headlines.append({
            "key": key, "seen": stamp, "published": iso(pub) if pub else None,
            "source": it["source"], "title": it["title"], "link": it["link"],
            "trust": feed.get("trust", 1), "scores": scores, "words": hits,
            "price_at": {aid: raw_price.get(aid) for aid in scores},
            "price_after": {}, "move_pct": {}})
        known.add(key); added += 1

    # follow up older headlines: what did the price do afterwards?
    # Each asset is judged separately, and only once its market has been open again:
    # a weekend price is frozen, so it would make every headline look "wrong" with a 0% move.
    for h in headlines:
        if h.get("followed") or h.get("archived") or not h["scores"]:
            continue
        age = now - parse_iso(h["seen"])
        if age < timedelta(hours=FOLLOW_UP_HOURS):
            continue
        for aid, p0 in h["price_at"].items():
            p1 = raw_price.get(aid)
            if aid not in h["move_pct"] and p0 and p1 and market_open.get(aid):
                h["price_after"][aid] = p1
                h["move_pct"][aid] = round((p1 / p0 - 1) * 100, 3)
        pending = [aid for aid, p0 in h["price_at"].items() if p0 and aid not in h["move_pct"]]
        if not pending or age > timedelta(days=GIVE_UP_DAYS):
            h["followed"] = True           # all done (or waited a week with no usable price)
    # permanent monthly archive: a headline is filed once its 24h follow-up is done
    # (or straight away if it scored nothing). Nothing is ever deleted from the archive.
    to_archive = {}
    for h in headlines:
        if h.get("archived"):
            continue
        if h.get("followed") or not h["scores"] or not h["price_at"]:
            h["archived"] = True
            rec = {k: v for k, v in h.items() if k != "archived"}
            to_archive.setdefault(h["seen"][:7], []).append(rec)
    for month, recs in to_archive.items():
        tb.append_jsonl(tb.ARCHIVE / f"headlines-{month}.jsonl", recs)
    # the working list stays short (dashboard + news brake); anything trimmed is already archived
    keep = [h for h in headlines if not h.get("archived")]
    if len(headlines) > MAX_HEADLINES_KEPT:
        room = max(MAX_HEADLINES_KEPT - len(keep), 0)
        done = [h for h in headlines if h.get("archived")]
        headlines = (done[-room:] if room else []) + keep
    headlines.sort(key=lambda h: h["seen"])
    scores24 = tb.news_scores(headlines, cfg, now)

    # ---- portfolio
    pf = load_json("portfolio.json", None)
    if pf is None:
        pf = {"cash": float(cfg["starting_cash_eur"]), "positions": {}, "started": stamp,
              "start_benchmarks": {}}
    equity_log = load_json("equity.json", [])
    trades = load_json("trades.json", [])
    decisions = []

    # benchmarks: remember starting prices, then track % change
    bench_now = {}
    for b in cfg.get("benchmarks", []):
        t = b["ticker"]
        p = latest[t][0] if t in latest else (
            float(daily[t].dropna().iloc[-1]) if t in daily.columns and not daily[t].dropna().empty else None)
        if p is None:
            continue
        pf["start_benchmarks"].setdefault(b["id"], p)
        bench_now[b["id"]] = round((p / pf["start_benchmarks"][b["id"]] - 1) * 100, 3)

    equity_before = tb.portfolio_value(pf, prices_eur)
    today = stamp[:10]
    day_start = next((e["equity"] for e in equity_log if e["time"][:10] == today), equity_before)
    day_change = (equity_before / day_start - 1) * 100
    loss_limit_hit = day_change <= -cfg["risk"]["daily_loss_limit_pct"]

    # ---- automatic stop (circuit breaker) and the manual off switch
    risk = cfg["risk"]
    paused = bool(cfg.get("paused"))
    pf["peak"] = max(pf.get("peak", cfg["starting_cash_eur"]), equity_before)
    breaker = pf.get("breaker")
    if breaker and now - parse_iso(breaker) >= timedelta(days=risk.get("cooldown_days", 7)):
        pf.pop("breaker"); breaker = None
        pf["peak"] = equity_before          # fresh start after the cool-down
    cb = risk.get("circuit_breaker_pct")
    if cb and not breaker and equity_before <= pf["peak"] * (1 - cb / 100):
        breaker = pf["breaker"] = stamp
        for aid in list(pf["positions"]):
            if aid in prices_eur:
                trades.append(tb.sell(pf, aid, prices_eur[aid], cfg, stamp,
                                      f"AUTO-STOP: portfolio fell {cb}% below its best - selling everything"))
    if paused:
        status = "PAUSED - you switched trading off in config.yaml (paused: true). Still watching prices and news."
    elif breaker:
        until = parse_iso(breaker) + timedelta(days=risk.get("cooldown_days", 7))
        status = f"AUTO-STOP active since {breaker[:10]} - portfolio fell {cb}% from its best. Buying resumes {iso(until)[:10]}."
    else:
        status = "Trading normally."

    scfg = cfg["strategy"]
    for aid, a in assets.items():
        if not a.get("trade") or aid not in prices_eur:
            continue
        series = daily[a["ticker"]] if a["ticker"] in daily.columns else None
        if series is None:
            continue
        series = series.copy()
        if aid in raw_price:          # make sure the latest price is the last point
            series.iloc[-1] = raw_price[aid] if series.index[-1].date() == now.date() else series.iloc[-1]
        want, why = tb.trend_signal(series, scfg, holding=aid in pf["positions"])
        ns = round(scores24.get(aid, 0.0), 2)
        holding = aid in pf["positions"]
        recent = [h["title"] for h in reversed(headlines)
                  if aid in h["scores"] and now - parse_iso(h["seen"]) < timedelta(hours=24)][:3]
        action, note = "HOLD" if holding else "WAIT", why

        if want is None:
            action = "WAIT"
        elif paused or breaker:
            action, note = ("HOLD" if holding else "WAIT"), ("paused - " if paused else "auto-stop - ") + why
        elif not market_open.get(aid):
            note = "market closed - " + why
        elif holding and (not want):
            trades.append(tb.sell(pf, aid, prices_eur[aid], cfg, stamp, "trend turned down: " + why, recent))
            action = "SELL"
        elif holding and scfg.get("news_sell_score") is not None and ns <= scfg["news_sell_score"]:
            trades.append(tb.sell(pf, aid, prices_eur[aid], cfg, stamp,
                                  f"bad news burst (score {ns}): " + why, recent))
            action = "SELL"
        elif (not holding) and want:
            if loss_limit_hit:
                note = f"daily loss limit hit ({day_change:.1f}%) - no new buys. " + why
            elif ns <= scfg["news_brake_score"]:
                note = f"news brake on (score {ns}) - " + why
                action = "BRAKE"
            else:
                target = equity_before * cfg["risk"]["max_position_pct"] / 100
                amount = min(target, pf["cash"])
                if amount >= cfg["risk"]["min_trade_eur"]:
                    trades.append(tb.buy(pf, aid, prices_eur[aid], amount, cfg, stamp,
                                         "trend up: " + why, recent))
                    action = "BUY"
                else:
                    note = "not enough cash - " + why
        decisions.append({"asset": aid, "name": a["name"], "action": action, "note": note,
                          "news_score_24h": ns, "market_open": bool(market_open.get(aid)),
                          "price": round(raw_price.get(aid, 0), 4), "currency": a["currency"]})

    equity = tb.portfolio_value(pf, prices_eur)
    equity_log.append({"time": stamp, "equity": round(equity, 2), "cash": round(pf["cash"], 2),
                       "bot_pct": round((equity / cfg["starting_cash_eur"] - 1) * 100, 3),
                       "benchmarks_pct": bench_now})
    pf["last_run"] = stamp
    pf["last_prices_eur"] = {k: round(v, 4) for k, v in prices_eur.items()}

    save_json("portfolio.json", pf)
    save_json("equity.json", equity_log)
    save_json("trades.json", trades)
    save_json("headlines.json", headlines)
    save_json("latest_run.json", {"time": stamp, "status": status, "decisions": decisions, "feeds": feed_status,
                                  "news_scores_24h": scores24, "eurusd": eurusd,
                                  "new_headlines": added})

    print(f"{stamp}  equity EUR {equity:,.2f}  ({added} new headlines)  {status}")
    for d in decisions:
        print(f"  {d['action']:6} {d['name']}: {d['note']}  [news {d['news_score_24h']}]")
    for name, st in feed_status.items():
        if not st["ok"]:
            print(f"  !! feed failed: {name}: {st['error']}")

    # first run: also replay the past year
    if not (tb.STATE / "backtest.json").exists():
        import run_backtest
        run_backtest.main()

    # grid test (fake money, separate pot) - a problem here never stops the main bot
    try:
        import grid
        grid.run(cfg)
    except (Exception, SystemExit) as ex:
        print("!! grid test failed this hour (main bot unaffected):", str(ex)[:300])

    # half-and-half test (fake money, separate pot) - same rule: never stops the main bot
    try:
        import halfgrid
        halfgrid.run(cfg)
    except (Exception, SystemExit) as ex:
        print("!! half-and-half test failed this hour (main bot unaffected):", str(ex)[:300])

    # volatility test (fake money, separate pot) - same rule: never stops the main bot
    try:
        import voltest
        voltest.run(cfg, latest=latest, eurusd=eurusd)
    except (Exception, SystemExit) as ex:
        print("!! volatility test failed this hour (main bot unaffected):", str(ex)[:300])

    # world fund pot (fake money, the yardstick) - runs last so it can compare with the others
    try:
        import worldpot
        worldpot.run(cfg)
    except (Exception, SystemExit) as ex:
        print("!! world fund pot failed this hour (main bot unaffected):", str(ex)[:300])

    import analyse
    analyse.main(quiet=True)

    import dashboard
    dashboard.build()


if __name__ == "__main__":
    main()
