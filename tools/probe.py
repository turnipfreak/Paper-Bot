import yfinance as yf, json
cands = ["SLVR.DE","SILV.L","SILV.MI","PHAG.DE","VZLC.DE","PPFB.DE","XAD5.DE","SSLN.L","PHAG.L","PHAG.AS","OD7F.DE","BRNT.L","BRNT.MI","OD7F.F"]
out = {}
for t in cands:
    try:
        h = yf.Ticker(t).history(period="1y")["Close"].dropna()
        info = {}
        try:
            fi = yf.Ticker(t).fast_info; info = {"currency": fi.get("currency"), "exchange": fi.get("exchange")}
        except Exception: pass
        n = len(h)
        out[t] = {"days": n, "last": round(float(h.iloc[-1]),4) if n else None, "last_date": str(h.index[-1].date()) if n else None, **info}
        try: out[t]["name"] = yf.Ticker(t).info.get("longName")
        except Exception: pass
    except Exception as e:
        out[t] = {"error": str(e)[:100]}
open("state/probe.json","w").write(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
