"""
Core of the paper-trading bot. FAKE MONEY ONLY - this code never connects
to a broker and cannot place real orders.

Pieces:
  - prices:     daily + hourly prices from Yahoo Finance (via yfinance)
  - news:       RSS feeds from config.yaml, scored with the keyword lists
  - strategy:   trend + momentum rule, with a news brake
  - portfolio:  pretend cash and holdings, saved in state/
  - scorecard:  did each news source's headlines come before real moves?
"""
import hashlib
import json
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state"
DOCS = ROOT / "docs"
DEMO = os.environ.get("BOT_DEMO") == "1"   # offline test mode with made-up data
FX_TICKER = "EURUSD=X"


# ----------------------------------------------------------------- helpers
def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def load_config():
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    ids = [a["id"] for a in cfg["assets"]]
    if len(ids) != len(set(ids)):
        raise SystemExit("config.yaml: two assets share the same id")
    return cfg


def load_json(name, default):
    p = STATE / name
    if p.exists():
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(name, data):
    STATE.mkdir(exist_ok=True)
    tmp = STATE / (name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, default=str)
    tmp.replace(STATE / name)


ARCHIVE = STATE / "archive"
PRICES = STATE / "prices"


def append_jsonl(path, records):
    """Add records to a JSON-lines file (one record per line). Never rewrites old lines."""
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, default=str, ensure_ascii=False) + "\n")


def read_jsonl(path):
    out = []
    if path.exists():
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
    return out


def append_price_log(stamp, rows):
    """Hourly price log, one CSV per month: time, asset, ticker, price, currency, market_open.
    Opens straight into Google Sheets or Excel."""
    PRICES.mkdir(parents=True, exist_ok=True)
    path = PRICES / f"prices-{stamp[:7]}.csv"
    new = not path.exists()
    with open(path, "a", encoding="utf-8") as f:
        if new:
            f.write("time,asset,ticker,price,currency,market_open\n")
        for r in rows:
            f.write(f"{stamp},{r['asset']},{r['ticker']},{r['price']},{r['currency']},{int(r['open'])}\n")


def load_price_log():
    """{"asset_id|ticker": [(utc_datetime, price, market_open), ...]} sorted by time, from every monthly file."""
    import csv
    series = {}
    if not PRICES.exists():
        return series
    for path in sorted(PRICES.glob("prices-*.csv")):
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    key = row["asset"] + "|" + row.get("ticker", "")
                    is_open = str(row.get("market_open", "1")).strip() == "1"
                    series.setdefault(key, []).append((parse_iso(row["time"]), float(row["price"]), is_open))
                except (ValueError, KeyError):
                    pass
    for v in series.values():
        v.sort()
    return series


def all_archived_headlines():
    out = []
    if ARCHIVE.exists():
        for path in sorted(ARCHIVE.glob("headlines-*.jsonl")):
            out.extend(read_jsonl(path))
    return out


def all_tickers(cfg):
    t = [a["ticker"] for a in cfg["assets"]] + [b["ticker"] for b in cfg.get("benchmarks", [])]
    return sorted(set(t + [FX_TICKER]))


# ------------------------------------------------------------------ prices
def _closes_from_download(df, tickers):
    if df is None or df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        closes = df["Close"].copy()
    else:
        closes = df[["Close"]].rename(columns={"Close": tickers[0]})
    return closes


