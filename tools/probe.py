import yfinance as yf, json
out={}
for t in ["PHAG.AS","PHAG.L","SLVR.DE","BRNT.MI","BRNT.L","BNO","SLV","SI=F","BZ=F","EURUSD=X"]:
    h=yf.Ticker(t).history(period="18mo",auto_adjust=True)["Close"].dropna()
    h.index=h.index.tz_localize(None) if h.index.tz is not None else h.index
    yr=h[h.index>=h.index[-1]-__import__("pandas").Timedelta(days=365)]
    ch=h.pct_change().abs()
    big=[(str(i.date()),round(float(h.loc[i]),3),round(float(c)*100,1)) for i,c in ch[ch>0.15].items()]
    out[t]={"first":[str(yr.index[0].date()),round(float(yr.iloc[0]),3)],"last":[str(yr.index[-1].date()),round(float(yr.iloc[-1]),3)],
            "year_pct":round((yr.iloc[-1]/yr.iloc[0]-1)*100,1),"min":round(float(yr.min()),3),"max":round(float(yr.max()),3),"jumps_over_15pct":big[:8],
            "monthly":[round(float(x),2) for x in yr.resample("ME").last().values]}
open("state/probe.json","w").write(json.dumps(out,indent=1))
