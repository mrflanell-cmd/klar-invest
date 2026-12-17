"""KLAR MATH LAB. Causal RGG low forecasts + conservative daily portfolio replay.
The frozen research snapshot is separate from all existing scans/orders.
Run: python klar_math_lab.py ohlc fetch-status.tsv klar-math-results.json
"""
import json, math, sys, datetime as dt, hashlib
from pathlib import Path
from statistics import median, mean, pstdev
from collections import Counter
import numpy as np

FIRST="2022-01-03"; END="2026-12-16"
PERIODS={"train":("2022-01-03","2025-01-01"),"validation":("2025-01-01","2026-01-01"),"test":("2026-01-01","2026-12-17")}
CAPITAL=22000; POSITION=3000; SLOTS=6; RISK=150; HOLD=20; SLIP=.0015; FEE=.0025
ROOT=Path(__file__).parent
def fee(v):return max(1,v*FEE)
def valid(b):
    o,h,l,c=(b[k] for k in ("open","high","low","close"))
    return all(math.isfinite(x) and x>0 for x in (o,h,l,c)) and l<=min(o,c)<=max(o,c)<=h
def smooth(a,n,alpha):
    out=[None]*len(a)
    if len(a)<n:return out
    out[n-1]=mean(a[:n])
    for i in range(n,len(a)):out[i]=out[i-1]+alpha*(a[i]-out[i-1])
    return out

def features(bars,symbol,include_live=False):
    """No L4 open, high, low or close is used by the feature functions."""
    bars=[b for b in bars if b["date"]<=END]
    if len(bars)<60 or not all(valid(b) for b in bars):return []
    if any(a["date"]>=b["date"] for a,b in zip(bars,bars[1:])):raise ValueError("unsorted bars")
    p=[b["close"] for b in bars]; h=[b["high"] for b in bars]; l=[b["low"] for b in bars]
    tr=[h[0]-l[0]]+[max(h[i]-l[i],abs(h[i]-p[i-1]),abs(l[i]-p[i-1])) for i in range(1,len(bars))]
    atr=smooth(tr,14,1/14); atr5=smooth(tr,5,1/5); atr20=smooth(tr,20,1/20)
    ema={n:smooth(p,n,2/(n+1)) for n in (5,10,20,50)}
    rows=[]
    for i in range(59,len(bars)-(0 if include_live else 1)):
        a,b,c=bars[i-2:i+1]
        o1,h1,l1,c1=[a[k] for k in ("open","high","low","close")]
        o2,h2,l2,c2=[b[k] for k in ("open","high","low","close")]
        o3,h3,l3,c3=[c[k] for k in ("open","high","low","close")]
        if not (FIRST<=c["date"] and 10<=c3<=250 and c1<o1 and o2<c1<c2<=o1 and o3<c3 and c3>o1):continue
        if not atr[i] or max(h1,h2,h3)<=min(l1,l2,l3):continue
        r=h3-l3; rgg=max(h1,h2,h3)-min(l1,l2,l3); body=c3-o3
        pivot=(h3+l3+c3)/3; wood=(h3+l3+2*c3)/4
        # DeMark up candle: X=2*H+L+C, S1=X/2-H.
        dm=(2*h3+l3+c3)/2-h3
        sma20=mean(p[i-19:i+1]); sd=pstdev(p[i-19:i+1])
        park=c3*math.sqrt(mean([math.log(h[j]/l[j])**2 for j in range(i-19,i+1)])/(4*math.log(2)))
        scale={"ATR5":atr5[i],"ATR14":atr[i],"ATR20":atr20[i],"L1 kropp":o1-c1,"L2 kropp":c2-o2,"L3 kropp":body,"L3 range":r,"RGG range":rgg,"Parkinson20":park}
        pred={"L3 Close":c3,"Original L1 Open":o1,"Original L1 mitt":(o1+c1)/2,"L2 Close":c2,"L3 kropp 50%":(o3+c3)/2,
              "Gann 50% range":(h3+l3)/2,"Floor S1":2*pivot-h3,"Woodie S1":2*wood-h3,"DeMark S1":dm,
              "CPR nedre":min((h3+l3)/2,2*pivot-(h3+l3)/2),"Bollinger nedre":sma20-2*sd,
              "SMA20":sma20,"Keltner nedre":ema[20][i]-2*atr[i],"EMA20 - 0.5 ATR":ema[20][i]-.5*atr[i],
              "L2 Low":l2,"Donchian Low 10":min(l[i-9:i+1])}
        for n in ema:pred[f"EMA{n}"]=ema[n][i]
        for j,den in enumerate((12,6,4,2),1):pred[f"Camarilla S{j}"]=c3-1.1*r/den
        for k in (.236,.382,.5,.618,.786):
            pred[f"Fib L3 range {k:g}"]=h3-k*r
            pred[f"Fib RGG range {k:g}"]=max(h1,h2,h3)-k*rgg
        for k in (.1,.2,.3,.4,.5,.6,.7,.8,1,1.25,1.5):pred[f"ATR14 × {k:g}"]=c3-k*atr[i]
        pred["Pivot-median"]=median([pred[n] for n in ("DeMark S1","Camarilla S3","Woodie S1","Floor S1","L3 kropp 50%")])
        # Normalize by price: same units across stocks. Fixed feature list; no outcome in vector.
        x=[v/c3 for v in (atr[i],atr5[i],atr20[i],body,r,rgg,o1-c1,c2-o2,h3-c3,c3-ema[5][i],c3-ema[20][i],c3-ema[50][i],c3-c2,park)]
        fs=bars[i+1:i+HOLD+2]
        row=dict(symbol=symbol,date=c["date"],c=c3,stop=l2,scale=scale,pred=pred,x=x,future=fs,low=fs[0]["low"] if fs else None,high_confirm=c3>h1)
        rows.append(row)
    return rows

