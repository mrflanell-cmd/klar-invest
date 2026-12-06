
from collections import defaultdict
def target_study(bars, horizon=30, minimum=8, maximum=250):
    stats=defaultdict(lambda:[0,0,0,0,0.0,0,0.0,0,0,0.0])
    ema={}; atr={}; gains={}; losses={}; closes=[]; red=[]; green=[]; signals=[]
    for i,c in enumerate(bars):
        prev=closes[-1] if closes else c["close"]
        delta=c["close"]-prev
        tr=max(c["high"]-c["low"],abs(c["high"]-prev),abs(c["low"]-prev))
        for n in range(2,51):
            for store,value in ((atr,tr),(gains,max(delta,0)),(losses,max(-delta,0))):
                store[n]=value if n not in store else store[n]+(value-store[n])/n
        closes.append(c["close"])
        for n in range(2,201):
            ema[n]=c["close"] if n not in ema else ema[n]+2/(n+1)*(c["close"]-ema[n])
        (red if c["close"]<c["open"] else green if c["close"]>c["open"] else []).append(c)
        if i<2 or i+2*horizon>=len(bars):continue
        a,b=bars[i-2:i]
        if not (a["close"]<a["open"] and b["open"]<a["close"]<b["close"]<=a["open"] and c["close"]>c["open"] and c["close"]>max(a["open"],b["close"])):continue
        e,s=a["open"],a["close"]; risk=e-s
        if not minimum<=e<=maximum:continue
        future=bars[i+1:i+1+horizon]
        fill=next((j for j,x in enumerate(future) if x["low"]<=e),None)
        before=future if fill is None else future[:fill]
        peak=max([c["close"]]+[x["high"] for x in before])
        signals.append({"date":c["date"],"entry":e,"stop":s,"days_to_touch":None if fill is None else fill+1,"pre_peak_r":(peak-e)/risk})
        if fill is None:continue
        # Daily OHLC cannot resolve same-day ordering: exclude entry-day highs, count stop first.
        post=bars[i+1+fill:i+1+fill+horizon]
        safe=[]; safeclose=[]; stopped=False
        for j,x in enumerate(post):
            if x["low"]<=s:stopped=True;break
            if j:safe.append(x["high"]);safeclose.append(x["close"])
        maxhigh=max([e]+safe)
        candidates={"RR2":e+2*risk}
        for label,seq in (("Alla",bars[:i-2]),("Röda", [x for x in red if x["date"]<a["date"]]),("Gröna",[x for x in green if x["date"]<a["date"]])):
            for k,x in enumerate(reversed(seq[-100:]),1):
                for field in ("open","close","high","low"):candidates[f"{label} {k} {field}"]=x[field]
        for n in range(2,min(200,len(closes))+1):
            candidates[f"SMA {n}"]=sum(closes[-n:])/n
            if len(closes)>=3*n:candidates[f"EMA {n}"]=ema[n]
        ma={k:v for k,v in candidates.items() if k.startswith(("EMA ","SMA "))}
        periods=(9,20,50,100,200)
        for kind in ("EMA","SMA"):
            for lo in periods:
                for hi in periods:
                    lower=ma.get(f"{kind} {lo}"); upper=ma.get(f"{kind} {hi}")
                    if lower is not None and upper is not None and lower<c["close"]<upper:
                        candidates[f"Pris över {kind} {lo} under {kind} {hi} → {kind} {hi}"]=upper
        for n in range(5,51):
            if i>=3*n:
                for q in range(1,41):
                    candidates[f"ATR {n} × {q/4:g}"]=e+atr[n]*q/4
        for n in range(2,51):
            if i>=3*n:
                rs=100*gains[n]/(gains[n]+losses[n]) if gains[n]+losses[n] else 50
                bucket=int(min(rs,99.999)//10)*10
                for multiple in (1,2,3,4):
                    candidates[f"RSI {n} {bucket}–{bucket+10} → {multiple}R"]=e+multiple*risk
        split=int(i>=len(bars)*.7)
        for name,t in candidates.items():
            if t<e:
                name="NEDÅT | "+name
                v=stats[(name,split)]
                # Measure downside even after the original stop, separately from executable TP.
                hit=any(x["low"]<=t for x in post[1:])
                v[0]+=1; v[1]+=int(hit); v[4]+=(t-e)/risk
                v[7]+=int(any(x["close"]<=t for x in post[1:]))
                v[8]+=int(stopped)
                v[5]+=int(maxhigh>=e+2*risk)
                continue
            if t==e:continue
            v=stats[(name,split)]; v[0]+=1; hit=maxhigh>=t; v[1]+=hit; v[2]+=int(t>=e+2*risk); v[3]+=int(hit and t>=e+2*risk); v[4]+=(t-e)/risk; v[5]+=int(hit and t>=e+2*risk)
            v[6]+=(t-e)/risk if hit else (-1 if stopped else (post[-1]['close']-e)/risk)
            v[7]+=int(max([e]+safeclose)>=t)
            v[8]+=int(not hit and not stopped)
            if hit:v[9]+=next(j+1 for j,x in enumerate(safe) if x>=t)
    return stats,signals
