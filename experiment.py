import pandas as pd, tradebot as tb, grid, run_backtest, worldpot, numpy as np
P=lambda *a:print("RES",*a,flush=True)
cfg=tb.load_config(); coins=grid.settings(cfg)
b=grid.fetch_bars([s["ticker"] for s in coins],"729d")
end=min(d.index[-1] for d in b.values())
for k in range(2):
    e=end-pd.Timedelta(days=365*k); a=e-pd.Timedelta(days=365)
    for name,p in (("old rule",None),("pause",20.0)):
        r=[grid.replay(dict(s,pause_below_days=p),b[s["ticker"]].loc[:e],a) for s in coins]
        P(f"year -{k}",name,"EUR",round(sum(x["final_eur"] for x in r),2),"stops",sum(x["stops"] for x in r),[(x["return_pct"],x["hold_return_pct"],x["worst_dip_pct"]) for x in r])
daily=tb.fetch_daily(tb.all_tickers(cfg),period="2y").sort_index(); orig=tb.load_config
for bf in (0,2):
    def lc(bf=bf):
        c=orig(); c["strategy"]["buffer_pct"]=bf; return c
    tb.load_config=lc
    r=run_backtest.main(out="_x.json",quiet=True,daily=daily); P("daily 1y buffer",bf,r["return_pct"],r["max_drawdown_pct"],r["trades"],r["fees_paid_eur"],[c for c in r["comparisons"] if "Bench" in c["name"]])
tb.load_config=orig
worldpot.backtest(quiet=True); [P(x) for x in tb.load_json("worldpot_backtest.json",{})["rows"]]