def fit(train):
    scales=list(train[0]["scale"])
    params={}
    for s in scales:
        vals=[(r["c"]-r["low"])/r["scale"][s] for r in train if r["scale"][s]>0]
        params[f"Inlärd {s}"]={"scale":s,"k":float(median(vals))}
    # Calibrated consensus, equal weight, among ATR/body/range independent of price. Fit one median coefficient.
    vals=[(r["c"]-r["low"])/median([r["scale"][s] for s in ("ATR14","L3 kropp","L3 range")]) for r in train]
    params["Inlärd konsensus"]={"scale":"consensus","k":float(median(vals))}
    # Regularized linear combination (training only). Fixed penalty, no tuning on held-out data.
    X=np.asarray([r["x"] for r in train]); y=np.asarray([(r["c"]-r["low"])/r["c"] for r in train])
    center=X.mean(axis=0); std=np.maximum(X.std(axis=0),1e-8); Z=(X-center)/std
    # Guard heavy tails while preserving sign and without target leakage.
    Z=np.clip(Z,-5,5); ym=median(y); yy=np.clip(y,-.15,.25)-ym
    coef=np.linalg.solve(Z.T@Z+20*np.eye(Z.shape[1]),Z.T@yy)
    params["Ridge kombination"]={"center":center.tolist(),"std":std.tolist(),"coef":coef.tolist(),"intercept":float(ym)}
    return params

def predict(r,params):
    p=dict(r["pred"])
    for name,q in params.items():
        if "scale" in q:
            s=q["scale"]; v=median([r["scale"][j] for j in ("ATR14","L3 kropp","L3 range")]) if s=="consensus" else r["scale"][s]
            p[name]=r["c"]-q["k"]*v
        else:p[name]=r["c"]*(1-q["intercept"]-float(np.clip((np.asarray(r["x"])-q["center"])/q["std"],-5,5)@np.asarray(q["coef"])))
    return p

def metrics(rows,key):
    err=[(r["p"][key]-r["low"])/r["c"]*100 for r in rows]
    return dict(n=len(err),mae=mean(map(abs,err)),median_ae=median(map(abs,err)),bias=mean(err),within_05=sum(abs(e)<=.5 for e in err)/len(err)*100,within_1=sum(abs(e)<=1 for e in err)/len(err)*100,reach=sum(e>=0 for e in err)/len(err)*100)

def trade(r,key):
    limit=r["p"][key]; stop=r["stop"]; fs=r["future"]
    if not (10<=limit<=250 and 0<stop<limit<=r["c"]):return None
    qty=int(min(POSITION/limit,RISK/(limit-stop)))
    if not qty:return None
    reserved=qty*limit+fee(qty*limit); target=limit+2*(limit-stop)
    day,op,hi,lo,cl=[fs[0][k] for k in ("date","open","high","low","close")]
    t=dict(symbol=r["symbol"],signal=r["date"],limit=limit,stop=stop,target=target,qty=qty,reserved=reserved,end=day,filled=False,pnl=0)
    if not (op<=limit or lo<limit):return t
    fill=min(limit,op)
    # No take-profit on entry day (intraday order ambiguous). A confirmed close <= SL exits next open.
    for j in range(HOLD):
        b=fs[j]; o,h,c=b["open"],b["high"],b["close"]
        if j>0 and (o>=target or h>target):
            exit=max(target,o); end=b["date"]; reason="TP"; gap=False;break
        if c<=stop or j==HOLD-1:
            nxt=fs[j+1]; exit=nxt["open"]*(1-SLIP);end=nxt["date"];gap=c<=stop and nxt["open"]<stop;reason="Gap SL" if gap else "SL" if c<=stop else "Tid";break
    paid=qty*fill; got=qty*exit
    return dict(t,filled=True,entry=fill,entry_gap=fill<=stop,exit=exit,end=end,reason=reason,gap=gap,pnl=got-paid-fee(paid)-fee(got))

