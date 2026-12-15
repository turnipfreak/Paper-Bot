"""
News vs price: measures every collected headline against the hourly price log.

For each news source and each time window (1 hour, 4 hours, 1 day, 3 days):
  - how many headlines had a good or bad score for an asset
  - how often the price then moved the way the headline suggested ("right direction")
  - the average price move after good headlines, and after bad ones
  - the gap between the two: the bigger and more consistent, the more useful the source

Headlines are RE-SCORED with your current keywords every time (trust: 0 feeds are
still graded here, they just never affect trades),
so when you change config.yaml the whole history is re-measured.
Results go to state/analysis.json and the dashboard. Run by hand: python analyse.py
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import timedelta

import tradebot as tb
from tradebot import iso, load_json, now_utc, parse_iso, save_json

WINDOWS = {"1h": 1, "4h": 4, "1d": 24, "3d": 72}
MIN_SAMPLE = 20     # below this many checked headlines, results are flagged as too early to trust


def price_at_or_before(series, t, max_gap_h=2):
    """(time, price, open) of the last logged point at or before t, if recent enough."""
    times = series[0]
    i = bisect_right(times, t) - 1
    if i >= 0 and t - times[i] <= timedelta(hours=max_gap_h):
        return series[0][i], series[1][i], series[2][i]
    return None


def next_open_point(series, t, max_wait_h):
    """(time, price) of the first point at or after t when the market was actually open."""
    times, vals, opens = series
    i = bisect_left(times, t)
    while i < len(times) and times[i] - t <= timedelta(hours=max_wait_h):
        if opens[i]:
            return times[i], vals[i]
        i += 1
    return None


def collect_headlines():
    seen, out = set(), []
    for h in tb.all_archived_headlines() + load_json("headlines.json", []):
        if h["key"] in seen:
            continue
        seen.add(h["key"])
        out.append(h)
    return out


def main(quiet=False):
    cfg = tb.load_config()
    feeds = {f["name"]: f for f in cfg["feeds"]}
    asset_ids = {a["id"] for a in cfg["assets"]}
    ticker_of = {a["id"]: a["ticker"] for a in cfg["assets"]}
    raw = tb.load_price_log()
    prices = {k: ([x[0] for x in v], [x[1] for x in v], [x[2] for x in v]) for k, v in raw.items() if v}
    now = now_utc()
    heads = collect_headlines()

    # stats[window][source] and per-asset breakdown
    blank = lambda: {"checked": 0, "right": 0, "flat": 0, "good": [], "bad": [], "neutral": []}
    by_src = {w: defaultdict(blank) for w in WINDOWS}
    by_asset = {w: defaultdict(blank) for w in WINDOWS}
    for h in heads:
        t0 = parse_iso(h["seen"])
        feed = feeds.get(h["source"])
        trust = feed.get("trust", 1) if feed else h.get("trust", 1)
        assets_by_id = {a["id"]: a for a in cfg["assets"]}
        targets = (tb.relevant_assets(h["title"], feed, assets_by_id) if feed
                   else [a for a in h["scores"].keys() if a in asset_ids])
        for aid in targets:
            series = prices.get(aid + "|" + ticker_of[aid])   # current ticker only
            if not series:
                continue
            start = price_at_or_before(series, t0)
            if not start:
                continue
            _, p0, was_open = start
            # The clock starts when the market can react. A headline seen on a Saturday is
            # measured from Friday's close (the price when the news arrived) to prices
            # once trading has resumed - never to the same frozen weekend price.
            if was_open:
                clock0 = t0
            else:
                nxt = next_open_point(series, t0, max_wait_h=96)
                if not nxt:
                    continue                 # market hasn't reopened yet - check again later
                clock0 = nxt[0]
            # Direction is graded on the raw score, so watch-only feeds (trust: 0)
            # still get a scorecard. Trust only scales trades, never the direction.
            sc = tb.score_headline(h["title"], aid, cfg["keywords"])[0]
            for w, hrs in WINDOWS.items():
                t1 = clock0 + timedelta(hours=hrs)
                if t1 > now:
                    continue
                # allow for nights and weekends when the market is shut
                end = next_open_point(series, t1, max_wait_h=max(6, hrs) + 66)
                if not end:
                    continue
                mv = (end[1] / p0 - 1) * 100
                for st in (by_src[w][h["source"]], by_asset[w][aid]):
                    if sc > 0:
                        st["good"].append(mv)
                    elif sc < 0:
                        st["bad"].append(mv)
                    else:
                        st["neutral"].append(mv)
                    if sc != 0:
                        if mv == 0:
                            st["flat"] += 1      # no move at all: neither right nor wrong
                            continue
                        st["checked"] += 1
                        if (sc > 0 and mv > 0) or (sc < 0 and mv < 0):
                            st["right"] += 1

    def summarise(table):
        rows = []
        avg = lambda xs: round(sum(xs) / len(xs), 3) if xs else None
        for name, st in table.items():
            g, b = avg(st["good"]), avg(st["bad"])
            rows.append({
                "name": name, "checked": st["checked"], "flat": st["flat"],
                "hit_rate": round(st["right"] / st["checked"] * 100, 1) if st["checked"] else None,
                "avg_after_good": g, "avg_after_bad": b,
                "avg_after_neutral": avg(st["neutral"]),
                "gap": round(g - b, 3) if g is not None and b is not None else None,
                "n_good": len(st["good"]), "n_bad": len(st["bad"]),
                "too_early": st["checked"] < MIN_SAMPLE,
            })
        rows.sort(key=lambda r: (r["too_early"], -(r["gap"] or -99)))
        return rows

    first_price = min((s[0][0] for s in prices.values()), default=None)
    result = {
        "generated": iso(now),
        "headlines_total": len(heads),
        "price_points": sum(len(s[0]) for s in prices.values()),
        "collecting_since": iso(first_price) if first_price else None,
        "min_sample": MIN_SAMPLE,
        "windows": {w: {"by_source": summarise(by_src[w]), "by_asset": summarise(by_asset[w])} for w in WINDOWS},
    }
    save_json("analysis.json", result)
    if not quiet:
        print(f"Analysis: {len(heads)} headlines, {result['price_points']} price points")
        for r in result["windows"]["1d"]["by_source"]:
            print(f"   1 day  {r['name'][:40]:40} checked {r['checked']:4}  right {r['hit_rate']}%  gap {r['gap']}")
    return result


if __name__ == "__main__":
    main()
