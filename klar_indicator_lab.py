"""Indicator laboratory: causal daily indicators, unchanged RGG execution."""
import math, json, itertools
from statistics import mean, pstdev
from collections import defaultdict

def ratio(a,b):
    return a/b if b else 0.0

def smooth(x,n,alpha=None):
    out=[None]*len(x)
    a=1/n if alpha is None else alpha
    val=None; seed=[]
    for i,v in enumerate(x):
        if v is None:
            seed=[];val=None;continue
        if val is None:
            seed.append(v)
            if len(seed)<n:continue
            val=mean(seed)
        else:val+=a*(v-val)
        out[i]=val
    return out

def features(bars,rows,index):
    # All indicators at each timestamp use current and earlier closed bars only.
    dates=[b["date"] for b in bars]
    p=[b["close"] for b in bars]; o=[b["open"] for b in bars]
    h=[b["high"] for b in bars]; l=[b["low"] for b in bars]
    v=[b.get("volume") if isinstance(b.get("volume"),(float,int)) and math.isfinite(b["volume"]) and b["volume"]>=0 else None for b in bars]
    typ=[(a+b+c)/3 for a,b,c in zip(h,l,p)]
    N=len(p); loc={d:i for i,d in enumerate(dates)}
    tr=[h[0]-l[0]]+[max(h[i]-l[i],abs(h[i]-p[i-1]),abs(l[i]-p[i-1])) for i in range(1,N)]
    diff=[0]+[p[i]-p[i-1] for i in range(1,N)]
    up=[0]+[max(h[i]-h[i-1],0) if h[i]-h[i-1]>l[i-1]-l[i] else 0 for i in range(1,N)]
    dn=[0]+[max(l[i-1]-l[i],0) if l[i-1]-l[i]>h[i]-h[i-1] else 0 for i in range(1,N)]
    atr=smooth(tr,14); pu=smooth(up,14); pd=smooth(dn,14)
    dx=[100*ratio(abs(a-b),a+b) if a is not None and b is not None and t else None for a,b,t in zip(pu,pd,atr)]
    adx=smooth(dx,14)
    gains=smooth([None]+[max(d,0) for d in diff[1:]],14)
    losses=smooth([None]+[max(-d,0) for d in diff[1:]],14)
    ema9=smooth(p,9,2/10); ema12=smooth(p,12,2/13); ema26=smooth(p,26,2/27)
    macd=[a-b if a is not None and b is not None else None for a,b in zip(ema12,ema26)]
    sig=smooth(macd,9,2/10)
    clv=[ratio(2*c-a-b,a-b) for a,b,c in zip(h,l,p)]
    def avg_at(j,n):return mean(p[j-n+1:j+1]) if j>=n-1 else None
    def vol_window(a,b):
        vs=v[a:b+1]
        return len(vs)==b-a+1 and all(x is not None for x in vs) and sum(vs)>0
    def avwap(a,b):
        return sum(typ[k]*v[k] for k in range(a,b+1))/sum(v[a:b+1]) if vol_window(a,b) else None
    result={}; registry=set()
    for row in rows:
        i=loc[row[0]]; f={}
        def add(name,value):f[name]=bool(value) if value is not None else False
        for name,n in (("EMA9",9),("SMA20",20),("SMA50",50),("SMA100",100),("SMA200",200)):
            ma=lambda j:ema9[j] if name=="EMA9" else avg_at(j,n)
            m=[ma(j) for j in range(i-2,i+1)]
            for k,j in enumerate(range(i-2,i+1)):
                a=m[k]; tag=f"L{k+1} {name}"
                add(tag+" Close över",a is not None and p[j]>a)
                add(tag+" Close under",a is not None and p[j]<a)
                add(tag+" hela ljuset över",a is not None and l[j]>a)
                add(tag+" hela ljuset under",a is not None and h[j]<a)
                add(tag+" vidrör",a is not None and l[j]<=a<=h[j])
                add(tag+" upp genom linjen",a is not None and o[j]<a<p[j])
                add(tag+" ned genom linjen",a is not None and p[j]<a<o[j])
            add(name+" alla tre Close över",all(a is not None and p[j]>a for j,a in zip(range(i-2,i+1),m)))
            add(name+" alla tre Close under",all(a is not None and p[j]<a for j,a in zip(range(i-2,i+1),m)))
            add(name+" L1 under L3 över",m[0] is not None and m[2] is not None and p[i-2]<m[0] and p[i]>m[2])
            old=ma(i-5) if i>=5 else None
            add(name+" stiger 5d",old is not None and m[2] is not None and m[2]>old)
            add(name+" faller 5d",old is not None and m[2] is not None and m[2]<old)
        a20,a50,a100,a200=[avg_at(i,n) for n in (20,50,100,200)]
        add("SMA20 > SMA50",a50 is not None and a20>a50)
        add("SMA50 > SMA200",a200 is not None and a50>a200)
        add("SMA20 > 50 > 100 > 200",a200 is not None and a20>a50>a100>a200)
        add("L3 mellan SMA20 och SMA50",a50 is not None and min(a20,a50)<p[i]<max(a20,a50))
        # Anchors are known by signal time. Prior 20-session low excludes L1-L3.
        from datetime import date
        dt=date.fromisoformat(dates[i]); week=dt.isocalendar()[:2]; month=dates[i][:7]
        wk=i
        while wk>0 and date.fromisoformat(dates[wk-1]).isocalendar()[:2]==week:wk-=1
        mo=i
        while mo>0 and dates[mo-1][:7]==month:mo-=1
        prevlow=min(range(i-22,i-2),key=lambda j:l[j]) if i>=22 else None
        for name,k in (("L1",i-2),("L2",i-1),("vecka",wk),("månad",mo),("föregående 20d låg",prevlow)):
            a=avwap(k,i) if k is not None else None
            add("AVWAP "+name+" L3 över",a is not None and p[i]>a)
            add("AVWAP "+name+" L3 under",a is not None and p[i]<a)
            if k is not None and k<i:
                b=avwap(k,i-1)
            else:b=None
            add("AVWAP "+name+" L3 korsar upp",a is not None and b is not None and p[i-1]<=b and p[i]>a)
        for k,j in enumerate(range(i-2,i+1)):
            rv=v[j]/mean(v[j-20:j]) if j>=20 and v[j] is not None and vol_window(j-20,j-1) else None
            for threshold in (1,1.5,2):
                add(f"RVOL L{k+1} > {threshold}",rv is not None and rv>threshold)
            add(f"RVOL L{k+1} < 1",rv is not None and rv<1)
            rng=h[j]-l[j]; body=ratio(abs(p[j]-o[j]),rng)
            add(f"L{k+1} kropp > 60%",rng>0 and body>.6)
            add(f"L{k+1} nedre veke > 30%",rng>0 and ratio(min(p[j],o[j])-l[j],rng)>.3)
            add(f"L{k+1} övre veke > 30%",rng>0 and ratio(h[j]-max(p[j],o[j]),rng)>.3)
        add("L3 volym > L2",v[i] is not None and v[i-1] is not None and v[i]>v[i-1])
        add("L2 volym > L1",v[i-1] is not None and v[i-2] is not None and v[i-1]>v[i-2])
        add("L3 Close över L1 High",p[i]>h[i-2])
        add("L3 Close över L2 High",p[i]>h[i-1])
        add("L2 sweep L1 Low",l[i-1]<l[i-2])
        add("L2 Close över L1 mitt",p[i-1]>(o[i-2]+p[i-2])/2)
        add("L3 CLV > 0.6",clv[i]>.6)
        add("L2 CLV > 0.6",clv[i-1]>.6)
        rr=(row[2][2]-row[3][0])/row[2][2]
        for lo,hi in ((0,.02),(.02,.04),(.04,.06),(.06,1)):
            add(f"Riskavstånd {100*lo:g}–{100*hi:g}%",lo<=rr<hi)
        a=atr[i]; ap=100*a/p[i] if a is not None else None
        for lo,hi in ((0,2),(2,4),(4,6),(6,100)):
            add(f"ATR14 {lo}–{hi}%",ap is not None and lo<=ap<hi)
        add("Riskavstånd < ATR14",a is not None and row[2][2]-row[3][0]<a)
        def rsi(j):
            g,b=gains[j],losses[j]
            return 100*ratio(g,g+b) if g is not None and g+b else (50 if g is not None else None)
        r=rsi(i)
        for lo,hi in ((0,30),(30,45),(45,55),(55,70),(70,101)):
            add(f"RSI14 {lo}–{hi}",r is not None and lo<=r<hi)
        add("RSI14 stiger L1 till L3",r is not None and rsi(i-2) is not None and r>rsi(i-2))
        add("ADX14 > 25",adx[i] is not None and adx[i]>25)
        add("ADX14 < 20",adx[i] is not None and adx[i]<20)
        add("DMI +DI > -DI",pu[i] is not None and pu[i]>pd[i])
        add("DMI +DI < -DI",pu[i] is not None and pu[i]<pd[i])
        add("MACD över signal",sig[i] is not None and macd[i]>sig[i])
        add("MACD under signal",sig[i] is not None and macd[i]<sig[i])
        add("MACD histogram stiger",sig[i] is not None and sig[i-1] is not None and macd[i]-sig[i]>macd[i-1]-sig[i-1])
        if i>=20:
            mid=mean(p[i-19:i+1]); sd=pstdev(p[i-19:i+1]); priorh=max(h[i-20:i]); priorl=min(l[i-20:i])
            add("Bollinger L3 över mitt",p[i]>mid);add("Bollinger L3 under mitt",p[i]<mid)
            add("Bollinger L3 över övre",p[i]>mid+2*sd)
            add("Bollinger L1 träff nedre",i>=21 and l[i-2]<=mean(p[i-21:i-1])-2*pstdev(p[i-21:i-1]))
            add("Donchian20 L3 över mitt",p[i]>(priorh+priorl)/2)
            add("Donchian20 L3 under mitt",p[i]<(priorh+priorl)/2)
            add("Donchian20 L3 breakout",p[i]>priorh)
            add("Donchian20 L2 sweep",i>=21 and l[i-1]<min(l[i-21:i-1]))
            er=ratio(abs(p[i]-p[i-10]),sum(abs(x) for x in diff[i-9:i+1]))
            add("Kaufman ER10 > 0.4",er>.4);add("Kaufman ER10 < 0.25",er<.25)
            spread=max(h[i-13:i+1])-min(l[i-13:i+1])
            chop=100*math.log10(sum(tr[i-13:i+1])/spread)/math.log10(14) if spread else None
            add("Choppiness14 > 61.8",chop is not None and chop>61.8)
            add("Choppiness14 < 38.2",chop is not None and chop<38.2)
            if vol_window(i-20,i):
                obv=sum((1 if diff[j]>0 else -1 if diff[j]<0 else 0)*v[j] for j in range(i-19,i+1))
                add("OBV stiger 20d",obv>0);add("OBV faller 20d",obv<0)
                cmf=ratio(sum(clv[j]*v[j] for j in range(i-19,i+1)),sum(v[i-19:i+1]))
                add("CMF20 > 0",cmf>0);add("CMF20 < 0",cmf<0)
                pos=sum(typ[j]*v[j] for j in range(i-13,i+1) if typ[j]>typ[j-1])
                neg=sum(typ[j]*v[j] for j in range(i-13,i+1) if typ[j]<typ[j-1])
                mfi=100*ratio(pos,pos+neg) if pos+neg else 50
                add("MFI14 < 30",mfi<30);add("MFI14 30–50",30<=mfi<50);add("MFI14 50–70",50<=mfi<70);add("MFI14 > 70",mfi>=70)
            for n in (20,60):
                a=index.get(dates[i]);b=index.get(dates[i-n]) if i>=n else None
                add(f"Relativ styrka OMX {n}d över",a is not None and b is not None and p[i]/p[i-n]>a/b)
                add(f"Relativ styrka OMX {n}d under",a is not None and b is not None and p[i]/p[i-n]<a/b)
        registry.update(f)
        result[row[0]]=[k for k,val in f.items() if val]
    result["_registry"]=sorted(registry)
    return result