def portfolio(rows,key):
    cash=CAPITAL; pending=[]; closed=[]; placed=expired=blocked=invalid=0
    def settle(through):
        nonlocal pending,cash,expired
        due=[x for x in pending if x["end"]<=through]
        pending=[x for x in pending if x["end"]>through]
        for t in due:
            cash+=t["reserved"]+t["pnl"]
            if t["filled"]:closed.append(t)
            else:expired+=1
    for r in sorted(rows,key=lambda r:(r["date"],r["symbol"])):
        settle(r["date"])
        t=trade(r,key)
        if t is None:invalid+=1;continue
        if len(pending)>=SLOTS or cash<t["reserved"] or any(x["symbol"]==r["symbol"] for x in pending):
            blocked+=1;continue
        cash-=t["reserved"]; pending.append(t); placed+=1
    settle("9999-12-31")
    p=[t["pnl"] for t in closed];w=[x for x in p if x>0];l=[x for x in p if x<0];net=sum(p)
    assert placed==len(p)+expired and len(rows)==placed+blocked+invalid and abs(cash-CAPITAL-net)<1e-6
    return dict(signals=len(rows),placed=placed,filled=len(p),missed=expired,blocked=blocked,invalid=invalid,wins=len(w),losses=len(l),flat=len(p)-len(w)-len(l),winrate=100*len(w)/len(p) if p else None,fillrate=100*len(p)/placed if placed else None,net=net,avgwin=mean(w) if w else None,avgloss=mean(l) if l else None,profit_factor=sum(w)/-sum(l) if l else None,gap_sl=sum(t["gap"] for t in closed),gap_entry=sum(t["entry_gap"] for t in closed),worst=min(p) if p else None)

def analyze(rows,coverage):
    cohorts={k:[r for r in rows if a<=r["date"]<b and r["future"] and r["future"][0]["date"]<b] for k,(a,b) in PERIODS.items()}
    if min(map(len,cohorts.values()))<30:raise ValueError("Otillräckligt antal signaler i minst en period")
    params=fit(cohorts["train"])
    for r in rows:r["p"]=predict(r,params)
    keys=list(rows[0]["p"])
    trade_cohorts={k:[r for r in rs if len(r["future"])>=HOLD+1 and r["future"][HOLD]["date"]<PERIODS[k][1]] for k,rs in cohorts.items()}
    forecast={k:{p:metrics(rs,k) for p,rs in cohorts.items()} for k in keys}
    trading={k:{p:portfolio(rs,k) for p,rs in trade_cohorts.items()} for k in keys}
    # Choose only by validation; independent 2026 is reported, not optimized.
    best=min(keys,key=lambda k:forecast[k]["validation"]["mae"])
    eligible=[k for k in keys if trading[k]["train"]["filled"]>=60 and trading[k]["validation"]["filled"]>=25 and trading[k]["train"]["net"]>0 and trading[k]["validation"]["net"]>0]
    best_trade=max(eligible,key=lambda k:trading[k]["validation"]["net"]) if eligible else None
    # Coverage across volatility bands: use training ATR/price cuts, not test-derived thresholds.
    cut=np.quantile([r["scale"]["ATR14"]/r["c"] for r in cohorts["train"]],[1/3,2/3])
    test=cohorts["test"]; bands=[]
    for name,i in [("Låg",0),("Medel",1),("Hög",2)]:
        rr=[r for r in test if int(np.searchsorted(cut,r["scale"]["ATR14"]/r["c"],side="right"))==i]
        bands.append(dict(name=name,**metrics(rr,best)) if rr else dict(name=name,n=0))
    # A model's achieved fill probabilities by target quantile, estimated from training data only.
    rekyler=[(r["c"]-r["low"])/r["scale"]["ATR14"] for r in cohorts["train"]]
    quant=[]
    for f in (.25,.5,.75):
        k=float(np.quantile(rekyler,f))
        quant.append(dict(k=k,quantile=f,**{p:float(mean(r["low"]<=r["c"]-k*r["scale"]["ATR14"] for r in rs)) for p,rs in cohorts.items()}))
    actual=[dict(symbol=r["symbol"],date=r["date"],prediction=r["p"][best],low=r["low"],atr=r["scale"]["ATR14"],close=r["c"]) for r in sorted(test,key=lambda r:(r["date"],r["symbol"]))[-50:]]
    return dict(coverage=coverage,periods=PERIODS,cohorts={p:len(rs) for p,rs in cohorts.items()},trade_cohorts={p:len(rs) for p,rs in trade_cohorts.items()},variants=len(keys),best_forecast=best,best_trade=best_trade,params=params,forecast=forecast,trading=trading,volatility_bands=bands,atr_quantiles=quant,examples=actual,settings=dict(capital=CAPITAL,position=POSITION,slots=SLOTS,risk=RISK,hold=HOLD,fee=FEE,slip=SLIP),cutoff=END)

