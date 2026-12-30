"""Builds docs/index.html - the bot's dashboard page (GitHub Pages serves it)."""
import json
from collections import defaultdict

import tradebot as tb
from tradebot import load_json


def source_scorecard(headlines):
    """For each news source: when its headlines were positive or negative,
    did the price move that way over the next 24 hours?"""
    stats = defaultdict(lambda: {"headlines": 0, "scored": 0, "right": 0, "moves_bull": [], "moves_bear": []})
    for h in headlines:
        st = stats[h["source"]]
        st["headlines"] += 1
        for aid, sc in h["scores"].items():
            mv = h["move_pct"].get(aid)
            if mv is None or sc == 0 or mv == 0:
                continue
            st["scored"] += 1
            if (sc > 0 and mv > 0) or (sc < 0 and mv < 0):
                st["right"] += 1
            (st["moves_bull"] if sc > 0 else st["moves_bear"]).append(mv)
    rows = []
    for src, st in stats.items():
        avg = lambda xs: round(sum(xs) / len(xs), 2) if xs else None
        rows.append({"source": src, "headlines": st["headlines"], "scored": st["scored"],
                     "hit_rate": round(st["right"] / st["scored"] * 100) if st["scored"] else None,
                     "avg_move_after_good": avg(st["moves_bull"]),
                     "avg_move_after_bad": avg(st["moves_bear"])})
    rows.sort(key=lambda r: (-(r["scored"]), r["source"]))
    return rows


def grid_data(cfg):
    """What the dashboard needs from the grid test (only coins still in config.yaml)."""
    g = cfg.get("grid") or {}
    if not g.get("enabled"):
        return None
    active = [c["id"] for c in g.get("coins") or []]
    st = load_json("grid.json", None)
    coins = []
    if st:
        for cid in active:
            c = st["coins"].get(cid)
            if not c:
                continue
            price = c.get("last_price", c["start_price"])
            units = sum(r["units"] for r in c["rungs"])
            coins.append({"id": cid, "name": c["name"], "price": price, "cash": c["cash"],
                          "units": units, "value": c["cash"] + units * price,
                          "start_cash": c["start_cash"], "start_price": c["start_price"],
                          "round_trips": c["round_trips"], "profit_eur": c["profit_eur"], "stops": c["stops"],
                          "stopped_until": c.get("stopped_until"), "paused": c.get("paused"), "started": c["started"],
                          "rungs": c["rungs"]})
    return {"coins": coins,
            "equity": (st or {}).get("equity", [])[-2000:],
            "trades": [t for t in (st or {}).get("trades", []) if t["coin"] in active][-60:],
            "last_run": (st or {}).get("last_run"),
            "backtest": load_json("grid_backtest.json", None),
            "spacing_pct": g.get("spacing_pct")}


def safe_grid_data(cfg):
    """A broken grid setting or grid file must never stop the dashboard (or the main bot)."""
    try:
        return grid_data(cfg)
    except Exception as ex:
        print("!! dashboard: could not show the grid test:", str(ex)[:200])
        return None


def vol_data(cfg):
    """What the dashboard needs from the volatility test (None = switched off)."""
    if not (cfg.get("voltest") or {}).get("enabled"):
        return None
    st = load_json("voltest.json", None)
    if st:
        st = dict(st, equity=st["equity"][-2000:], trades=st["trades"][-60:])
    return {"live": st, "backtest": load_json("voltest_backtest.json", None)}


def half_data(cfg):
    """What the dashboard needs from the half-and-half test (None = switched off)."""
    if not (cfg.get("halfgrid") or {}).get("enabled"):
        return None
    st = load_json("halfgrid.json", None)
    if st:
        st = {"equity": st["equity"][-2000:], "coins": list(st["coins"].values())}
    return {"live": st, "backtest": load_json("halfgrid_backtest.json", None)}


def world_data(cfg):
    """What the dashboard needs from the world fund pot (None = switched off)."""
    if not (cfg.get("worldpot") or {}).get("enabled"):
        return None
    st = load_json("worldpot.json", None)
    if st:
        st = dict(st, equity=st["equity"][-2000:])
    return {"live": st, "backtest": load_json("worldpot_backtest.json", None)}


