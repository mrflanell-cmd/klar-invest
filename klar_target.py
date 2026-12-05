
from collections import defaultdict
def target_study(bars, horizon=30, minimum=10, maximum=250):
    stats=defaultdict(lambda:[0,0,0,0,0.0,0])
    ema={}; closes=[]; red=[]; green=[]; signals=[]
    for i,c in enumerate(bars):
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
        safe=[]
        for j,x in enumerate(post):
            if x["low"]<=s:break
            if j:safe.append(x["high"])
        maxhigh=max([e]+safe)
        candidates={"RR2":e+2*risk}
        for label,seq in (("Alla",bars[:i-2]),("Röda", [x for x in red if x["date"]<a["date"]]),("Gröna",[x for x in green if x["date"]<a["date"]])):
            for k,x in enumerate(reversed(seq[-100:]),1):
                for field in ("open","close","high","low"):candidates[f"{label} {k} {field}"]=x[field]
        for n in range(2,min(200,len(closes))+1):
            candidates[f"SMA {n}"]=sum(closes[-n:])/n
            if len(closes)>=3*n:candidates[f"EMA {n}"]=ema[n]
        split=int(i>=len(bars)*.7)
        for name,t in candidates.items():
            if t<=e:continue
            v=stats[(name,split)]; v[0]+=1; hit=maxhigh>=t; v[1]+=hit; v[2]+=int(t>=e+2*risk); v[3]+=int(hit and t>=e+2*risk); v[4]+=(t-e)/risk; v[5]+=int(hit and t>=e+2*risk)
    return stats,signals