def _daily_index(closes):
    idx = pd.DatetimeIndex(closes.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    closes.index = idx.normalize()
    return closes[~closes.index.duplicated(keep="last")]


def _utc_index(closes):
    idx = pd.DatetimeIndex(closes.index)
    closes.index = idx.tz_convert("UTC") if idx.tz is not None else idx.tz_localize("UTC")
    return closes[~closes.index.duplicated(keep="last")]


def _download_closes(tickers, fix_index, **kw):
    """Download closing prices for many tickers, reliably.
    yfinance's parallel mode makes its downloads fight over a small cache file
    ("database is locked"), and whichever ticker loses comes back empty - which
    is how silver and oil went missing at random. So: no parallel downloads,
    then any ticker that still came back empty is retried on its own."""
    import yfinance as yf
    opts = dict(auto_adjust=True, progress=False, threads=False, **kw)
    closes = _closes_from_download(yf.download(tickers, **opts), tickers)
    if not closes.empty:
        closes = fix_index(closes)
    ok = lambda c, t: t in c.columns and not c[t].dropna().empty
    missing = [t for t in tickers if not ok(closes, t)]
    for attempt in range(2):
        if not missing:
            break
        time.sleep(3)
        still = []
        for t in missing:
            try:
                c = _closes_from_download(yf.download(t, **opts), [t])
            except Exception:
                c = pd.DataFrame()
            if ok(c, t):
                c = fix_index(c[[t]])
                closes = closes.drop(columns=[t], errors="ignore")
                closes = c if closes.empty else closes.join(c, how="outer")
            else:
                still.append(t)
        missing = still
    for t in missing:
        print(f"!! Yahoo Finance gave no prices for {t} (tried 3 times) - check the ticker in config.yaml")
    return closes


def fetch_daily(tickers, period="2y"):
    """Daily closing prices (one column per ticker). Today's row is live during trading."""
    if DEMO:
        return _demo_daily(tickers, period)
    closes = _download_closes(tickers, _daily_index, period=period, interval="1d")
    return closes.sort_index().dropna(how="all")


def fetch_latest(tickers):
    """Latest hourly price and the time of that bar, per ticker: {ticker: (price, utc_datetime)}."""
    if DEMO:
        return _demo_latest(tickers)
    closes = _download_closes(tickers, _utc_index, period="5d", interval="1h")
    out = {}
    for t in tickers:
        if t not in closes.columns:
            continue
        s = closes[t].dropna()
        if s.empty:
            continue
        ts = pd.Timestamp(s.index[-1])
        ts = ts.tz_convert("UTC") if ts.tzinfo else ts.tz_localize("UTC")
        out[t] = (float(s.iloc[-1]), ts.to_pydatetime())
    return out


def to_eur(price, currency, eurusd):
    if currency == "USD":
        return price / eurusd
    return price


# -------------------------------------------------------------------- news
def _has(text, phrase):
    return re.search(r"(?<![a-z])" + re.escape(phrase.lower()) + r"(?![a-z])", text) is not None


def score_headline(title, asset_id, kw):
    """Keyword score of one headline for one asset (before trust weighting)."""
    t = title.lower()
    spec = (kw.get("asset_specific") or {}).get(asset_id) or {}
    s_bull = [w.lower() for w in spec.get("bullish", [])]
    s_bear = [w.lower() for w in spec.get("bearish", [])]
    overridden = set(s_bull + s_bear)
    score, hits = 0, []
    for w in kw.get("bullish", []):
        if w.lower() not in overridden and _has(t, w):
            score += 1; hits.append("+" + w)
    for w in kw.get("bearish", []):
        if w.lower() not in overridden and _has(t, w):
            score -= 1; hits.append("-" + w)
    for w in s_bull:
        if _has(t, w):
            score += 1; hits.append("+" + w)
    for w in s_bear:
        if _has(t, w):
            score -= 1; hits.append("-" + w)
    return score, hits


def _entry_time(e):
    for key in ("published_parsed", "updated_parsed"):
        v = e.get(key)
        if v:
            return datetime(*v[:6], tzinfo=timezone.utc)
    for key in ("published", "updated"):
        v = e.get(key)
        if v:
            try:
                return parsedate_to_datetime(v).astimezone(timezone.utc)
            except Exception:
                pass
    return None


def fetch_headlines(feeds):
    """Read every feed. Returns (items, feed_status). A broken feed is reported, never fatal."""
    if DEMO:
        return _demo_headlines(feeds)
    import feedparser
    import requests
    items, status = [], {}
    headers = {"User-Agent": "Mozilla/5.0 (compatible; paper-trading-bot/1.0)"}
    hour = now_utc().hour
    retries_left = 3               # Google News "slow down" retries allowed per run
    for feed in feeds:
        name = feed["name"]
        every = int(feed.get("every_hours", 1))
        if every > 1 and hour % every != int(feed.get("offset", 0)) % every:
            status[name] = {"ok": True, "items": 0, "skipped": f"reads every {every} hours"}
            continue
        if "gdeltproject.org" in feed["url"]:
            time.sleep(6)          # GDELT asks for at most one request every 5 seconds
        google = "news.google.com" in feed["url"]
        if google:
            time.sleep(2)          # most feeds are Google News searches; asked back-to-back, Google
                                   # starts refusing ("429 Too Many Requests") and the last feeds get nothing
        try:
            r = requests.get(feed["url"], headers=headers, timeout=20)
            if r.status_code == 429 and google and retries_left > 0:
                retries_left -= 1  # told to slow down: wait, then try once more
                time.sleep(15)     # (only a few times per run, so the run can't drag on)
                r = requests.get(feed["url"], headers=headers, timeout=20)
            r.raise_for_status()
            parsed = feedparser.parse(r.content)
            n = 0
            for e in parsed.entries[:50]:
                title = (e.get("title") or "").strip()
                if not title:
                    continue
                items.append({"source": name, "title": title, "link": e.get("link", ""),
                              "published": _entry_time(e)})
                n += 1
            status[name] = {"ok": True, "items": n}
            if n == 0:   # say what came back, so an empty feed can be diagnosed
                status[name]["note"] = (f"HTTP {r.status_code}, {r.headers.get('content-type', '?')}, "
                                        f"{len(r.content)} bytes: " + r.text[:120].replace("\n", " "))
        except Exception as ex:
            status[name] = {"ok": False, "error": str(ex)[:150]}
    return items, status


def relevant_assets(title, feed, assets_by_id):
    """Which of a feed's assets a headline is actually about.
    Feeds with match_topic: true only score an asset if one of its topic words
    appears in the headline (so an oil story doesn't move silver's score)."""
    targets = [a for a in feed.get("assets", []) if a in assets_by_id]
    if not feed.get("match_topic"):
        return targets
    t = title.lower()
    out = []
    for a in targets:
        topics = assets_by_id[a].get("topics") or []
        if topics and any(_has(t, w) for w in topics):
            out.append(a)
    return out


def headline_key(source, title):
    return hashlib.sha1((source + "|" + title.lower()).encode()).hexdigest()[:16]


def news_scores(headlines, cfg, now, hours=24):
    """Trust-weighted headline score per asset over the last `hours`."""
    cutoff = now - timedelta(hours=hours)
    totals = {a["id"]: 0.0 for a in cfg["assets"]}
    seen = set()
    for h in headlines:
        t = parse_iso(h["published"] or h["seen"])
        if t < cutoff:
            continue
        dedup = h["title"].lower()[:80]
        if dedup in seen:
            continue
        seen.add(dedup)
        for aid, sc in h["scores"].items():
            if aid in totals:
                totals[aid] += sc * h.get("trust", 1)
    return totals


# ---------------------------------------------------------------- strategy
def trend_wanted(price, avg, past, holding, buffer=0.0):
    """The trend rule. With a buffer, small wobbles around the average are ignored:
    to BUY, the price must be clearly above its average and clearly up; to SELL, clearly
    below its average or clearly down. In between, the bot leaves things as they are."""
    mom = price / past - 1
    if holding and buffer:
        return price >= avg * (1 - buffer) and mom > -buffer
    return price > avg * (1 + buffer) and mom > buffer


def trend_signal(closes, scfg, holding=False):
    """Return (wants_to_hold, plain-English reason) from daily closes."""
    s = closes.dropna()
    td, md = int(scfg["trend_days"]), int(scfg["momentum_days"])
    if len(s) < max(td, md) + 1:
        return None, f"not enough price history yet ({len(s)} days, needs {max(td, md) + 1})"
    price = float(s.iloc[-1])
    avg = float(s.iloc[-td:].mean())
    mom = price / float(s.iloc[-1 - md]) - 1
    buffer = float(scfg.get("buffer_pct") or 0) / 100
    up = trend_wanted(price, avg, float(s.iloc[-1 - md]), holding, buffer)
    reason = (f"price {price:,.2f} is {'above' if price > avg else 'below'} its {td}-day average "
              f"({avg:,.2f}); {md}-day change {mom:+.1%}")
    if up != (price > avg and mom > 0):
        reason += f" (inside the {buffer:.0%} buffer, so no change)"
    return up, reason


def trade_cost_pct(cfg):
    return (cfg["fees"]["commission_pct"] + cfg["fees"]["spread_pct"]) / 100.0


def trade_fee(value_eur, cfg):
    """Percentage fee, but never less than the broker's minimum fee per order."""
    return max(value_eur * trade_cost_pct(cfg), float(cfg["fees"].get("min_fee_eur", 0)))


def buy(portfolio, aid, price_eur, amount_eur, cfg, when, reason, headlines=None):
    fee = trade_fee(amount_eur, cfg)
    units = (amount_eur - fee) / price_eur
    portfolio["cash"] -= amount_eur
    portfolio["positions"][aid] = {"units": units, "cost_eur": amount_eur, "since": when}
    return {"time": when, "asset": aid, "side": "BUY", "units": round(units, 6),
            "price_eur": round(price_eur, 4), "value_eur": round(amount_eur, 2),
            "fee_eur": round(fee, 2), "reason": reason, "headlines": headlines or []}


def sell(portfolio, aid, price_eur, cfg, when, reason, headlines=None):
    pos = portfolio["positions"].pop(aid)
    gross = pos["units"] * price_eur
    fee = trade_fee(gross, cfg)
    portfolio["cash"] += gross - fee
    pnl = gross - fee - pos["cost_eur"]
    return {"time": when, "asset": aid, "side": "SELL", "units": round(pos["units"], 6),
            "price_eur": round(price_eur, 4), "value_eur": round(gross, 2),
            "fee_eur": round(fee, 2), "pnl_eur": round(pnl, 2), "reason": reason,
            "headlines": headlines or []}


def portfolio_value(portfolio, prices_eur):
    v = portfolio["cash"]
    for aid, pos in portfolio["positions"].items():
        p = prices_eur.get(aid)
        v += pos["units"] * p if p else pos["cost_eur"]
    return v


# ------------------------------------------------------------- demo mode
# Made-up data so the bot can be tested without internet. Never used on GitHub.
def _demo_daily(tickers, period):
    days = 520 if period == "18mo" else 260 * int(period[:-1]) if period.endswith("y") else 260
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=days)
    out = {}
    for t in tickers:
        rng = np.random.default_rng(abs(hash(t)) % (2 ** 32))
        start = {"EURUSD=X": 1.10}.get(t, rng.uniform(5, 120))
        vol = 0.004 if t == FX_TICKER else rng.uniform(0.008, 0.025)
        drift = rng.uniform(-0.0004, 0.0008)
        steps = rng.normal(drift, vol, days)
        out[t] = start * np.exp(np.cumsum(steps))
    return pd.DataFrame(out, index=idx)


def _demo_latest(tickers):
    d = _demo_daily(tickers, "1y")
    ts = now_utc() - timedelta(minutes=30)
    rng = np.random.default_rng(int(time.time()) // 3600)
    return {t: (float(d[t].iloc[-1]) * (1 + rng.normal(0, 0.003)), ts) for t in tickers}


def _demo_headlines(feeds):
    samples = ["Silver prices surge as solar demand hits record high",
               "Oil tumbles on oversupply fears as inventories rise",
               "Fed signals rate hikes may continue into 2027",
               "Tanker attacks near Hormuz lift crude",
               "Greek banks rally after upgrade",
               "Retailer Jumbo beats expectations, raises dividend",
               "Markets steady ahead of jobs data"]
    items = []
    for i, f in enumerate(feeds):
        items.append({"source": f["name"], "title": samples[i % len(samples)] + f" ({i})",
                      "link": "https://example.com", "published": now_utc() - timedelta(hours=i)})
    return items, {f["name"]: {"ok": True, "items": 1} for f in feeds}