def build():
    cfg = tb.load_config()
    names = {a["id"]: a["name"] for a in cfg["assets"]}
    pf = load_json("portfolio.json", {"cash": cfg["starting_cash_eur"], "positions": {}})
    data = {
        "names": names,
        "start_cash": cfg["starting_cash_eur"],
        "portfolio": pf,
        "equity": load_json("equity.json", [])[-2000:],
        "trades": load_json("trades.json", [])[-200:],
        "latest": load_json("latest_run.json", {}),
        "backtest": load_json("backtest.json", None),
        "backtest_small": load_json("backtest_small.json", None),
        "scorecard": source_scorecard(load_json("headlines.json", [])),
        "analysis": load_json("analysis.json", None),
        "headlines": load_json("headlines.json", [])[-60:],
        "bench_names": {b["id"]: b["name"] for b in cfg.get("benchmarks", [])},
        "grid": safe_grid_data(cfg),
        "vol": vol_data(cfg),
        "half": half_data(cfg),
        "world": world_data(cfg),
    }
    tb.DOCS.mkdir(exist_ok=True)
    html = TEMPLATE.replace("__DATA__", json.dumps(data, default=str).replace("</", "<\\/"))
    (tb.DOCS / "index.html").write_text(html, encoding="utf-8")
    print("dashboard written to docs/index.html")


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Paper Trading Bot</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
:root{--bg:#f6f5f1;--card:#fff;--ink:#1d1d1b;--muted:#6b6a65;--line:#e4e2db;--up:#1f7a4d;--down:#b3261e;--accent:#2b59c3}
*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--ink)}
main{max-width:1080px;margin:0 auto;padding:20px 16px 60px}
h1{font-size:22px;margin:0}h2{font-size:16px;margin:0 0 10px}
.sub{color:var(--muted);font-size:13px}
.banner{background:#fff4d6;border:1px solid #edd9a3;padding:8px 12px;border-radius:8px;font-size:13px;margin:12px 0 18px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:16px}
.tile .k{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.04em}.tile .v{font-size:24px;font-weight:600;margin-top:2px}
.up{color:var(--up)}.down{color:var(--down)}
table{width:100%;border-collapse:collapse;font-size:13.5px}th,td{text-align:left;padding:7px 6px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:12px}
.pill{display:inline-block;padding:1px 8px;border-radius:99px;font-size:12px;font-weight:600;background:#eee}
.BUY{background:#dcefe4;color:var(--up)}.SELL{background:#f6dcda;color:var(--down)}.BRAKE{background:#fff0c7;color:#7a5a00}
.small{font-size:12px;color:var(--muted)}.scroll{overflow-x:auto}
canvas{max-height:300px}
a{color:var(--accent)}
</style></head><body><main>
<h1>Paper Trading Bot</h1>
<div class="sub" id="updated"></div>
<div class="banner">Fake money only. This is a learning experiment, not financial advice. It never places real trades.</div>

<div class="card" id="status" style="font-weight:600"></div>
<div class="grid" id="tiles"></div>

<div class="card"><h2>Live: bot vs. benchmarks (% since start)</h2><canvas id="liveChart"></canvas>
<div class="small" id="liveNote"></div></div>

<div class="card scroll"><h2>Latest decisions</h2><table id="decisions"></table></div>
<div class="card scroll"><h2>Holdings</h2><table id="holdings"></table></div>

<div class="card" id="worldCard" style="display:none"><h2>World fund pot: the yardstick (separate fake pot)</h2>
<div class="small" style="margin-bottom:8px">The same amount every month into one broad world share fund, never sold. Fake money. Every other test has to beat this to be worth the effort. It's a yardstick, not a tip.</div>
<div class="grid" id="worldTiles"></div><div class="small" id="worldNow"></div>
<canvas id="worldChart"></canvas>
<h2 style="font-size:15px;margin:16px 0 6px">Is each test beating the fund?</h2><div class="scroll"><table id="worldBeat"></table></div>
<h2 style="font-size:15px;margin:16px 0 6px">Paying in monthly over past years</h2><div class="scroll"><table id="worldBt"></table></div><div class="small" id="worldBtNote"></div></div>

<div class="card" id="gridCard" style="display:none"><h2>Grid test: buy the dip, sell the bounce (separate fake pot)</h2>
<div class="small" style="margin-bottom:8px">The same ladder you can run by hand on Revolut X with limit orders. Buy rungs sit below the price; each rung that buys sells one step higher. Fake money, no fees (Revolut X limit orders are free). Ignores news and trends.</div>
<div class="grid" id="gridTiles"></div>
<canvas id="gridChart"></canvas>
<div class="scroll" id="gridLadders"></div>
<h2 style="font-size:15px;margin:16px 0 6px">Grid trades</h2><div class="scroll"><table id="gridTrades"></table></div>
<h2 style="font-size:15px;margin:16px 0 6px">Would it have worked? Replay of the past months</h2>
<div class="scroll"><table id="gridBt"></table></div><div class="small" id="gridBtNote"></div></div>

<div class="card" id="halfCard" style="display:none"><h2>Half-and-half test: hold some, grid the rest (separate fake pot)</h2>
<div class="small" style="margin-bottom:8px">Half of each coin is bought and held, half runs the grid. All three versions started at the same moment with the same money. Half-and-half always lands between the other two; the question is whether the smaller dips are worth it. Fake money.</div>
<div class="grid" id="halfTiles"></div>
<canvas id="halfChart"></canvas>
<h2 style="font-size:15px;margin:16px 0 6px">Would it have worked? Replay of the past year</h2>
<div class="scroll"><table id="halfBt"></table></div><div class="small" id="halfBtNote"></div></div>

<div class="card" id="volCard" style="display:none"><h2>Volatility test: buy calm, sell wild (separate fake pot)</h2>
<div class="small" style="margin-bottom:8px">An idea from Francis Hunt (The Market Sniper), simplified. Rank 0 = the calmest the price has been in a year, 100 = the wildest. Fake money, no borrowing. Ignores news and trends.</div>
<div class="grid" id="volTiles"></div><div class="small" id="volNow"></div>
<canvas id="volChart"></canvas>
<h2 style="font-size:15px;margin:16px 0 6px">Volatility test trades</h2><div class="scroll"><table id="volTrades"></table></div>
<h2 style="font-size:15px;margin:16px 0 6px">Would it have worked? Replay of the past years</h2>
<div class="scroll"><table id="volBt"></table></div><div class="small" id="volBtNote"></div></div>

<div class="card scroll"><h2>News source scorecard</h2>
<div class="small" style="margin-bottom:8px">When a source's headline looked good or bad for an asset, did the price move that way over the next 24 hours? 50% is a coin flip. Needs a few weeks of data before it means anything.</div>
<table id="scorecard"></table></div>

<div class="card"><h2>News vs price: which feeds actually matter?</h2>
<div class="small" style="margin-bottom:8px">Every headline the bot has collected, re-scored with your current keywords, measured against the hourly price log.
"Right direction" over 50% beats a coin flip. "Gap" = average move after good headlines minus after bad ones &ndash; a big, positive gap is what a useful source looks like.
Greyed rows have fewer than <span id="minS"></span> checked headlines, too early to trust.</div>
<div id="winBtns" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px"></div>
<div class="small" id="anMeta"></div>
<div class="scroll"><h2 style="font-size:14px;margin:10px 0 4px">By news source</h2><table id="anSrc"></table></div>
<div class="scroll"><h2 style="font-size:14px;margin:14px 0 4px">By asset (all sources together)</h2><table id="anAsset"></table></div>
<div class="small" style="margin-top:8px">The raw data is in the repository: <b>state/prices/</b> (hourly prices, CSV &ndash; opens in Google Sheets) and <b>state/archive/</b> (every headline, one file per month).</div></div>

<div class="card scroll"><h2>Trades</h2><table id="trades"></table></div>

<div class="card"><h2>Past-year replay (backtest)</h2><div id="btSummary"></div><canvas id="btChart"></canvas>
<div class="scroll"><table id="btTable"></table></div><div class="small" id="btNote"></div>
<h2 style="font-size:15px;margin:18px 0 6px">Same year with a small account (EUR 200)</h2>
<div class="scroll"><table id="btSmall"></table></div><div class="small" id="btSmallNote"></div></div>

<div class="card scroll"><h2>Recent headlines</h2><table id="headlines"></table></div>
<div class="card scroll"><h2>Feed status (last run)</h2><table id="feeds"></table></div>
</main>
<script>
const D = __DATA__;
const N = id => D.names[id] || id;
const eur = v => "€" + Number(v).toLocaleString("en-GB",{minimumFractionDigits:2,maximumFractionDigits:2});
const pct = v => v==null ? "–" : `<span class="${v>=0?'up':'down'}">${v>=0?'+':''}${Number(v).toFixed(2)}%</span>`;
const esc = s => String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmtT = t => t ? t.replace("T"," ").replace("Z"," UTC") : "";
const table = (id, head, rows) => document.getElementById(id).innerHTML =
  "<tr>"+head.map(h=>`<th>${h}</th>`).join("")+"</tr>" + (rows.length? rows.map(r=>"<tr>"+r.map(c=>`<td>${c}</td>`).join("")+"</tr>").join("") : `<tr><td colspan="${head.length}" class="small">Nothing yet.</td></tr>`);

const eq = D.equity, last = eq[eq.length-1];
document.getElementById("updated").textContent = last ? "Last run: " + fmtT(last.time) + " · started " + fmtT(D.portfolio.started) : "No runs yet";
const tiles = [];
if (last){
  tiles.push(["Fake portfolio", eur(last.equity)]);
  tiles.push(["Bot return", pct(last.bot_pct)]);
  for (const [k,v] of Object.entries(last.benchmarks_pct||{})) tiles.push([(D.bench_names[k]||k), pct(v)]);
  tiles.push(["Cash", eur(last.cash)]);
}
document.getElementById("tiles").innerHTML = tiles.map(([k,v])=>`<div class="card tile" style="margin:0"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");

const palette = ["#2b59c3","#c27c0e","#5b8c5a","#8e44ad","#b3261e","#16a085"];
if (eq.length){
  const ds = [{label:"Bot", data:eq.map(e=>e.bot_pct), borderColor:palette[0], borderWidth:2.5, pointRadius:0, tension:.2}];
  Object.keys(last.benchmarks_pct||{}).forEach((k,i)=>ds.push({label:D.bench_names[k]||k, data:eq.map(e=>(e.benchmarks_pct||{})[k]??null), borderColor:palette[i+1], borderWidth:1.5, pointRadius:0, tension:.2, borderDash:[4,3]}));
  if (window.Chart) new Chart(document.getElementById("liveChart"),{type:"line",data:{labels:eq.map(e=>e.time.slice(5,16).replace("T"," ")),datasets:ds},
    options:{interaction:{mode:"index",intersect:false},scales:{x:{ticks:{maxTicksLimit:8}},y:{ticks:{callback:v=>v+"%"}}},plugins:{legend:{labels:{boxWidth:12}}}}});
  document.getElementById("liveNote").textContent = eq.length < 24 ? "Just started – give it a few weeks before reading anything into this." : "";
}

const L = D.latest || {};
{const st=document.getElementById("status"); st.textContent = "Status: " + (L.status || "waiting for first run");
 if (L.status && !L.status.startsWith("Trading")) {st.style.background="#fff0c7"; st.style.borderColor="#edd9a3";}}
table("decisions",["Asset","Action","Why","News (24h)","Market"],(L.decisions||[]).map(d=>[
  esc(d.name), `<span class="pill ${d.action}">${d.action}</span>`, esc(d.note), d.news_score_24h, d.market_open?"open":"closed"]));

const lp = D.portfolio.last_prices_eur||{};
table("holdings",["Asset","Since","Cost","Value now","Gain"],Object.entries(D.portfolio.positions||{}).map(([id,p])=>{
  const val = p.units*(lp[id]||0); const g=(val/p.cost_eur-1)*100;
  return [esc(N(id)), fmtT(p.since).slice(0,16), eur(p.cost_eur), eur(val), pct(g)];}));

table("scorecard",["Source","Headlines","Checked","Right direction","Avg move after good news","Avg move after bad news"],
  D.scorecard.map(r=>[esc(r.source), r.headlines, r.scored, r.hit_rate==null?"–":r.hit_rate+"%", pct(r.avg_move_after_good), pct(r.avg_move_after_bad)]));

table("trades",["Time","Asset","","Value","Fee","Profit","Reason & headlines at the time"],D.trades.slice().reverse().map(t=>[
  fmtT(t.time).slice(0,16), esc(N(t.asset)), `<span class="pill ${t.side}">${t.side}</span>`, eur(t.value_eur), eur(t.fee_eur),
  t.pnl_eur==null?"":`<span class="${t.pnl_eur>=0?'up':'down'}">${eur(t.pnl_eur)}</span>`,
  esc(t.reason) + ((t.headlines||[]).length? "<div class='small'>• "+t.headlines.map(esc).join("<br>• ")+"</div>":"")]));

const G = D.grid;
if (G){
  document.getElementById("gridCard").style.display = "";
  const tot = G.coins.reduce((a,c)=>a+c.value,0), st = G.coins.reduce((a,c)=>a+c.start_cash,0);
  const hold = G.coins.reduce((a,c)=>a+c.start_cash/c.start_price*c.price,0);
  const trips = G.coins.reduce((a,c)=>a+c.round_trips,0), banked = G.coins.reduce((a,c)=>a+c.profit_eur,0);
  const gt = st ? [["Grid pot now", eur(tot)], ["Grid return", pct((tot/st-1)*100)], ["Just holding instead", pct((hold/st-1)*100)],
                   ["Round trips", trips], ["Profit banked", `<span class="${banked>=0?'up':'down'}">${eur(banked)}</span>`]]
                : [["Grid test", "starts on the next run"]];
  document.getElementById("gridTiles").innerHTML = gt.map(([k,v])=>`<div class="card tile" style="margin:0"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");
  if (G.equity.length > 1 && window.Chart) new Chart(document.getElementById("gridChart"),{type:"line",data:{labels:G.equity.map(e=>e.time.slice(5,16).replace("T"," ")),
    datasets:[{label:"Grid",data:G.equity.map(e=>e.value),borderColor:palette[0],borderWidth:2.5,pointRadius:0,tension:.2},
              {label:"Just holding",data:G.equity.map(e=>e.hold_value),borderColor:palette[1],borderWidth:1.5,pointRadius:0,tension:.2,borderDash:[4,3]}]},
    options:{interaction:{mode:"index",intersect:false},scales:{x:{ticks:{maxTicksLimit:8}},y:{ticks:{callback:v=>"€"+v}}},plugins:{legend:{labels:{boxWidth:12}}}}});
  else document.getElementById("gridChart").style.display = "none";
  const px = v => "€" + Number(v).toLocaleString("en-GB",{maximumFractionDigits: v<10?4:2});
  document.getElementById("gridLadders").innerHTML = G.coins.map(c=>{
    const rows = c.rungs.slice().reverse().map((r,j)=>{const i=c.rungs.length-j;
      return `<tr><td>Rung ${i}</td><td>${px(r.buy)}</td><td>${px(r.sell)}</td><td>${r.units>0?`<span class="pill BUY">holding</span> ${r.units.toFixed(6)} (paid ${eur(r.cost)})`:`<span class="small">waiting to buy</span>`}</td></tr>`;}).join("");
    const rest = c.stopped_until ? `<div class="small down">Resting after a safety stop until ${fmtT(c.stopped_until).slice(0,16)}.</div>` : (c.paused ? `<div class="small">Paused: the price is below its recent average, so it is buying nothing new.</div>` : "");
    return `<h2 style="font-size:14px;margin:14px 0 4px">${esc(c.name)} &ndash; price now ${px(c.price)} · cash ${eur(c.cash)} · ${c.round_trips} round trips · banked ${eur(c.profit_eur)}</h2>${rest}
      <table><tr><th></th><th>Buys at</th><th>Then sells at</th><th>Status</th></tr>${rows}</table>`;}).join("");
  table("gridTrades",["Time","Coin","","Price","Value","Profit","What happened"],G.trades.slice().reverse().map(t=>[
    fmtT(t.time).slice(0,16), esc(N(t.coin)), `<span class="pill ${t.side==='BUY'?'BUY':(t.side==='SELL'?'SELL':'')}">${esc(t.side)}</span>`,
    px(t.price), t.value_eur==null?"":eur(t.value_eur), t.pnl_eur==null?"":`<span class="${t.pnl_eur>=0?'up':'down'}">${eur(t.pnl_eur)}</span>`, esc(t.note)]));
  const GB = G.backtest;
  if (GB){
    const rows = [];
    GB.coins.forEach(c=>c.rows.forEach(r=>rows.push([(r.your_setting?"<b>":"")+esc(c.name)+(r.your_setting?"</b>":""), r.spacing_pct+"%"+(r.your_setting?" <span class='small'>(your setting)</span>":(GB.coins[0].rows.some(q=>q.pause_below_days)&&!r.pause_below_days?" <span class='small'>(old rule, no pause)</span>":"")),
      eur(r.final_eur)+` <span class="small">from ${eur(c.cash_eur)}</span>`, pct(r.return_pct), pct(r.hold_return_pct), r.round_trips, r.stops, `<span class="down">${r.worst_dip_pct}%</span>`])));
    table("gridBt",["Coin","Gap between rungs","Ended with","Grid return","Just holding","Round trips","Safety stops","Worst dip"],rows);
    document.getElementById("gridBtNote").textContent = (GB.coins[0]?GB.coins[0].period+". ":"") + GB.note;
  }
}

const WF = D.world;
if (WF){
  document.getElementById("worldCard").style.display = "";
  const S = WF.live, paid = S && S.payments.length;
  const wt = paid ? [["Paid in", eur(S.paid_in)], ["Worth now", eur(S.value)], ["Gain or loss", pct((S.value/S.paid_in-1)*100)], ["Payments", S.payments.length]]
                  : [["World fund pot", "waiting for first payment"]];
  document.getElementById("worldTiles").innerHTML = wt.map(([k,v])=>`<div class="card tile" style="margin:0"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");
  if (S) document.getElementById("worldNow").textContent = S.name + ". " + S.next_note;
  if (paid && S.equity.length > 1 && window.Chart) new Chart(document.getElementById("worldChart"),{type:"line",data:{labels:S.equity.map(e=>e.time.slice(5,16).replace("T"," ")),
    datasets:[{label:"Worth",data:S.equity.map(e=>e.value),borderColor:palette[0],borderWidth:2.5,pointRadius:0,tension:.2},
              {label:"Paid in",data:S.equity.map(e=>e.paid_in),borderColor:palette[1],borderWidth:1.5,pointRadius:0,borderDash:[4,3]}]},
    options:{interaction:{mode:"index",intersect:false},scales:{x:{ticks:{maxTicksLimit:8}},y:{ticks:{callback:v=>"€"+v}}},plugins:{legend:{labels:{boxWidth:12}}}}});
  else document.getElementById("worldChart").style.display = "none";
  table("worldBeat",["Test","Since","The test","The fund","Beating it?"],(S?S.to_beat:[]).map(r=>[esc(r.name), esc(r.since), pct(r.test_pct), pct(r.fund_pct), r.test_pct>r.fund_pct?"yes":"no"]));
  const WB = WF.backtest;
  if (WB){
    table("worldBt",["Years","Paid in","Ended with","Gain","Lowest point vs paid in","Fund's biggest fall"],
      WB.rows.map(r=>[r.years, eur(r.paid_in), eur(r.value), pct(r.gain_pct), `<span class="down">${r.worst_vs_paid_pct}%</span>`, `<span class="down">${r.fund_worst_fall_pct}%</span>`]));
    document.getElementById("worldBtNote").textContent = WB.note;
  }
}

const HF = D.half;
if (HF){
  document.getElementById("halfCard").style.display = "";
  const E = HF.live ? HF.live.equity : [], last = E[E.length-1];
  const ht = last ? [["Half-and-half", last.half], ["Grid only", last.grid], ["Just holding", last.hold]].map(([k,v])=>[k, `${eur(v)} <span class="small">${pct((v/last.start-1)*100)}</span>`])
                  : [["Half-and-half test", "starts on the next run"]];
  document.getElementById("halfTiles").innerHTML = ht.map(([k,v])=>`<div class="card tile" style="margin:0"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");
  if (E.length > 1 && window.Chart) new Chart(document.getElementById("halfChart"),{type:"line",data:{labels:E.map(e=>e.time.slice(5,16).replace("T"," ")),
    datasets:[["Half-and-half","half"],["Grid only","grid"],["Just holding","hold"]].map(([l,k],i)=>({label:l,data:E.map(e=>e[k]),borderColor:palette[i],borderWidth:i?1.5:2.5,pointRadius:0,tension:.2,borderDash:i?[4,3]:[]}))},
    options:{interaction:{mode:"index",intersect:false},scales:{x:{ticks:{maxTicksLimit:8}},y:{ticks:{callback:v=>"€"+v}}},plugins:{legend:{labels:{boxWidth:12}}}}});
  else document.getElementById("halfChart").style.display = "none";
  const HB = HF.backtest;
  if (HB){
    const dip = v => `<span class="down">${v}%</span>`;
    table("halfBt",["","Dates","Half-and-half","Grid only","Just holding","Worst dip: half","Worst dip: grid","Worst dip: holding"],
      HB.rows.map(r=>[esc(r.name), esc(r.period), pct(r.return_pct.half), pct(r.return_pct.grid), pct(r.return_pct.hold), dip(r.worst_dip_pct.half), dip(r.worst_dip_pct.grid), dip(r.worst_dip_pct.hold)]));
    document.getElementById("halfBtNote").textContent = HB.note;
  }
}

const V = D.vol;
if (V){
  document.getElementById("volCard").style.display = "";
  const S = V.live;
  const vt = S ? [["Pot now", eur(S.value)], ["Return", pct((S.value/S.start_cash-1)*100)], ["Just holding instead", pct((S.hold_value/S.start_cash-1)*100)],
                  ["Volatility rank", S.rank+" / 100"], ["Now", `<span class="pill ${S.action}">${S.action}</span>`]]
               : [["Volatility test", "starts on the next run"]];
  document.getElementById("volTiles").innerHTML = vt.map(([k,v])=>`<div class="card tile" style="margin:0"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");
  if (S) document.getElementById("volNow").textContent = S.name + ": " + S.note;
  if (S && S.equity.length > 1 && window.Chart) new Chart(document.getElementById("volChart"),{type:"line",data:{labels:S.equity.map(e=>e.time.slice(5,16).replace("T"," ")),
    datasets:[{label:"Volatility test",data:S.equity.map(e=>e.value),borderColor:palette[0],borderWidth:2.5,pointRadius:0,tension:.2},
              {label:"Just holding",data:S.equity.map(e=>e.hold_value),borderColor:palette[1],borderWidth:1.5,pointRadius:0,tension:.2,borderDash:[4,3]}]},
    options:{interaction:{mode:"index",intersect:false},scales:{x:{ticks:{maxTicksLimit:8}},y:{ticks:{callback:v=>"€"+v}}},plugins:{legend:{labels:{boxWidth:12}}}}});
  else document.getElementById("volChart").style.display = "none";
  table("volTrades",["Time","","Value","Fee","Profit","Why"],(S?S.trades:[]).slice().reverse().map(t=>[
    fmtT(t.time).slice(0,16), `<span class="pill ${t.side}">${t.side}</span>`, eur(t.value_eur), eur(t.fee_eur),
    t.pnl_eur==null?"":`<span class="${t.pnl_eur>=0?'up':'down'}">${eur(t.pnl_eur)}</span>`, esc(t.reason)]));
  const VB = V.backtest;
  if (VB){
    table("volBt",["Rule","Return","First half","Second half","Worst dip","Round trips (won)","Safety stops","Time invested"],
      VB.rows.map((r,i)=>[(i?"":"<b>")+esc(r.name)+(i?"":"</b>"), pct(r.return_pct), pct(r.first_half_pct), pct(r.second_half_pct),
        `<span class="down">${r.worst_dip_pct}%</span>`, `${r.round_trips} (${r.wins})`, r.stops, r.days_invested_pct+"%"]));
    document.getElementById("volBtNote").textContent = VB.period + ". " + VB.note + (VB.data_warnings.length ? "  DATA WARNING: " + VB.data_warnings.join("; ") : "");
  }
}

const BS = D.backtest_small;
if (BS){
  table("btSmall",["How it's spread","Min fee per order","EUR 200 became","Return","Trades","Fees paid","vs just holding"],
    BS.rows.map(r=>[esc(r.style), eur(r.min_fee_eur), eur(r.final), pct(r.return_pct), r.trades, eur(r.fees_paid_eur), pct(r.hold_all_pct)]));
  document.getElementById("btSmallNote").textContent = BS.note;
}
const A = D.analysis;
if (A){
  document.getElementById("minS").textContent = A.min_sample;
  document.getElementById("anMeta").textContent = `${A.headlines_total} headlines and ${A.price_points} price points collected` + (A.collecting_since? ` since ${fmtT(A.collecting_since).slice(0,10)}.`:".");
  const WL = {"1h":"1 hour later","4h":"4 hours later","1d":"1 day later","3d":"3 days later"};
  const head = ["","Checked","Right direction","Avg move after good","Avg move after bad","Gap"];
  const rowsOf = list => list.map(r=>[ (r.too_early?"<span class='small'>":"<b>")+esc(N(r.name))+(r.too_early?"</span>":"</b>"), r.checked,
     r.hit_rate==null?"–":`<span class="${r.hit_rate>=50?'up':'down'}">${r.hit_rate}%</span>`, pct(r.avg_after_good), pct(r.avg_after_bad), pct(r.gap)]);
  const show = w => {
    document.getElementById("winBtns").innerHTML = Object.keys(WL).map(k=>`<button data-w="${k}" style="min-height:36px;padding:0 12px;border-radius:99px;border:1px solid var(--line);cursor:pointer;${k===w?'background:var(--accent);color:#fff':'background:#fff'}">${WL[k]}</button>`).join("");
    table("anSrc", ["Source"].concat(head.slice(1)), rowsOf(A.windows[w].by_source));
    table("anAsset", ["Asset"].concat(head.slice(1)), rowsOf(A.windows[w].by_asset));
  };
  document.getElementById("winBtns").addEventListener("click", e=>{ if(e.target.dataset.w) show(e.target.dataset.w); });
  show("1d");
}

const B = D.backtest;
if (B){
  document.getElementById("btSummary").innerHTML = `<div class="grid">
   <div class="card tile" style="margin:0"><div class="k">Bot over the year</div><div class="v">${pct(B.return_pct)}</div></div>
   <div class="card tile" style="margin:0"><div class="k">Worst dip</div><div class="v down">${B.max_drawdown_pct}%</div></div>
   <div class="card tile" style="margin:0"><div class="k">Trades</div><div class="v">${B.trades}</div></div>
   <div class="card tile" style="margin:0"><div class="k">Fees paid</div><div class="v">${eur(B.fees_paid_eur)}</div></div></div>
   <div class="small">${esc(B.period)}</div>`;
  const ds = Object.entries(B.curves).map(([k,c],i)=>({label:k,data:c.map(p=>({x:p.date,y:p.equity})),borderColor:palette[i%palette.length],borderWidth:i?1.5:2.5,pointRadius:0,tension:.15,borderDash:i?[4,3]:[]}));
  if (window.Chart) new Chart(document.getElementById("btChart"),{type:"line",data:{datasets:ds},options:{parsing:true,interaction:{mode:"nearest",intersect:false},
    scales:{x:{type:"category",labels:[...new Set(Object.values(B.curves).flatMap(c=>c.map(p=>p.date)))].sort(),ticks:{maxTicksLimit:8}},y:{ticks:{callback:v=>"€"+v.toLocaleString()}}},plugins:{legend:{labels:{boxWidth:12}}}}});
  table("btTable",["Compared with","Return over the year"],[["<b>Bot (paper rules)</b>",pct(B.return_pct)]].concat(B.comparisons.map(c=>[esc(c.name),pct(c.return_pct)])));
  document.getElementById("btNote").textContent = B.note + ((B.data_warnings||[]).length ? "  DATA WARNING: " + B.data_warnings.join("; ") : "");
}

table("headlines",["Seen","Source","Headline","Score","Price after 24h"],D.headlines.slice().reverse().map(h=>[
  fmtT(h.seen).slice(5,16), esc(h.source), `<a href="${esc(h.link)}" target="_blank" rel="noopener">${esc(h.title)}</a>`,
  Object.entries(h.scores).map(([a,s])=>`${esc(N(a))}: ${s>0?'+':''}${s}`).join("<br>"),
  Object.entries(h.move_pct||{}).map(([a,m])=>`${esc(N(a))}: ${pct(m)}`).join("<br>") || "<span class='small'>waiting</span>"]));

table("feeds",["Feed","Status"],Object.entries(L.feeds||{}).map(([n,s])=>[esc(n), s.ok? (s.skipped? `<span class="small">waiting (${esc(s.skipped)})</span>` : `ok (${s.items} items)`) : `<span class="down">failed: ${esc(s.error)}</span>`]));
</script></body></html>
"""

if __name__ == "__main__":
    build()