def read_yahoo(path):
    d=json.loads(path.read_text()); q=d["indicators"]["quote"][0]; zone=dt.timezone(dt.timedelta(hours=1))
    bars=[]
    for i,t in enumerate(d["timestamp"]):
        day=dt.datetime.fromtimestamp(t,zone).date().isoformat()
        if day>END:continue
        b=dict(date=day,**{k:q[k][i] for k in ("open","high","low","close")})
        if any(b[k] is None for k in ("open","high","low","close")):continue
        if valid(b):bars.append(b)
        else:raise ValueError("Ogiltig OHLC")
    return bars

def selftest():
    from datetime import date,timedelta
    bars=[dict(date=str(date(2024,1,1)+timedelta(days=i)),open=100,close=100,high=101,low=99) for i in range(80)]
    bars[59].update(open=100,close=95,high=101,low=94)
    bars[60].update(open=94,close=98,high=99,low=93)
    bars[61].update(open=98,close=102,high=103,low=97)
    bars[62].update(open=102,close=101,high=104,low=99)
    x=features(bars,"T")[0];y=features(bars[:63],"T")[0]
    assert x["pred"]==y["pred"] and x["x"]==y["x"]
    assert x["pred"]["DeMark S1"]==99.5 and x["pred"]["L3 kropp 50%"]==100
    bars[62].update(open=105,close=110,high=111,low=104)
    z=features(bars,"T")[0]
    assert x["pred"]==z["pred"] and x["x"]==z["x"] and x["low"]!=z["low"]

def run(folder,status,out):
    selftest(); rows=[]; good=[]; bad=[]; paths=sorted(Path(folder).glob("*.json"))
    for path in paths:
        try:
            bars=read_yahoo(path); rs=features(bars,path.stem)
            if len(bars)<60:raise ValueError("Kort historik")
            rows.extend(rs);good.append(dict(symbol=path.stem,bars=len(bars),signals=len(rs),first=bars[0]["date"],last=bars[-1]["date"]))
        except Exception as e:bad.append(dict(symbol=path.stem,error=str(e)))
    attempts={s:v for s,v in (line.rstrip("\n").split("\t",1) for line in Path(status).read_text().splitlines() if "\t" in line)}
    coverage=dict(source="Yahoo Finance query2 daily OHLC, fixed existing KLAR COLOR universe; seeded shuffled sample (1729)",attempted=len(attempts),usable=len(good),files=len(paths),errors=[dict(symbol=s,error=v) for s,v in attempts.items() if not (Path(folder)/(s+".json")).exists()]+bad,stocks=good,first=min(x["first"] for x in good),last=max(x["last"] for x in good),sample_seed=1729,data_sha256=hashlib.sha256("".join(path.name+hashlib.sha256(path.read_bytes()).hexdigest() for path in paths).encode()).hexdigest())
    result=analyze(rows,coverage)
    bio=Path(folder)/"BIOG-B.ST.json"
    if bio.exists():
        bs=read_yahoo(bio)
        last=[r for r in features(bs,"BIOG-B.ST",include_live=True) if r["date"]==END]
        if last:
            r=last[-1]
            result["biogaia_example"]=dict(date=r["date"],close=r["c"],scale=r["scale"],predictions=predict(r,result["params"]),l2low=r["stop"])
    result["fingerprint"]=hashlib.sha256(json.dumps([(r["symbol"],r["date"],r["low"]) for r in rows],separators=(",",":")).encode()).hexdigest()
    Path(out).write_text(json.dumps(result,ensure_ascii=False,allow_nan=False))
    return result

def install(app):
    from fastapi.responses import HTMLResponse,FileResponse
    @app.get("/klar-math-lab",response_class=HTMLResponse)
    def math_page():
        return (ROOT/"klar-math-lab.html").read_text(encoding="utf-8")
    @app.get("/api/klar-math-lab")
    def math_data():
        return FileResponse(ROOT/"klar-math-results.json",media_type="application/json")
    @app.get("/api/klar-math-lab/export")
    def math_export():
        return FileResponse(ROOT/"klar-math-results.json",media_type="application/json",filename="klar-math-results.json")
if __name__=="__main__":
    r=run(*sys.argv[1:]);print(json.dumps({k:r[k] for k in ("cohorts","trade_cohorts","variants","best_forecast","best_trade","atr_quantiles","volatility_bands")},ensure_ascii=False,indent=2))
