from collections import defaultdict

def target_study(bars, horizon=30, minimum=8, maximum=250):
    stats=defaultdict(lambda:[0]*22)
    signals=[]
    for i in range(102,len(bars)-2*horizon):
        a,b,c=bars[i-2:i+1]
        if not (a["close"]<a["open"] and b["open"]<a["close"]<b["close"]<=a["open"] and c["close"]>c["open"] and c["close"]>max(a["open"],b["close"])):continue
        e=a["open"]; risk=e-a["close"]
        if not minimum<=e<=maximum:continue
        future=bars[i+1:i+1+horizon]
        fill=next((j for j,x in enumerate(future) if x["low"]<=e),None)
        signals.append(dict(date=c["date"],entry=e,stop=a["close"],days_to_touch=None if fill is None else fill+1,pre_peak_r=0))
        if fill is None:continue
        post=bars[i+2+fill:i+1+fill+horizon]
        if not post:continue
        def outcome(target):
            for y in post:
                if y["low"]<=e-risk:return -1.0,False
                if y["high"]>=target:return (target-e)/risk,True
            return (post[-1]["close"]-e)/risk,False
        base,basewin=outcome(e+2*risk)
        candidates=[]
        for k in range(1,101):
            x=bars[i-2-k]
            for field in ("open","high","low","close"):
                t=x[field]
                if t==e:continue
                day=next((j for j,y in enumerate(post,1) if y["low"]<=t<=y["high"]),None)
                candidates.append((f"Ljus {k} {field.upper()}",t,day))
        first=min((d for _,_,d in candidates if d is not None),default=None)
        split=int(i>=len(bars)*.7)
        for name,t,d in candidates:
            v=stats[(name,split)]
            v[0]+=1
            v[1]+=int(d is not None)
            v[2]+=int(t>e)
            v[3]+=int(t>e and d is not None)
            v[4]+=(t-e)/risk
            v[5]+=int(d is not None and d==first)
            v[6]+=int(t<e and d is not None and d==first)
            v[7]+=int(t>e and d is not None and d==first)
            v[8]+=int(d is None)
            v[9]+=d or 0
            v[10]+=base
            v[11]+=int(basewin)
            if t>e:
                alt,win=outcome(t)
                v[12]+=alt
                v[13]+=base
                v[14]+=int(win)
                v[15]+=int(t>=e+2*risk)
                v[16]+=int(win and t>=e+2*risk)
                v[17]+=int(basewin)
            else:
                v[18]+=int(base==-1)
                v[19]+=base
                v[20]+=int(basewin)
            v[21]+=max(y["high"]-e for y in post)/risk
    return stats,signals