def research(rows,feature_map,registry,portfolio,index_meta,fingerprint,baseline_match):
    # Boundaries purged using the same fixed 25-session follow-up; annual accounts reset.
    def period(start,end):
        return [r for r in rows if start<=r[0]<end and r[4][-1][0]<end]
    cohorts={"all":rows,"train":period("2022","2025"),"validation":period("2025","2026"),"check":period("2026","2027")}
    cohorts.update({str(y):period(str(y),str(y+1)) for y in range(2022,2027)})
    membership=defaultdict(set)
    for k,names in feature_map.items():
        for name in names:membership[name].add(k)
    def calc(rs):
        d=portfolio(rs,2,0,rr=2,wait=1);tr=d.pop("trades")
        d["gap_net"]=round(sum(t["pnl"] for t in tr if t["gap"]),2)
        return d
    def subset(rs,ids):return [r for r in rs if (r[0],r[1]) in ids]
    def rank(d):
        return (d["wins"]>d["losses"] and (d["avgwin"] or 0)>abs(d["avgloss"] or 0),d["net"])
    names=sorted(registry)
    for name in names:membership[name]
    train={name:calc(subset(cohorts["train"],membership[name])) for name in names}
    best=sorted((n for n in names if train[n]["filled"]>=60),key=lambda n:rank(train[n]),reverse=True)[:8]
    for a,b in itertools.combinations(best,2):
        ids=membership[a]&membership[b]
        name=a+" + "+b
        membership[name]=ids
    baseline={"name":"RGG utan indikatorfilter",**{k:calc(rs) for k,rs in cohorts.items()}}
    result=[]
    for name in sorted(membership):
        ids=membership[name]
        obj={"name":name,**{k:calc(subset(rs,ids)) for k,rs in cohorts.items()}}
        result.append(obj)
    eligible=[r for r in result if r["train"]["filled"]>=60 and r["validation"]["filled"]>=20 and r["train"]["net"]>0 and r["validation"]["net"]>0]
    eligible.sort(key=lambda r:rank(r["validation"]),reverse=True)
    locked=[r["name"] for r in eligible[:10]]
    out=dict(baseline=baseline,results=result,locked=locked,pair_seeds=best,index=index_meta,fingerprint=fingerprint,baseline_match=baseline_match,signals=len(rows),filters=len(names),pairs=len(result)-len(names))
    print("INDICATOR_COMPLETE "+json.dumps({k:out[k] for k in ("filters","pairs","index","fingerprint","baseline_match","signals","locked")},ensure_ascii=False),flush=True)
    for r in [baseline]+eligible[:10]:
        print("INDICATOR_RESULT "+json.dumps({k:r[k] for k in ("name","all","train","validation","check")},ensure_ascii=False),flush=True)
    return out

def selftest():
    from datetime import date,timedelta
    bars=[]
    for i in range(240):
        c=100+i*.1
        bars.append(dict(date=str(date(2024,1,1)+timedelta(days=i)),open=c-.1,close=c,high=c+.2,low=c-.2,volume=100+i))
    row=[bars[220]["date"],"T",[100,100,100,100],[95,95],[]]
    full=features(bars,[row],{})
    assert full==features(bars[:221],[row],{})
    assert "L3 SMA200 Close över" in full[row[0]]
    assert "L3 SMA200 Close under" not in full[row[0]]
    assert "AVWAP L1 L3 över" in full[row[0]]
    return "prefix invariance and MA/AVWAP checks passed"
